from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import _merge_native_and_provider_blocks, run_document
from pdf_recognition_engine.markdown import render_markdown
from pdf_recognition_engine.providers.base import ProviderError, ProviderResult
from pdf_recognition_engine.validation import validate_document


def make_native_pdf(path: Path, text: str = "A clean native PDF page with extractable text.") -> None:
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_text((45, 75), text, fontsize=12)
    page.insert_text((45, 120), "This second line supports a stable native text layer.", fontsize=11)
    document.save(path)
    document.close()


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


def make_complex_native_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    for x in (40, 140, 240, 340, 440, 540):
        page.draw_line((x, 55), (x, 295), color=(0, 0, 0), width=0.8)
    for y in range(55, 296, 30):
        page.draw_line((40, y), (540, y), color=(0, 0, 0), width=0.8)
    for row in range(8):
        for column in range(5):
            page.insert_text(
                (45 + column * 100, 75 + row * 30),
                f"R{row} C{column} source",
                fontsize=8,
            )
    document.save(path)
    document.close()


def make_two_column_native_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    for row in range(6):
        page.insert_text((45, 80 + row * 36), f"Left column source line {row} has text.", fontsize=11)
        page.insert_text((340, 80 + row * 36), f"Right column source line {row} has text.", fontsize=11)
    document.save(path)
    document.close()


def make_hybrid_pdf(path: Path) -> None:
    import io

    from PIL import Image

    image_buffer = io.BytesIO()
    Image.new("RGB", (400, 600), "white").save(image_buffer, format="PNG")
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    page.insert_image(fitz.Rect(0, 0, 400, 600), stream=image_buffer.getvalue())
    page.insert_text((420, 100), "Native text on the right side remains locally extractable.", fontsize=12)
    page.insert_text((420, 140), "A second clear text line protects the native text layer.", fontsize=11)
    document.save(path)
    document.close()


class FailedPaddle:
    provider_name = "paddleocr"

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        raise ProviderError("paddleocr", "http_503", "temporary failure", retryable=False)


class SuccessfulMinerU:
    provider_name = "mineru"

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        return ProviderResult(
            provider="mineru",
            model_sku="vlm",
            api_version="api/v4",
            blocks=[
                {
                    "block_id": f"p{page.page_number}_test",
                    "type": "paragraph",
                    "text": "recognized text",
                    "bbox": [5, 5, 150, 30],
                    "reading_order": 1,
                    "provider": "mineru",
                    "warnings": [],
                }
            ],
        )


def settings(tmp_path: Path) -> Settings:
    return Settings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out")


def test_native_run_writes_schema_valid_json_and_json_derived_markdown(tmp_path: Path) -> None:
    source = tmp_path / "native.pdf"
    make_native_pdf(source)

    document = run_document(source, tmp_path / "out", settings=settings(tmp_path))
    output_dir = tmp_path / "out" / document["document"]["document_id"]
    persisted = json.loads((output_dir / "document.json").read_text(encoding="utf-8"))

    assert document["pages"][0]["route"] == "native_pdf"
    assert document["pages"][0]["status"] == "completed"
    assert document["processing"]["pages"][0]["route_decision"]["reason"]
    assert validate_document(document) == []
    assert (output_dir / "document.md").read_text(encoding="utf-8") == render_markdown(persisted)


def test_unconfigured_ocr_is_an_explicit_page_failure(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)

    document = run_document(source, tmp_path / "out", settings=settings(tmp_path))

    page = document["pages"][0]
    assert page["route"] == "paddle_text_ocr"
    assert page["status"] == "failed"
    assert page["processing_attempts"][0]["error_code"] == "BLOCKED_EXTERNAL_CONFIGURATION"
    assert len(document["pages"]) == document["document"]["page_count"]
    assert validate_document(document) == []


def test_scanned_math_page_uses_image_side_preflight_in_default_route(tmp_path: Path) -> None:
    source = tmp_path / "math-scan.pdf"
    make_math_scan_pdf(source)

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"mineru_vlm": SuccessfulMinerU()},
    )

    page = document["pages"][0]
    preflight = document["processing"]["pages"][0]["preflight"]
    assert preflight["formula_visual_candidate_count"] >= 3
    assert page["route"] == "mineru_vlm"
    assert page["processing_attempts"][0]["provider"] == "mineru"
    assert validate_document(document) == []


def test_failed_paddle_escalates_once_to_mineru(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": FailedPaddle(), "mineru_vlm": SuccessfulMinerU()},
    )

    page = document["pages"][0]
    assert page["route"] == "mineru_vlm"
    assert page["status"] == "completed"
    assert len(page["processing_attempts"]) == 2
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == ["paddle_text_ocr", "mineru"]
    assert validate_document(document) == []


def test_successful_mineru_merge_preserves_passing_native_text(tmp_path: Path) -> None:
    source = tmp_path / "complex.pdf"
    make_complex_native_pdf(source)

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"mineru_vlm": SuccessfulMinerU()},
    )

    page = document["pages"][0]
    assert page["route"] == "mixed"
    assert any(block["provider"] == "pymupdf" for block in page["blocks"])
    assert any(block["provider"] == "mineru" for block in page["blocks"])
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == ["pymupdf", "mineru"]
    assert validate_document(document) == []


def test_usable_two_column_native_page_stays_local_at_score_40(tmp_path: Path) -> None:
    source = tmp_path / "two-columns.pdf"
    make_two_column_native_pdf(source)

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"mineru_vlm": SuccessfulMinerU()},
    )

    page = document["pages"][0]
    route = document["processing"]["pages"][0]["route_decision"]
    assert route["layout_complexity_score"] == 40
    assert route["route"] == "native_pdf"
    assert page["route"] == "native_pdf"
    assert [attempt["provider"] for attempt in page["processing_attempts"]] == ["pymupdf"]


def test_block_merge_keeps_native_table_when_provider_table_is_empty() -> None:
    native_table = {
        "block_id": "native_table",
        "type": "table",
        "text": None,
        "bbox": [10, 10, 100, 100],
        "reading_order": 1,
        "table": {
            "row_count": 1,
            "column_count": 1,
            "cells": [{"row_index": 0, "column_index": 0, "text": "kept"}],
        },
    }
    empty_provider_table = {
        "block_id": "empty_provider_table",
        "type": "table",
        "text": None,
        "bbox": [10, 10, 100, 100],
        "reading_order": 1,
        "table": {
            "row_count": 1,
            "column_count": 1,
            "cells": [{"row_index": 0, "column_index": 0, "text": ""}],
            "html": "<table><tr><td></td></tr></table>",
        },
    }

    merged = _merge_native_and_provider_blocks([native_table], [empty_provider_table])

    assert [block["block_id"] for block in merged] == ["native_table"]


def test_block_merge_deduplicates_text_only_at_overlapping_locations() -> None:
    native = {
        "block_id": "native",
        "type": "paragraph",
        "text": "repeated phrase",
        "bbox": [10, 10, 100, 40],
        "reading_order": 1,
    }
    provider_duplicate = {
        "block_id": "provider_duplicate",
        "type": "paragraph",
        "text": "repeated phrase",
        "bbox": [10, 10, 100, 40],
        "reading_order": 1,
    }
    provider_distinct_region = {
        "block_id": "provider_distinct_region",
        "type": "paragraph",
        "text": "repeated phrase",
        "bbox": [210, 10, 300, 40],
        "reading_order": 2,
    }

    merged = _merge_native_and_provider_blocks([native], [provider_duplicate, provider_distinct_region])

    assert [block["block_id"] for block in merged] == ["native", "provider_distinct_region"]


def test_block_merge_preserves_provider_reading_order_for_columns() -> None:
    provider_blocks = [
        {"block_id": "left_top", "type": "paragraph", "text": "a", "bbox": [10, 10, 100, 30], "reading_order": 1},
        {"block_id": "left_bottom", "type": "paragraph", "text": "b", "bbox": [10, 100, 100, 120], "reading_order": 2},
        {"block_id": "right_top", "type": "paragraph", "text": "c", "bbox": [210, 10, 300, 30], "reading_order": 3},
    ]

    merged = _merge_native_and_provider_blocks([], provider_blocks)

    assert [block["block_id"] for block in merged] == ["left_top", "left_bottom", "right_top"]


def test_hybrid_page_routes_to_visual_provider_and_marks_missing_region_work(tmp_path: Path) -> None:
    source = tmp_path / "hybrid.pdf"
    make_hybrid_pdf(source)

    document = run_document(source, tmp_path / "out", settings=settings(tmp_path))

    page = document["pages"][0]
    assert page["source_type"] == "hybrid"
    assert document["processing"]["pages"][0]["route_decision"]["route"] == "mineru_vlm"
    assert page["route"] == "native_pdf"
    assert page["status"] == "partial"
    assert any("native PDF text as a partial fallback" in item for item in page["warnings"])
    assert validate_document(document) == []


def test_resume_reuses_completed_native_page(tmp_path: Path) -> None:
    source = tmp_path / "native.pdf"
    make_native_pdf(source)
    output_dir = tmp_path / "out"

    run_document(source, output_dir, settings=settings(tmp_path))
    resumed = run_document(source, output_dir, settings=settings(tmp_path), resume=True)

    assert "Reused completed page" in resumed["processing"]["pages"][0]["route_decision"]["reason"]
