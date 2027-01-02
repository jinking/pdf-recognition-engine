"""V1.2 route plans, bounded escalation and failure taxonomy."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz
import pytest
from jsonschema import Draft202012Validator

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.providers.base import (
    ProviderCapabilities,
    ProviderError,
    ProviderResult,
)
from pdf_recognition_engine.routing import (
    FAILURE_INVALID_RESULT,
    FAILURE_QUALITY,
    FAILURE_TRANSPORT,
    classify_provider_exception,
    next_escalation_candidate,
    plan_route,
)
from pdf_recognition_engine.routing.planner import RoutePlan, build_route_plan
from pdf_recognition_engine.validation import validate_document

ROOT = Path(__file__).resolve().parents[2]
V12_SCHEMA = ROOT / "schemas" / "document.v1.2.schema.json"


def make_scan_pdf(path: Path) -> None:
    import io

    from PIL import Image

    image_bytes = io.BytesIO()
    Image.new("RGB", (420, 600), "white").save(image_bytes, format="PNG")
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    document.save(path)
    document.close()


def make_math_scan_pdf(path: Path) -> None:
    import io

    from PIL import Image, ImageDraw

    bitmap = Image.new("L", (720, 1000), 255)
    draw = ImageDraw.Draw(bitmap)
    for index in range(4):
        x = 90 + (index % 2) * 260
        y = 180 + (index // 2) * 360
        draw.line((x, y, x + 30, y), fill=0, width=1)
        draw.line((x + 5, y - 11, x + 24, y - 11), fill=0, width=2)
        draw.line((x + 6, y + 12, x + 25, y + 12), fill=0, width=2)
    image_bytes = io.BytesIO()
    bitmap.convert("RGB").save(image_bytes, format="PNG")
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    document.save(path)
    document.close()


def make_native_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_text((45, 75), "A clean native PDF page with extractable text.", fontsize=12)
    page.insert_text((45, 120), "A second line for stable native extraction.", fontsize=11)
    document.save(path)
    document.close()


def paragraph_result(provider: str, text: str = "recognized text") -> ProviderResult:
    return ProviderResult(
        provider=provider,
        model_sku="test",
        api_version="api/test",
        blocks=[
            {
                "block_id": "p1_test",
                "type": "paragraph",
                "text": text,
                "bbox": [5, 5, 150, 30],
                "reading_order": 1,
                "provider": provider,
                "warnings": [],
            }
        ],
        status="success",
    )


class RecordingProvider:
    def __init__(self, name: str, label: str, results=None, errors=None):
        self.provider_name = name
        self.label = label
        self.results = list(results or [])
        self.errors = list(errors or [])
        self.calls = 0

    def capabilities(self):
        return ProviderCapabilities(
            provider_name=self.provider_name,
            input_formats=("png",),
            task_types=("text_ocr", "document_structure"),
            supports_tables=True,
            supports_formulas=True,
            returns_coordinates=True,
            returns_confidence=False,
            supports_reading_order=True,
            returns_regions=True,
        )

    def parse_page(self, page, task_type):
        self.calls += 1
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        if self.results:
            return self.results.pop(0)
        return paragraph_result(self.label)


def settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "cache_dir": tmp_path / "cache",
        "output_dir": tmp_path / "out",
        "min_request_interval_seconds": 0,
        "retry_backoff_seconds": 0.001,
    }
    values.update(overrides)
    return Settings(**values)


def test_route_plan_declares_required_fields_and_validates_against_schema() -> None:
    decision, plan = plan_route(
        {"source_type": "scanned_pdf", "layout_complexity_score": 5},
        "scanned_pdf",
    )
    assert decision.route == "paddle_text_ocr"
    assert plan.primary == "paddle_text_ocr"
    assert plan.fallbacks == ("mineru_vlm",)
    assert plan.max_attempts == 2
    assert plan.rules_version == decision.rule_version
    assert plan.retry_policy["retry_same_provider_only"] is True
    assert plan.retry_policy["forbid_provider_cycles"] is True
    assert plan.budget_policy["per_page"] is True
    assert plan.budget_policy["allow_repeat_provider"] is False
    assert "table_candidate_not_recovered" in plan.escalation_conditions
    assert "multi_column_reading_order_risk" in plan.escalation_conditions
    assert plan.reason == decision.reason
    assert decision.candidates == (decision.route, *plan.fallbacks)

    schema = json.loads(V12_SCHEMA.read_text(encoding="utf-8"))
    wrapper = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": schema["$defs"],
        "$ref": "#/$defs/routePlan",
    }
    Draft202012Validator(wrapper).validate(plan.as_dict())
    # Plans are deterministic and reproducible for identical inputs.
    decision_again, _ = plan_route(
        {"source_type": "scanned_pdf", "layout_complexity_score": 5},
        "scanned_pdf",
    )
    again = build_route_plan(
        decision_again, {"source_type": "scanned_pdf", "layout_complexity_score": 5}
    )
    assert again.as_dict() == plan.as_dict()

    # Escalation budget is capped even when several capability fallbacks exist.
    table_decision, table_plan = plan_route(
        {"table_candidate_count": 2},
        "scanned_pdf",
    )
    assert table_decision.route == "paddle_structure"
    assert table_plan.fallbacks == ("mineru_vlm",)
    assert table_plan.max_attempts == 2


def test_next_escalation_candidate_respects_budget_configuration_and_cycles() -> None:
    _, plan = plan_route({"source_type": "scanned_pdf"}, "scanned_pdf")
    providers = {"paddle_text_ocr": object(), "mineru_vlm": object()}
    assert next_escalation_candidate(plan, ["paddle_text_ocr"], providers) == "mineru_vlm"
    # Already attempted and budget exhausted: never loop back.
    assert next_escalation_candidate(plan, ["paddle_text_ocr", "mineru_vlm"], providers) is None
    # Not configured: never selected.
    assert next_escalation_candidate(plan, ["paddle_text_ocr"], {}) is None


def test_transport_failure_retries_the_same_provider_then_succeeds(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = RecordingProvider(
        "paddleocr",
        "paddleocr",
        errors=[ProviderError("paddleocr", "http_503", "temporary failure", retryable=True), None],
    )

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path, max_provider_retries=2),
        providers={"paddle_text_ocr": provider},
    )

    page = document["pages"][0]
    assert provider.calls == 2
    assert page["route"] == "paddle_text_ocr"
    assert page["status"] == "completed"
    assert [item["status"] for item in page["processing_attempts"]] == ["failed", "success"]
    assert page["processing_attempts"][0]["error_code"] == "http_503"
    assert page["processing_attempts"][0]["failure_type"] == FAILURE_TRANSPORT
    trace = page["routing_trace"]
    assert trace["transport_retry_count"] == 1
    assert trace["escalations"] == []
    assert trace["failure_types"][FAILURE_TRANSPORT] == 1
    assert validate_document(document) == []


def test_exhausted_transport_retries_then_escalates_once(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    paddle = RecordingProvider(
        "paddleocr",
        "paddleocr",
        errors=[
            ProviderError("paddleocr", "http_503", "temporary failure", retryable=True),
            ProviderError("paddleocr", "http_503", "temporary failure", retryable=True),
        ],
    )
    mineru = RecordingProvider("mineru", "mineru")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path, max_provider_retries=2),
        providers={"paddle_text_ocr": paddle, "mineru_vlm": mineru},
    )

    page = document["pages"][0]
    assert paddle.calls == 2
    assert mineru.calls == 1
    assert page["route"] == "mineru_vlm"
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == [
        "paddle_text_ocr",
        "paddle_text_ocr",
        "mineru",
    ]
    trace = page["routing_trace"]
    assert trace["transport_retry_count"] == 2
    assert len(trace["escalations"]) == 1
    escalation = trace["escalations"][0]
    assert escalation["from"] == "paddle_text_ocr"
    assert escalation["to"] == "mineru_vlm"
    assert escalation["failure_type"] == FAILURE_TRANSPORT
    assert page["route_plan"]["max_attempts"] == 2
    assert validate_document(document) == []


def test_invalid_result_escalates_and_preserves_all_attempts(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    empty_result = ProviderResult(
        provider="paddleocr",
        model_sku="test",
        api_version="api/test",
        blocks=[],
        status="success",
    )
    paddle = RecordingProvider("paddleocr", "paddleocr", results=[empty_result])
    mineru = RecordingProvider("mineru", "mineru")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": paddle, "mineru_vlm": mineru},
    )

    page = document["pages"][0]
    assert page["route"] == "mineru_vlm"
    # A successful (but empty) provider result keeps the vendor name.
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == [
        "paddleocr",
        "mineru",
    ]
    assert page["processing_attempts"][0]["failure_type"] == FAILURE_INVALID_RESULT
    trace = page["routing_trace"]
    assert trace["failure_types"][FAILURE_INVALID_RESULT] == 1
    assert trace["escalations"][0]["failure_type"] == FAILURE_INVALID_RESULT
    assert trace["final_action"] in {"accept", "review", "partial"}
    assert validate_document(document) == []


def test_quality_failure_after_successful_primary_escalates_once(tmp_path: Path) -> None:
    source = tmp_path / "math-scan.pdf"
    make_math_scan_pdf(source)
    mineru = RecordingProvider("mineru", "mineru")
    paddle = RecordingProvider("paddleocr", "paddleocr")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"mineru_vlm": mineru, "paddle_structure": paddle},
    )

    page = document["pages"][0]
    preflight = document["processing"]["pages"][0]["preflight"]
    assert preflight["formula_visual_candidate_count"] >= 3
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == [
        "mineru",
        "paddleocr",
    ]
    assert page["route"] == "mineru_vlm"
    assert all(block.get("provider") == "mineru" for block in page["blocks"])
    assert page["processing_attempts"][0]["failure_type"] == FAILURE_QUALITY
    assert page["processing_attempts"][0]["quality_action"] == "escalate"
    trace = page["routing_trace"]
    assert trace["failure_types"][FAILURE_QUALITY] >= 1
    assert len(trace["escalations"]) == 1
    escalation = trace["escalations"][0]
    assert escalation["failure_type"] == FAILURE_QUALITY
    assert escalation["from"] == "mineru_vlm"
    assert escalation["to"] == "paddle_structure"
    assert any("formula" in reason for reason in escalation["decision_reasons"])
    assert len(page["processing_attempts"]) == page["route_plan"]["max_attempts"]
    assert any("arbitration_retained_primary" in reason for reason in trace["decision_reasons"])
    # No provider is called again in a cycle.
    assert mineru.calls == 1
    assert paddle.calls == 1
    assert validate_document(document) == []


def test_provider_cycle_is_forbidden_and_attempts_are_bounded(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    paddle = RecordingProvider(
        "paddleocr",
        "paddleocr",
        errors=[ProviderError("paddleocr", "invalid_result_jsonl", "bad payload", retryable=False)],
    )
    mineru = RecordingProvider("mineru", "mineru")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": paddle, "mineru_vlm": mineru},
    )

    page = document["pages"][0]
    # Paddle fails, mineru succeeds but its result is not accepted; the
    # planner must not loop back to paddle even though it is configured.
    assert paddle.calls == 1
    assert mineru.calls == 1
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == [
        "paddle_text_ocr",
        "mineru",
    ]
    trace = page["routing_trace"]
    assert trace["attempted_routes"] == ["paddle_text_ocr", "mineru_vlm"]
    assert len(trace["escalations"]) == 1
    assert page["route"] == "mineru_vlm"
    assert validate_document(document) == []


def test_native_quality_failure_escalates_without_overwriting_native_text(
    tmp_path: Path, monkeypatch
) -> None:
    import pdf_recognition_engine.engine as engine_module

    source = tmp_path / "native.pdf"
    make_native_pdf(source)
    real_analyze = engine_module.analyze_pdf_page

    def patched_analyze(page):
        features = real_analyze(page)
        features["table_candidate_count"] = 1
        return features

    monkeypatch.setattr(engine_module, "analyze_pdf_page", patched_analyze)

    class TableMinerU:
        provider_name = "mineru"

        def capabilities(self):
            return ProviderCapabilities(
                provider_name=self.provider_name,
                input_formats=("pdf", "png"),
                task_types=("document_structure",),
                supports_tables=True,
                supports_formulas=True,
                returns_coordinates=True,
                returns_confidence=False,
                supports_reading_order=True,
            )

        def parse_page(self, page, task_type):
            return ProviderResult(
                provider="mineru",
                model_sku="vlm",
                api_version="api/v4",
                blocks=[
                    {
                        "block_id": "p1_table",
                        "type": "table",
                        "text": "",
                        "bbox": [5, 5, 150, 30],
                        "reading_order": 1,
                        "provider": "mineru",
                        "warnings": [],
                        "table": {
                            "table_id": "p1_t1",
                            "row_count": 1,
                            "column_count": 1,
                            "cells": [
                                {
                                    "row_index": 0,
                                    "column_index": 0,
                                    "row_span": 1,
                                    "column_span": 1,
                                    "text": "cell",
                                }
                            ],
                        },
                    }
                ],
                status="success",
            )

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"mineru_vlm": TableMinerU()},
    )

    page = document["pages"][0]
    decision = document["processing"]["pages"][0]["route_decision"]
    assert decision["route"] == "native_pdf"
    assert page["route"] == "mixed"
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == [
        "pymupdf",
        "mineru",
    ]
    native_texts = [
        block["text"]
        for block in page["blocks"]
        if block.get("provider") == "pymupdf" and isinstance(block.get("text"), str)
    ]
    assert any("clean native PDF page" in text for text in native_texts)
    assert any(block.get("type") == "table" for block in page["blocks"])
    trace = page["routing_trace"]
    assert trace["escalations"][0]["failure_type"] == FAILURE_QUALITY
    assert trace["escalations"][0]["to"] == "mineru_vlm"
    assert validate_document(document) == []


class _FakeHttpResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.closed = False

    def json(self):
        return self._payload

    def close(self):
        self.closed = True


def test_paddle_queue_full_http_400_is_retryable_transport_failure() -> None:
    from pdf_recognition_engine.providers.paddle import _decode_response

    queue_full = _FakeHttpResponse(400, {"code": 10010, "msg": "任务提交队列已满，请稍后重试"})
    with pytest.raises(ProviderError) as excinfo:
        _decode_response(queue_full, "paddleocr")
    assert excinfo.value.code == "provider_queue_full"
    assert excinfo.value.retryable is True
    assert classify_provider_exception(excinfo.value.code, excinfo.value.retryable) == FAILURE_TRANSPORT
    assert queue_full.closed is True

    rejected = _FakeHttpResponse(400, {"code": 20001, "msg": "invalid argument"})
    with pytest.raises(ProviderError) as rejected_info:
        _decode_response(rejected, "paddleocr")
    assert rejected_info.value.code == "http_400"
    assert rejected_info.value.retryable is False



def test_quality_fallback_requires_matching_provider_capabilities() -> None:
    plan = RoutePlan(
        primary="mineru_vlm",
        fallbacks=("paddle_text_ocr", "paddle_structure"),
        task_type="document_structure",
        max_attempts=2,
        retry_policy={},
        escalation_conditions=(),
        budget_policy={},
        reason="capability filter unit test",
    )
    text_only = RecordingProvider("paddleocr", "paddleocr")
    structure = RecordingProvider("paddleocr", "paddleocr")

    assert next_escalation_candidate(
        plan,
        ["mineru_vlm"],
        {"paddle_text_ocr": text_only},
        required_capabilities={"formulas"},
    ) is None
    assert next_escalation_candidate(
        plan,
        ["mineru_vlm"],
        {"paddle_text_ocr": text_only, "paddle_structure": structure},
        required_capabilities={"formulas"},
    ) == "paddle_structure"
