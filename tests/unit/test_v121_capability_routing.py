"""V1.2.1 capability-aware routing: declarations, plans and escalation gates."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz
from PIL import Image

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.providers.base import ProviderResult
from pdf_recognition_engine.quality.models import DIMENSIONS, DimensionReport
from pdf_recognition_engine.quality.policy import (
    FAILURE_COORDINATE_ANOMALY,
    FAILURE_FORMULA_MISSING,
    FAILURE_READING_ORDER_ERROR,
    FAILURE_TABLE_STRUCTURE_MISSING,
    FAILURE_TEXT_MISSING,
    FAILURE_TYPE_TO_CAPABILITY,
    escalation_requirements,
    required_capabilities,
)
from pdf_recognition_engine.routing import (
    CAPABILITIES,
    CAPABILITY_DECLARATIONS,
    ESCALATION_CAPABILITIES,
    capability_matrix,
    escalation_candidates,
    next_escalation_candidate,
    plan_route,
    provider_capabilities,
    route_candidates,
    select_capable_candidate,
)
from pdf_recognition_engine.routing.capabilities import NON_PROVIDER_ROUTES
from pdf_recognition_engine.validation import validate_document


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        min_request_interval_seconds=0,
        retry_backoff_seconds=0.001,
    )


def _scan_pdf(path: Path) -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (420, 600), "white").save(buffer, format="PNG")
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_image(page.rect, stream=buffer.getvalue())
    document.save(path)
    document.close()


def _native_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_text((45, 75), "A clean native page with stable extractable text.", fontsize=12)
    document.save(path)
    document.close()


def test_every_route_declares_evidence_backed_capabilities() -> None:
    assert set(CAPABILITIES) == {
        "text_recognition",
        "table_structure",
        "formula_recognition",
        "reading_order",
        "layout_detection",
        "coordinate_extraction",
    }
    declared_routes = set(CAPABILITY_DECLARATIONS)
    # Pseudo routes (page labels like "mixed") are not providers and must
    # never appear in the declaration table.
    provider_routes = set(ESCALATION_CAPABILITIES) - NON_PROVIDER_ROUTES
    assert "mixed" not in declared_routes
    for route in provider_routes:
        assert route in declared_routes, route
        for candidate in ESCALATION_CAPABILITIES[route]:
            assert candidate in declared_routes, candidate
    for route, declaration in CAPABILITY_DECLARATIONS.items():
        assert declaration.route == route
        assert declaration.capabilities <= set(CAPABILITIES)
        assert declaration.evidence, f"{route} has no evidence"
        assert declaration.vendor
    matrix = capability_matrix()
    assert "mineru_vlm" in matrix and matrix["mineru_vlm"]["capabilities"]

    # Capabilities are not inferred from provider names.
    assert provider_capabilities("paddle_text_ocr") == frozenset(
        {"text_recognition", "coordinate_extraction"}
    )
    # Paddle structure cannot be trusted with tables or formulas (adapter
    # evidence: table cells are unverified/empty, formulas stay regions).
    paddle_structure = provider_capabilities("paddle_structure")
    assert "table_structure" not in paddle_structure
    assert "formula_recognition" not in paddle_structure
    assert "layout_detection" in paddle_structure
    # No table capability is claimed for plain OCR.
    assert "table_structure" not in provider_capabilities("paddle_text_ocr")
    assert provider_capabilities("unknown_route") == frozenset()


def test_failure_types_map_to_required_capabilities() -> None:
    assert FAILURE_TYPE_TO_CAPABILITY == {
        FAILURE_TEXT_MISSING: "text_recognition",
        FAILURE_TABLE_STRUCTURE_MISSING: "table_structure",
        FAILURE_FORMULA_MISSING: "formula_recognition",
        FAILURE_READING_ORDER_ERROR: "reading_order",
        FAILURE_COORDINATE_ANOMALY: "coordinate_extraction",
    }
    dimensions = {name: DimensionReport(name) for name in DIMENSIONS}
    dimensions["table"].failure("table_candidate_not_recovered", "missing")
    assert required_capabilities(dimensions) == ("table_structure",)
    requirements = escalation_requirements(dimensions)
    assert requirements == [
        {
            "dimension": "table",
            "finding_code": "table_candidate_not_recovered",
            "failure_type": FAILURE_TABLE_STRUCTURE_MISSING,
            "required_capability": "table_structure",
            "severity": "failure",
        }
    ]

    formula_only = {name: DimensionReport(name) for name in DIMENSIONS}
    formula_only["formula"].failure("formula_candidates_not_recovered", "missing")
    assert required_capabilities(formula_only) == ("formula_recognition",)

    warning_only = {name: DimensionReport(name) for name in DIMENSIONS}
    warning_only["reading_order"].warning("multi_column_reading_order_risk", "risk")
    assert required_capabilities(warning_only) == ("reading_order",)

    ordinary = {name: DimensionReport(name) for name in DIMENSIONS}
    ordinary["text"].failure("replacement_characters", "bad")
    ordinary["text"].warning("control_characters", "ctrl")
    assert required_capabilities(ordinary) == ()


def test_route_decision_candidates_and_route_plan_share_one_source() -> None:
    for features, source_type in (
        ({"layout_complexity_score": 5}, "scanned_pdf"),
        ({"layout_complexity_score": 30, "table_candidate_count": 2}, "scanned_pdf"),
        ({"table_candidate_count": 1}, "scanned_pdf"),
        ({"native_text_passes": True, "layout_complexity_score": 5}, "pdf"),
        ({"native_text_passes": True, "layout_complexity_score": 70}, "pdf"),
        ({"layout_complexity_score": 45}, "pdf"),
        ({"table_candidate_count": 2}, "pdf"),
        ({}, "pdf"),
    ):
        decision, plan = plan_route(features, source_type)
        assert decision.candidates == (decision.route, *plan.fallbacks)
        assert decision.candidates == route_candidates(decision.route, features)
        assert plan.primary == decision.route
        assert plan.rules_version == decision.rule_version


def test_select_capable_candidate_skips_providers_without_required_capability() -> None:
    _, plan = plan_route({"layout_complexity_score": 40}, "scanned_pdf")
    assert plan.primary == "mineru_vlm"
    assert plan.fallbacks == ("paddle_text_ocr",)
    providers = {"paddle_text_ocr": object()}

    candidate, checks, reason = select_capable_candidate(
        plan, ["mineru_vlm"], providers, ("formula_recognition",)
    )
    assert candidate is None
    assert reason == "no_capable_fallback"
    assert checks[0]["route"] == "paddle_text_ocr"
    assert checks[0]["eligible"] is False
    assert checks[0]["missing_capabilities"] == ["formula_recognition"]

    # A capability match is selected within the same budget.
    candidate, checks, reason = select_capable_candidate(
        plan, ["mineru_vlm"], providers, ("text_recognition",)
    )
    assert candidate == "paddle_text_ocr"
    assert reason == "capability_match"
    assert checks[0]["eligible"] is True

    # Budget limit still applies.
    candidate, _, reason = select_capable_candidate(
        plan, ["mineru_vlm", "paddle_text_ocr"], providers, ("text_recognition",)
    )
    assert candidate is None
    assert reason == "page_budget_exhausted"


class _RecordingProvider:
    def __init__(self, name: str, label: str, blocks: list[dict] | None = None):
        self.provider_name = name
        self.label = label
        self.calls = 0
        self.blocks = blocks

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        self.calls += 1
        blocks = self.blocks
        if blocks is None:
            blocks = [
                {
                    "block_id": "p1_b1",
                    "type": "paragraph",
                    "text": f"{self.label} recognized text",
                    "bbox": [5, 5, 150, 30],
                    "reading_order": 1,
                    "provider": self.label,
                    "warnings": [],
                }
            ]
        return ProviderResult(
            provider=self.label,
            model_sku="test",
            api_version="api/test",
            blocks=blocks,
            status="success",
        )


def test_native_table_failure_does_not_call_incapable_paddle_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    import pdf_recognition_engine.engine as engine_module

    source = tmp_path / "native.pdf"
    _native_pdf(source)
    real_analyze = engine_module.analyze_pdf_page

    def patched_analyze(page):
        features = real_analyze(page)
        features["table_candidate_count"] = 1
        return features

    monkeypatch.setattr(engine_module, "analyze_pdf_page", patched_analyze)
    paddle = _RecordingProvider("paddleocr", "paddleocr")

    document = run_document(
        source,
        tmp_path / "out",
        settings=_settings(tmp_path),
        providers={"paddle_text_ocr": paddle},
    )

    page = document["pages"][0]
    assert paddle.calls == 0
    assert page["route"] == "native_pdf"
    assert page["quality_report"]["recommended_action"] == "review"
    assert page["quality_report"]["required_capabilities"] == ["table_structure"]
    assert page["routing_trace"]["escalations"] == []
    decision = page["routing_trace"]["escalation_decisions"][0]
    assert decision["source_provider"] == "native_pdf"
    assert decision["target_provider"] is None
    assert decision["required_capability"] == "table_structure"
    assert decision["target_capability"] is False
    assert decision["decision"] == "review"
    # The only planned fallback (mineru_vlm) is checked and found unable to
    # supply table_structure; paddle_text_ocr was never part of the plan.
    assert "mineru_vlm" in decision["decision_reason"]
    assert "fallback_not_configured" in decision["decision_reason"]
    assert page["replaced_dimensions"] == []
    assert "table" in page["unresolved_dimensions"] or page["unresolved_dimensions"] == []
    assert validate_document(document) == []


def test_unconfigured_primary_escalates_only_to_capable_fallback(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    _scan_pdf(source)
    mineru = _RecordingProvider("mineru", "mineru")
    # Score 5 -> paddle_text_ocr is the planned primary but it is not
    # configured; the engine escalates to the one capable fallback instead.
    document = run_document(
        source,
        tmp_path / "out",
        settings=_settings(tmp_path),
        providers={"mineru_vlm": mineru},
    )
    page = document["pages"][0]
    assert page["route"] == "mineru_vlm"
    assert page["status"] == "completed"
    assert mineru.calls == 1
    assert page["routing_trace"]["escalations"][0]["to"] == "mineru_vlm"
    assert page["routing_trace"]["escalations"][0]["required_capability"] == "text_recognition"
    assert not any(
        block.get("provider") == "paddleocr" for block in page.get("blocks", [])
    )


def test_next_escalation_candidate_unchanged_for_legacy_callers() -> None:
    _, plan = plan_route({"layout_complexity_score": 5}, "scanned_pdf")
    providers = {"paddle_text_ocr": object(), "mineru_vlm": object()}
    assert next_escalation_candidate(plan, ["paddle_text_ocr"], providers) == "mineru_vlm"
    assert [c for c in escalation_candidates("mineru_vlm", {"table_candidate_count": 1})]
