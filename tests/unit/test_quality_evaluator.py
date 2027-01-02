"""Quality evaluator: independent dimensions, policy decisions, no fake accuracy."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.models import migrate_document_to_v12
from pdf_recognition_engine.quality import (
    QUALITY_POLICY_VERSION,
    DimensionReport,
    decide_action,
    detect_column_gutters,
    evaluate_page_quality,
    order_blocks_column_major,
)
from pdf_recognition_engine.quality.models import DIMENSIONS
from pdf_recognition_engine.validation import validate_document

ROOT = Path(__file__).resolve().parents[2]
V11_SAMPLE = ROOT / "examples" / "correction_example.json"

ASSETS = [{"asset_id": "assets/page-0001.png", "type": "source_page_image"}]


def base_page(**overrides):
    page = {
        "page_number": 1,
        "status": "completed",
        "route": "native_pdf",
        "source_type": "native_pdf",
        "page_width": 600.0,
        "page_height": 800.0,
        "source_page_asset_id": "assets/page-0001.png",
        "regions": [
            {
                "region_id": "p1_r1",
                "page_number": 1,
                "provider": "pymupdf",
                "source_asset_id": "assets/page-0001.png",
                "bbox": {
                    "format": "xyxy",
                    "coordinates": [10.0, 10.0, 300.0, 30.0],
                    "coordinate_system": "pdf_point",
                },
                "alignment_status": "not_applicable",
            }
        ],
        "blocks": [
            {
                "block_id": "b1",
                "type": "paragraph",
                "text": "A clean extracted paragraph of text.",
                "bbox": [10.0, 10.0, 300.0, 30.0],
                "reading_order": 1,
                "region_ids": ["p1_r1"],
                "provider": "pymupdf",
            }
        ],
    }
    page.update(overrides)
    return page


def evaluate(page, features=None, **kwargs):
    kwargs.setdefault("assets", ASSETS)
    return evaluate_page_quality(page, features or {}, **kwargs)


def test_clean_page_passes_all_applicable_dimensions() -> None:
    report = evaluate(base_page())
    assert report.overall_status == "pass"
    assert report.recommended_action == "accept"
    assert report.quality_policy_version == QUALITY_POLICY_VERSION
    assert set(report.dimensions) == set(DIMENSIONS)
    assert report.dimensions["text"].status == "pass"
    assert report.dimensions["structure"].status == "pass"
    assert report.dimensions["table"].status == "not_applicable"
    assert report.dimensions["formula"].status == "not_applicable"
    assert report.dimensions["reading_order"].status == "not_applicable"
    assert report.dimensions["coordinate"].status == "pass"
    assert report.dimensions["asset"].status == "pass"
    assert report.hard_failures == []
    assert report.warnings == []
    assert "all_applicable_dimensions_passed" in report.decision_reasons

    payload = report.to_dict()
    assert payload["page_number"] == 1
    assert payload["quality_policy_version"] == QUALITY_POLICY_VERSION
    assert set(payload["dimensions"]) == set(DIMENSIONS)
    for dimension in payload["dimensions"].values():
        assert dimension["content_indicators"]["status"] == "not_measured"
        assert dimension["content_indicators"]["reason"]


def test_quality_report_validates_against_v12_schema() -> None:
    document = migrate_document_to_v12(json.loads(V11_SAMPLE.read_text(encoding="utf-8")))
    page = document["pages"][0]
    report = evaluate_page_quality(
        page,
        {},
        assets=document["assets"],
        fallback_available=False,
        budget_remaining=0,
    )
    page["quality_report"] = report.to_dict()
    assert validate_document(document) == []


def test_dimensions_are_independent_and_failures_are_not_masked() -> None:
    page = base_page(
        blocks=[
            {
                "block_id": "b1",
                "type": "paragraph",
                "text": "A clean paragraph with valid text.",
                "bbox": [10.0, 10.0, 300.0, 30.0],
                "reading_order": 1,
                "region_ids": ["p1_r1"],
                "provider": "pymupdf",
            }
        ]
    )
    features = {"table_candidate_count": 2}
    report = evaluate(page, features)
    assert report.dimensions["text"].status == "pass"
    assert report.dimensions["structure"].status == "pass"
    assert report.dimensions["table"].status == "fail"
    assert report.dimensions["table"].finding_codes == ["table_candidate_not_recovered"]
    assert report.overall_status == "fail"
    assert any(item.startswith("table: ") for item in report.hard_failures)
    # Without a fallback provider the failure is surfaced for review rather than
    # silently accepted.
    assert report.recommended_action == "review"
    assert "no_fallback_provider_configured_for_failure" in report.decision_reasons


def test_text_dimension_flags_missing_replacement_and_control_text() -> None:
    empty = evaluate(base_page(blocks=[]))
    assert empty.dimensions["text"].status == "fail"
    assert "expected_text_missing" in empty.dimensions["text"].finding_codes
    assert empty.dimensions["structure"].status == "fail"
    assert "no_content_blocks" in empty.dimensions["structure"].finding_codes

    page = base_page()
    page["blocks"][0]["text"] = "broken \ufffd\ufffd\ufffd text"
    report = evaluate(page)
    assert report.dimensions["text"].status == "fail"
    assert "replacement_characters" in report.dimensions["text"].finding_codes

    page = base_page()
    page["blocks"][0]["text"] = "text with\x07control character"
    report = evaluate(page)
    assert report.dimensions["text"].status == "warning"
    assert "control_characters" in report.dimensions["text"].finding_codes

    native_features = {"source_type": "native_pdf", "extractable_char_count": 400}
    page = base_page(
        source_type="native_pdf",
        blocks=[
            {
                "block_id": "b1",
                "type": "paragraph",
                "text": "tiny",
                "bbox": [10.0, 10.0, 300.0, 30.0],
                "reading_order": 1,
                "region_ids": ["p1_r1"],
                "provider": "pymupdf",
            }
        ],
    )
    report = evaluate(page, native_features)
    assert "possible_text_loss" in report.dimensions["text"].finding_codes
    assert report.dimensions["text"].status == "warning"


def test_structure_dimension_detects_invalid_and_duplicate_blocks() -> None:
    page = base_page()
    page["blocks"] = [
        {**page["blocks"][0], "block_id": "dup", "type": "paragraph"},
        {**page["blocks"][0], "block_id": "dup", "type": "paragraph"},
        {**page["blocks"][0], "block_id": "bad", "type": "unknown_vendor_type"},
    ]
    report = evaluate(page)
    codes = report.dimensions["structure"].finding_codes
    assert "duplicate_block_id" in codes
    assert "invalid_block_type" in codes
    assert report.dimensions["structure"].status == "fail"
    indicators = report.dimensions["structure"].engineering_indicators
    assert indicators["duplicate_block_id_count"] == 1
    assert indicators["invalid_block_type_count"] == 1


def test_table_dimension_validates_recovery_payload_and_cell_bounds() -> None:
    candidate_only = evaluate(base_page(), {"table_candidate_count": 1})
    assert candidate_only.dimensions["table"].status == "fail"
    assert "table_candidate_not_recovered" in candidate_only.dimensions["table"].finding_codes

    page = base_page()
    page["blocks"] = [
        {
            **page["blocks"][0],
            "block_id": "t1",
            "type": "table",
            "text": "",
            "table": {
                "row_count": 2,
                "column_count": 2,
                "cells": [
                    {"row_index": 0, "column_index": 0, "row_span": 1, "column_span": 1, "text": "A"},
                    {"row_index": 0, "column_index": 1, "row_span": 1, "column_span": 1, "text": "B"},
                    {"row_index": 1, "column_index": 0, "row_span": 1, "column_span": 1, "text": "C"},
                    {"row_index": 1, "column_index": 1, "row_span": 1, "column_span": 1, "text": "D"},
                ],
            },
        }
    ]
    good = evaluate(page, {"table_candidate_count": 1})
    assert good.dimensions["table"].status == "pass"
    assert good.dimensions["structure"].status == "pass"

    empty = copy.deepcopy(page)
    empty["blocks"][0]["table"]["row_count"] = 0
    report = evaluate(empty)
    assert "table_empty_structure" in report.dimensions["table"].finding_codes
    assert report.dimensions["table"].status == "fail"

    out_of_range = copy.deepcopy(page)
    out_of_range["blocks"][0]["table"]["cells"][0]["row_index"] = 9
    report = evaluate(out_of_range)
    assert "table_cell_index_out_of_range" in report.dimensions["table"].finding_codes
    assert report.dimensions["table"].engineering_indicators["out_of_range_cell_count"] == 1

    missing_payload = copy.deepcopy(page)
    missing_payload["blocks"][0].pop("table")
    report = evaluate(missing_payload)
    assert "table_payload_missing" in report.dimensions["table"].finding_codes
    assert "table_payload_missing" in report.dimensions["structure"].finding_codes


def test_formula_dimension_detects_unrecovered_and_unrecognized_formulas() -> None:
    candidate_only = evaluate(base_page(), {"formula_visual_candidate_count": 4})
    assert candidate_only.dimensions["formula"].status == "fail"
    assert (
        "formula_candidates_not_recovered" in candidate_only.dimensions["formula"].finding_codes
    )

    page = base_page()
    page["blocks"] = [
        {
            **page["blocks"][0],
            "block_id": "f1",
            "type": "formula",
            "text": "",
            "formula": {"latex": ""},
        }
    ]
    report = evaluate(page, {"formula_candidate_count": 3})
    assert report.dimensions["formula"].status == "warning"
    assert "formula_unrecognized" in report.dimensions["formula"].finding_codes
    assert report.dimensions["formula"].engineering_indicators["formula_block_count"] == 1

    page["blocks"][0]["formula"] = {"latex": "E = mc^2"}
    report = evaluate(page, {"formula_candidate_count": 3})
    assert report.dimensions["formula"].status == "pass"


def _two_column_blocks(reading_order: list[int]) -> list[dict]:
    boxes = [
        ([40.0, 20.0, 560.0, 50.0], "Title across the full page width"),
        ([40.0, 60.0, 280.0, 120.0], "Left column top paragraph text"),
        ([40.0, 140.0, 280.0, 200.0], "Left column bottom paragraph text"),
        ([320.0, 60.0, 560.0, 120.0], "Right column top paragraph text"),
        ([320.0, 140.0, 560.0, 200.0], "Right column bottom paragraph text"),
    ]
    return [
        {
            "block_id": f"b{index}",
            "type": "paragraph",
            "text": text,
            "bbox": box,
            "reading_order": reading_order[index],
            "region_ids": ["p1_r1"],
            "provider": "pymupdf",
        }
        for index, (box, text) in enumerate(boxes)
    ]


def test_reading_order_detects_columns_and_column_major_violations() -> None:
    corrected = _two_column_blocks([1, 2, 3, 4, 5])
    assert detect_column_gutters(corrected, 600.0)
    assert len(detect_column_gutters(corrected, 600.0)) == 1

    page = base_page(blocks=corrected)
    report = evaluate(page, {"column_count_candidate": 2})
    assert report.dimensions["reading_order"].status == "pass"
    indicators = report.dimensions["reading_order"].engineering_indicators
    assert indicators["detected_column_count"] == 2
    assert indicators["column_aware_order_verified"] is True

    # Row-major (naive y-sort) order interleaves columns: this must be flagged.
    row_major = _two_column_blocks([1, 2, 4, 3, 5])
    report = evaluate(base_page(blocks=row_major), {"column_count_candidate": 2})
    assert report.dimensions["reading_order"].status == "warning"
    assert "multi_column_reading_order_risk" in report.dimensions["reading_order"].finding_codes
    assert report.dimensions["reading_order"].engineering_indicators["column_aware_order_verified"] is False

    # Preflight column signal without detectable gutters is still a warning.
    single_column = _two_column_blocks([1, 2, 3, 4, 5])[:2]
    single_column[1]["bbox"] = [40.0, 60.0, 560.0, 120.0]
    report = evaluate(
        base_page(blocks=single_column),
        {"column_count_candidate": 2},
    )
    assert "multi_column_reading_order_risk" in report.dimensions["reading_order"].finding_codes


def test_order_blocks_column_major_reads_columns_and_full_width_bands() -> None:
    corrected = _two_column_blocks([1, 1, 1, 1, 1])
    shuffled = [corrected[0], corrected[2], corrected[1], corrected[4], corrected[3]]
    ordered = order_blocks_column_major(shuffled, 600.0)
    assert [block["block_id"] for block in ordered] == ["b0", "b1", "b2", "b3", "b4"]


def test_coordinate_dimension_reports_bounds_and_non_finite_values() -> None:
    page = base_page()
    page["blocks"][0]["bbox"] = [590.0, 10.0, 700.0, 30.0]
    report = evaluate(page)
    assert report.dimensions["coordinate"].status == "fail"
    assert "coordinate_out_of_bounds" in report.dimensions["coordinate"].finding_codes

    page = base_page()
    page["blocks"][0]["bbox"] = [10.0, 10.0, float("nan"), 30.0]
    report = evaluate(page)
    assert "coordinate_non_finite" in report.dimensions["coordinate"].finding_codes

    page = base_page()
    page["blocks"][0]["bbox"] = [10.0, 10.0, 10.0, 30.0]
    report = evaluate(page)
    assert "coordinate_invalid_box" in report.dimensions["coordinate"].finding_codes

    unverified = base_page()
    unverified["regions"][0]["alignment_status"] = "unverified"
    unverified["regions"][0]["provider_bbox"] = {
        "coordinate_system": "pixel_top_left",
        "coordinates": [0, 0, 700, 900],
        "image_width": 500,
        "image_height": 500,
    }
    report = evaluate(unverified)
    assert report.dimensions["coordinate"].status == "warning"
    assert "region_coordinate_unverified" in report.dimensions["coordinate"].finding_codes
    assert report.dimensions["coordinate"].engineering_indicators["unverified_region_count"] == 1

    verified = base_page()
    verified["regions"][0]["provider_bbox"] = {
        "coordinate_system": "pixel_top_left",
        "coordinates": [0, 0, 700, 900],
        "image_width": 500,
        "image_height": 500,
    }
    report = evaluate(verified)
    assert report.dimensions["coordinate"].status == "fail"
    assert "coordinate_out_of_bounds" in report.dimensions["coordinate"].finding_codes


def test_asset_dimension_checks_region_blocks_and_provider_payloads() -> None:
    page = base_page()
    page["regions"][0]["provider"] = "paddleocr"
    report = evaluate(page)
    assert report.dimensions["asset"].status == "fail"
    assert "asset_reference_missing" in report.dimensions["asset"].finding_codes
    assert report.dimensions["asset"].engineering_indicators["regions_missing_provider_payload"] == 1

    page = base_page()
    page["blocks"][0]["region_ids"] = ["p1_does_not_exist"]
    report = evaluate(page)
    assert "block_region_relation_missing" in report.dimensions["asset"].finding_codes
    assert report.dimensions["asset"].engineering_indicators["unknown_region_references"] == 1

    page = base_page()
    page["blocks"][0]["provider"] = "mineru"
    page["blocks"][0]["region_ids"] = []
    report = evaluate(page)
    assert report.dimensions["asset"].status == "fail"
    assert report.dimensions["asset"].engineering_indicators["provider_block_count"] == 1
    assert report.dimensions["asset"].engineering_indicators["provider_blocks_with_region_relation"] == 0

    report = evaluate(base_page(), assets=[{"asset_id": "other.png", "type": "source_page_image"}])
    assert report.dimensions["asset"].status == "fail"
    assert report.dimensions["asset"].engineering_indicators["unresolved_asset_references"] >= 1


def _dimension_map(**findings: tuple[str, str]) -> dict[str, DimensionReport]:
    dimensions = {name: DimensionReport(name) for name in DIMENSIONS}
    for name, (severity, code) in findings.items():
        if severity == "failure":
            dimensions[name].failure(code, f"{code} message")
        else:
            dimensions[name].warning(code, f"{code} message")
    return dimensions


def test_policy_decides_accept_escalate_partial_and_review() -> None:
    action, reasons = decide_action(
        _dimension_map(),
        page_status="completed",
        fallback_available=False,
        budget_remaining=0,
    )
    assert action == "accept"
    assert reasons == ["all_applicable_dimensions_passed"]

    failing = _dimension_map(table=("failure", "table_candidate_not_recovered"))
    action, reasons = decide_action(
        failing, page_status="completed", fallback_available=True, budget_remaining=None
    )
    assert action == "escalate"
    assert reasons == ["hard_failure_escalation:table:table_candidate_not_recovered"]

    # Warnings are not failures but explicit escalation candidates may escalate.
    warning = _dimension_map(
        reading_order=("warning", "multi_column_reading_order_risk")
    )
    action, reasons = decide_action(
        warning, page_status="completed", fallback_available=True, budget_remaining=1
    )
    assert action == "escalate"
    assert reasons == ["warning_escalation:reading_order:multi_column_reading_order_risk"]

    action, reasons = decide_action(
        warning, page_status="completed", fallback_available=True, budget_remaining=0
    )
    assert action == "review"
    assert reasons == ["warning_recorded_requires_review"]

    # Non-escalation failure never escalates even when a fallback exists.
    non_escalatable = _dimension_map(text=("failure", "replacement_characters"))
    action, reasons = decide_action(
        non_escalatable, page_status="completed", fallback_available=True, budget_remaining=5
    )
    assert action == "review"
    assert reasons == ["hard_failure_requires_human_review"]

    action, reasons = decide_action(
        failing, page_status="completed", fallback_available=False, budget_remaining=0
    )
    assert action == "review"
    assert "no_fallback_provider_configured_for_failure" in reasons

    action, reasons = decide_action(
        failing, page_status="completed", fallback_available=True, budget_remaining=0
    )
    assert action == "review"
    assert "page_budget_exhausted_for_failure" in reasons

    action, reasons = decide_action(
        failing, page_status="partial", fallback_available=False, budget_remaining=0
    )
    assert action == "partial"
    assert "partial_page_retained_with_unresolved_failures" in reasons

    action, reasons = decide_action(
        _dimension_map(), page_status="partial", fallback_available=False, budget_remaining=0
    )
    assert action == "partial"


def test_evaluator_escalates_failure_when_fallback_is_available() -> None:
    page = base_page()
    features = {"table_candidate_count": 2}
    without = evaluate(page, features, fallback_available=False, budget_remaining=0)
    assert without.recommended_action == "review"
    with_fallback = evaluate(page, features, fallback_available=True, budget_remaining=1)
    assert with_fallback.recommended_action == "escalate"
    exhausted = evaluate(page, features, fallback_available=True, budget_remaining=0)
    assert exhausted.recommended_action == "review"


def test_provider_confidence_is_never_reported_as_recognition_accuracy() -> None:
    page = base_page()
    page["blocks"][0]["confidence"] = 0.999
    page["blocks"][0]["provider_internal_scores"] = {"rec_score": 0.995}
    page["regions"][0]["score"] = 0.99
    report = evaluate(page)
    payload = report.to_dict()
    for dimension in payload["dimensions"].values():
        assert dimension["content_indicators"]["status"] == "not_measured"
        assert "confidence" not in dimension["content_indicators"]
        assert "accuracy" not in dimension["content_indicators"]
    assert not hasattr(report, "accuracy")
    assert report.overall_status == "pass"


def test_skipped_page_marks_dimensions_not_applicable() -> None:
    page = base_page(status="skipped", regions=[], blocks=[])
    report = evaluate(page)
    assert report.overall_status == "not_applicable"
    for dimension in report.dimensions.values():
        assert dimension.status == "not_applicable"
    assert report.recommended_action == "review"


def test_engine_attaches_quality_report_to_processed_pages(tmp_path: Path) -> None:
    source = tmp_path / "native.pdf"
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_text((45, 75), "A clean native PDF page with extractable text.", fontsize=12)
    document.save(source)
    document.close()

    output = run_document(
        source,
        tmp_path / "out",
        settings=Settings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out"),
    )
    page_record = output["pages"][0]
    report = page_record["quality_report"]
    assert report["page_number"] == 1
    assert set(report["dimensions"]) == set(DIMENSIONS)
    assert report["quality_policy_version"] == QUALITY_POLICY_VERSION
    assert page_record["quality"]["quality_overall_status"] == report["overall_status"]
    assert page_record["quality"]["recommended_action"] == report["recommended_action"]
    assert page_record["quality"]["needs_review"] == (report["recommended_action"] != "accept")
    assert validate_document(output) == []


def test_warning_escalates_for_ocr_pages_but_not_over_preserved_native_text() -> None:
    row_major = _two_column_blocks([1, 2, 4, 3, 5])
    ocr_page = base_page(
        route="paddle_text_ocr", source_type="scanned_pdf", blocks=row_major
    )
    report = evaluate(
        ocr_page,
        {"column_count_candidate": 2},
        fallback_available=True,
        budget_remaining=1,
    )
    assert report.dimensions["reading_order"].status == "warning"
    assert report.recommended_action == "escalate"
    assert any(
        reason.startswith("warning_escalation:")
        for reason in report.decision_reasons
    )

    native_page = base_page(blocks=_two_column_blocks([1, 2, 4, 3, 5]))
    report = evaluate(
        native_page,
        {"column_count_candidate": 2},
        fallback_available=True,
        budget_remaining=1,
    )
    assert report.recommended_action == "review"
    assert "native_text_preserved_warning_not_escalated" in report.decision_reasons
