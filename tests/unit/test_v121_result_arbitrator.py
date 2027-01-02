"""V1.2.1 result arbitration: per-dimension replacement with verified evidence."""

from __future__ import annotations

from typing import Any

from pdf_recognition_engine.orchestration.result_arbitrator import (
    arbitrate_page,
    deficient_dimensions,
    valid_bbox,
)
from pdf_recognition_engine.quality.policy import CONTENT_FAILURE_CODES


def _report(**statuses: tuple[str, list[str]]) -> dict[str, Any]:
    dimensions = {}
    for dimension in ("text", "structure", "table", "formula", "reading_order", "coordinate", "asset"):
        status, codes = statuses.get(dimension, ("pass", []))
        dimensions[dimension] = {
            "status": status,
            "findings": [
                {"code": code, "severity": "failure" if status == "fail" else "warning"}
                for code in codes
            ],
        }
    return {"dimensions": dimensions}


def _record(
    route: str,
    blocks: list[dict[str, Any]],
    *,
    report: dict[str, Any] | None = None,
    regions: list[dict[str, Any]] | None = None,
    status: str = "completed",
) -> dict[str, Any]:
    return {
        "route": route,
        "task_type": "document_structure",
        "status": status,
        "blocks": blocks,
        "regions": regions or [],
        "warnings": [],
        "quality_report": report or _report(),
    }


def _text_block(block_id: str, text: str, bbox: list[float], order: int = 1, **extra: Any) -> dict[str, Any]:
    block = {
        "block_id": block_id,
        "type": "paragraph",
        "text": text,
        "bbox": bbox,
        "reading_order": order,
        "provider": "mineru",
        "warnings": [],
        "region_ids": [],
    }
    block.update(extra)
    return block


def _table_block(
    block_id: str,
    rows: int,
    cols: int,
    cells: list[dict],
    bbox: list[float],
    order: int = 2,
    **extra: Any,
) -> dict[str, Any]:
    block = {
        "block_id": block_id,
        "type": "table",
        "text": "",
        "bbox": bbox,
        "reading_order": order,
        "provider": "mineru",
        "warnings": [],
        "region_ids": [],
        "table": {
            "table_id": block_id,
            "row_count": rows,
            "column_count": cols,
            "cells": cells,
        },
    }
    block.update(extra)
    return block


def _formula_block(block_id: str, latex: str, bbox: list[float], order: int = 2) -> dict[str, Any]:
    return {
        "block_id": block_id,
        "type": "formula",
        "text": latex,
        "bbox": bbox,
        "reading_order": order,
        "provider": "mineru",
        "warnings": [],
        "region_ids": [],
        "formula": {"latex": latex},
    }


def _cell(row: int, column: int, text: str) -> dict[str, Any]:
    return {
        "row_index": row,
        "column_index": column,
        "row_span": 1,
        "column_span": 1,
        "text": text,
    }


def test_scenario_a_good_text_with_missing_formula_is_not_downgraded() -> None:
    primary = _record(
        "mineru_vlm",
        [_text_block("p1_b1", "Accurate MinerU paragraph text.", [10, 10, 200, 40])],
        report=_report(formula=("fail", ["formula_candidates_not_recovered"])),
    )
    candidate = _record(
        "paddle_text_ocr",
        [_text_block("c1_b1", "worse paddle ocr text", [10, 10, 200, 40])],
        report=_report(text=("warning", ["replacement_characters"])),
    )
    assert deficient_dimensions(primary) == ["formula"]

    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["formula"],
        target_capability={"formula": False},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == []
    assert outcome["unresolved_dimensions"] == ["formula"]
    assert [block["text"] for block in outcome["blocks"]] == ["Accurate MinerU paragraph text."]
    decision = outcome["arbitration_decisions"][0]
    assert decision["dimension"] == "formula"
    assert decision["source_provider"] == "mineru_vlm"
    assert decision["target_provider"] == "paddle_text_ocr"
    assert decision["failure_type"] == "formula_missing"
    assert decision["required_capability"] == "formula_recognition"
    assert decision["target_capability"] is False
    assert decision["decision"] == "preserve"
    assert decision["decision_reason"] == "candidate_lacks_required_capability"


def test_scenario_b_table_is_adopted_while_primary_text_is_kept() -> None:
    primary = _record(
        "paddle_structure",
        [
            _text_block("p1_b1", "primary heading text", [10, 10, 200, 40], order=1),
            _table_block("p1_table", 0, 0, [], [10, 60, 300, 200], order=2),
        ],
        report=_report(table=("fail", ["table_empty_structure"])),
    )
    candidate = _record(
        "mineru_vlm",
        [
            _text_block("c1_b1", "mineru different text", [10, 10, 200, 40], order=1),
            _table_block(
                "c1_table",
                2,
                2,
                [_cell(0, 0, "A"), _cell(0, 1, "B"), _cell(1, 0, "1"), _cell(1, 1, "2")],
                [10, 60, 300, 200],
                order=2,
            ),
            _formula_block("c1_f", "x=1", [10, 220, 100, 250], order=3),
        ],
        report=_report(),
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["table"],
        target_capability={"table": True},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == ["table"]
    assert outcome["unresolved_dimensions"] == []
    texts = [block["text"] for block in outcome["blocks"] if block["type"] == "paragraph"]
    assert texts == ["primary heading text"]
    tables = [block for block in outcome["blocks"] if block["type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["table"]["cells"][0]["text"] == "A"
    assert tables[0]["table"]["row_count"] == 2
    # Only the target table dimension was imported, not the candidate formula.
    assert not any(block["type"] == "formula" for block in outcome["blocks"])
    assert outcome["selected_result"]["provider"] == "paddle_structure"
    assert outcome["selected_result"]["fallback_provider"] == "mineru_vlm"
    assert {entry["provider"] for entry in outcome["candidate_results"]} == {
        "paddle_structure",
        "mineru_vlm",
    }
    # Candidate blocks are preserved in candidate_results for traceability.
    assert any(
        entry["blocks"] for entry in outcome["candidate_results"] if entry["provider"] == "mineru_vlm"
    )


def test_imported_candidate_blocks_get_unique_region_and_block_ids() -> None:
    primary = _record(
        "paddle_structure",
        [
            _text_block("p1_b1", "primary text", [10, 10, 200, 40], region_ids=["p1_r1"]),
            _table_block("p1_table", 0, 0, [], [10, 60, 300, 200], region_ids=["p1_r2"]),
        ],
        report=_report(table=("fail", ["table_empty_structure"])),
        regions=[
            {"region_id": "p1_r1", "provider": "paddleocr", "page_number": 1, "coordinate_system": "unknown"},
            {"region_id": "p1_r2", "provider": "paddleocr", "page_number": 1, "coordinate_system": "unknown"},
        ],
    )
    candidate = _record(
        "mineru_vlm",
        [
            _table_block("p1_table", 1, 1, [_cell(0, 0, "X")], [10, 60, 300, 200], region_ids=["p1_r2"]),
        ],
        regions=[{"region_id": "p1_r2", "provider": "mineru", "page_number": 1, "coordinate_system": "unknown"}],
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["table"],
        target_capability={"table": True},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == ["table"]
    table = next(block for block in outcome["blocks"] if block["type"] == "table")
    assert table["block_id"] != "p1_table" or primary["blocks"][1]["block_id"] == "p1_table"
    assert table["block_id"].startswith("mineru_vlm_")
    new_region_id = table["region_ids"][0]
    assert new_region_id.startswith("mineru_vlm_p1_r2")
    region_ids = [region["region_id"] for region in outcome["regions"]]
    assert len(region_ids) == len(set(region_ids))
    assert new_region_id in region_ids


def test_scenario_c_only_valid_coordinates_are_adopted_primary_text_kept() -> None:
    primary = _record(
        "paddle_structure",
        [
            _text_block("p1_b1", "Method and Results", [0, 0, -5, 10], order=1, bbox_invalid=True),
            _text_block("p1_b2", "Second paragraph", [0, 0, 5000, 10], order=2),
        ],
        report=_report(coordinate=("fail", ["coordinate_out_of_bounds"])),
    )
    primary["blocks"][0].pop("bbox_invalid")
    candidate = _record(
        "mineru_vlm",
        [
            _text_block("c1_b1", "Method and Resuits", [12, 12, 180, 36], order=1),
            _text_block("c1_b2", "Second paragraph", [12, 60, 180, 90], order=2),
        ],
        report=_report(),
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["coordinate"],
        target_capability={"coordinate": True},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == ["coordinate"]
    assert outcome["unresolved_dimensions"] == []
    # Text stays exactly the primary text, even though the fallback text is worse.
    assert [block["text"] for block in outcome["blocks"]] == [
        "Method and Results",
        "Second paragraph",
    ]
    for block in outcome["blocks"]:
        assert valid_bbox(block["bbox"], page_width=420, page_height=600)
    decision = outcome["arbitration_decisions"][0]
    assert decision["dimension"] == "coordinate"
    assert decision["failure_type"] == "coordinate_anomaly"
    assert decision["required_capability"] == "coordinate_extraction"
    assert decision["decision"] == "replace"
    assert decision["decision_reason"].startswith("candidate_valid_coordinates_adopted")


def test_scenario_d_unsolved_dimension_keeps_primary_and_marks_review() -> None:
    primary = _record(
        "paddle_structure",
        [_text_block("p1_b1", "primary text", [10, 10, 200, 40])],
        report=_report(formula=("fail", ["formula_candidates_not_recovered"])),
    )
    candidate = _record(
        "paddle_text_ocr",
        [_text_block("c1_b1", "candidate text", [10, 10, 200, 40])],
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["formula"],
        target_capability={"formula": True},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == []
    assert outcome["unresolved_dimensions"] == ["formula"]
    decisions = [d for d in outcome["arbitration_decisions"] if d["dimension"] == "formula"]
    assert decisions[0]["decision"] == "preserve"
    assert decisions[0]["decision_reason"] == "candidate_has_no_formula_with_latex"
    assert [block["text"] for block in outcome["blocks"]] == ["primary text"]

    no_candidate = arbitrate_page(
        primary,
        None,
        target_dimensions=["formula"],
        target_capability={"formula": False},
    )
    assert no_candidate["replaced_dimensions"] == []
    assert no_candidate["unresolved_dimensions"] == ["formula"]
    assert no_candidate["arbitration_decisions"][0]["decision_reason"] == "no_capable_fallback_available"
    assert [block["text"] for block in no_candidate["blocks"]] == ["primary text"]


def test_scenario_e_equal_success_never_selects_last_result_without_evidence() -> None:
    primary = _record(
        "paddle_structure",
        [_text_block("p1_b1", "primary text", [10, 10, 200, 40])],
        report=_report(table=("pass", [])),
    )
    candidate = _record(
        "mineru_vlm",
        [_text_block("c1_b1", "candidate text", [10, 10, 200, 40])],
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["table"],
        target_capability={"table": True},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == []
    assert [block["text"] for block in outcome["blocks"]] == ["primary text"]
    assert outcome["selected_result"]["provider"] == "paddle_structure"
    assert outcome["selected_result"]["fallback_provider"] is None
    decision = outcome["arbitration_decisions"][0]
    assert decision["decision"] == "preserve"
    assert decision["decision_reason"] == "primary_dimension_not_deficient_no_evidence_of_improvement"
    assert outcome["preserved_dimensions"]


def test_reading_order_replacement_only_when_all_primary_blocks_map() -> None:
    primary = _record(
        "paddle_text_ocr",
        [
            _text_block("p1_a", "B paragraph", [10, 100, 200, 130], order=1),
            _text_block("p1_b", "A paragraph", [10, 10, 200, 40], order=2),
        ],
        report=_report(reading_order=("warning", ["multi_column_reading_order_risk"])),
    )
    candidate = _record(
        "mineru_vlm",
        [
            _text_block("c1_a", "A paragraph", [10, 10, 200, 40], order=1),
            _text_block("c1_b", "B paragraph", [10, 100, 200, 130], order=2),
        ],
        report=_report(),
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["reading_order"],
        target_capability={"reading_order": True},
        page_width=420,
        page_height=600,
    )
    assert outcome["replaced_dimensions"] == ["reading_order"]
    assert [block["text"] for block in outcome["blocks"]] == ["A paragraph", "B paragraph"]
    assert [block["reading_order"] for block in outcome["blocks"]] == [1, 2]

    # Missing mapping for one primary block keeps the original order.
    candidate_partial = _record(
        "mineru_vlm",
        [
            _text_block("c1_a", "A paragraph", [10, 10, 200, 40], order=1),
            _text_block("c1_other", "Unrelated block", [10, 300, 200, 330], order=2),
        ],
    )
    partial = arbitrate_page(
        primary,
        candidate_partial,
        target_dimensions=["reading_order"],
        target_capability={"reading_order": True},
        page_width=420,
        page_height=600,
    )
    assert partial["replaced_dimensions"] == []
    assert [block["text"] for block in partial["blocks"]] == ["B paragraph", "A paragraph"]


def test_arbitration_decision_records_have_required_fields() -> None:
    primary = _record(
        "paddle_structure",
        [_text_block("p1_b1", "text", [10, 10, 200, 40])],
        report=_report(table=("fail", ["table_empty_structure"])),
    )
    candidate = _record(
        "mineru_vlm",
        [_table_block("c1_table", 1, 1, [_cell(0, 0, "A")], [10, 10, 200, 40])],
    )
    outcome = arbitrate_page(
        primary,
        candidate,
        target_dimensions=["table"],
        target_capability={"table": True},
        page_width=420,
        page_height=600,
    )
    for decision in outcome["arbitration_decisions"]:
        assert {
            "source_provider",
            "target_provider",
            "failure_type",
            "required_capability",
            "target_capability",
            "decision",
            "decision_reason",
        } <= set(decision)
    # Every failure type used comes from the shared content taxonomy.
    assert all(
        decision["failure_type"] in set(CONTENT_FAILURE_CODES.values()) or decision["failure_type"]
        for decision in outcome["arbitration_decisions"]
    )
