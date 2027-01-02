"""Regression tests for conservative fallback-result arbitration."""

from __future__ import annotations

from pdf_recognition_engine.orchestration.arbitration import arbitrate_page_results
from pdf_recognition_engine.quality import evaluate_page_quality


def _record(blocks: list[dict], route: str) -> dict:
    provider = "mineru" if route == "mineru_vlm" else "paddleocr"
    source_asset_id = "source_page"
    payload_asset_id = f"raw_{provider}"
    regions = []
    for index, block in enumerate(blocks):
        region_id = f"{route}_region_{index + 1}"
        block["provider"] = provider
        block["region_ids"] = [region_id]
        regions.append(
            {
                "region_id": region_id,
                "page_number": 1,
                "provider": provider,
                "source_asset_id": source_asset_id,
                "provider_payload_asset_id": payload_asset_id,
            }
        )
    return {
        "page_number": 1,
        "status": "completed",
        "route": route,
        "source_type": "scanned_pdf",
        "page_width": 200.0,
        "page_height": 200.0,
        "coordinate_system": "pdf_point",
        "source_page_asset_id": source_asset_id,
        "regions": regions,
        "blocks": blocks,
        "warnings": [],
        "assets": [
            {"asset_id": source_asset_id, "type": "source_page_image"},
            {"asset_id": payload_asset_id, "type": "provider_raw_json"},
        ],
        "processing_attempts": [],
    }


def _paragraph(block_id: str, text: str) -> dict:
    return {
        "block_id": block_id,
        "type": "paragraph",
        "text": text,
        "bbox": [10.0, 10.0, 180.0, 30.0],
        "reading_order": 1,
        "region_ids": [],
        "provider": "mineru",
    }


def test_fallback_table_is_merged_without_replacing_primary_text() -> None:
    primary = _record([_paragraph("primary_text", "better primary text")], "mineru_vlm")
    candidate = _record(
        [
            _paragraph("candidate_text", "worse candidate text"),
            {
                "block_id": "candidate_table",
                "type": "table",
                "text": "",
                "bbox": [10.0, 40.0, 180.0, 100.0],
                "reading_order": 2,
                "region_ids": [],
                "provider": "paddleocr",
                "table": {
                    "row_count": 1,
                    "column_count": 1,
                    "cells": [
                        {
                            "row_index": 0,
                            "column_index": 0,
                            "row_span": 1,
                            "column_span": 1,
                            "text": "verified cell",
                        }
                    ],
                },
            },
        ],
        "paddle_structure",
    )
    features = {"table_candidate_count": 1}
    primary_report = evaluate_page_quality(
        primary, features, assets=[], fallback_available=False, budget_remaining=1
    )
    candidate_report = evaluate_page_quality(
        candidate, features, assets=[], fallback_available=False, budget_remaining=0
    )

    outcome = arbitrate_page_results(
        primary, candidate, primary_report, candidate_report
    )

    assert outcome.adopted is True
    assert outcome.record["route"] == "mixed"
    texts = [
        block.get("text")
        for block in outcome.record["blocks"]
        if block.get("type") == "paragraph"
    ]
    assert texts == ["better primary text"]
    tables = [block for block in outcome.record["blocks"] if block.get("type") == "table"]
    assert len(tables) == 1
    assert tables[0]["table"]["cells"][0]["text"] == "verified cell"


def test_unresolved_fallback_keeps_primary_result_unchanged() -> None:
    primary = _record([_paragraph("primary_text", "better primary text")], "mineru_vlm")
    candidate = _record([_paragraph("candidate_text", "worse candidate text")], "paddle_structure")
    features = {"table_candidate_count": 1}
    primary_report = evaluate_page_quality(
        primary, features, assets=[], fallback_available=False, budget_remaining=1
    )
    candidate_report = evaluate_page_quality(
        candidate, features, assets=[], fallback_available=False, budget_remaining=0
    )

    outcome = arbitrate_page_results(
        primary, candidate, primary_report, candidate_report
    )

    assert outcome.adopted is False
    assert outcome.record is primary
    assert outcome.reason.startswith("arbitration_retained_primary_unresolved:")
    assert [block["text"] for block in outcome.record["blocks"]] == ["better primary text"]
