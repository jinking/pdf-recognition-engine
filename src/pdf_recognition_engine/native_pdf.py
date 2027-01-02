"""PyMuPDF-first native text/table extraction with a pdfplumber table fallback."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .quality.reading_order import order_blocks_column_major

_LIST_PREFIX = re.compile(r"^\s*(?:[•●▪◦]|\d+[.、)]|[一二三四五六七八九十]+[、.])")
_FORMULA_MARKERS = re.compile(r"[∑∫√≤≥≠≈±]|\\(?:frac|sqrt|sum|int)")


def extract_native_page(path: str | Path, page_index: int, password: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    import pymupdf as fitz

    warnings: list[str] = []
    document = fitz.open(path)
    try:
        if document.needs_pass and (not password or not document.authenticate(password)):
            raise ValueError("PDF password is required or incorrect")
        page = document.load_page(page_index)
        blocks: list[dict[str, Any]] = []
        table_rectangles: list[list[float]] = []
        reading_order = 1
        try:
            table_finder = page.find_tables()
            native_tables = list(table_finder.tables)
        except Exception as exc:
            native_tables = []
            warnings.append(f"PyMuPDF table extraction unavailable: {type(exc).__name__}")

        text_data = page.get_text("dict", sort=True)
        text_candidates: list[dict[str, Any]] = []
        for raw_block in text_data.get("blocks", []):
            if raw_block.get("type") != 0:
                continue
            lines = raw_block.get("lines", [])
            text = "\n".join(
                "".join(span.get("text", "") for span in line.get("spans", [])) for line in lines
            ).strip()
            if not text:
                continue
            bbox = _normalize_bbox(raw_block.get("bbox"), page.cropbox.width, page.cropbox.height)
            if bbox is None:
                warnings.append("Native text block has invalid or out-of-page coordinates")
                continue
            sizes = [float(span.get("size", 0.0)) for line in lines for span in line.get("spans", [])]
            max_size = max(sizes, default=0.0)
            block_type = _classify_text_block(text, bbox, float(page.cropbox.height), max_size)
            text_candidates.append(
                {
                    "block_id": f"p{page_index + 1}_b{reading_order}",
                    "type": block_type,
                    "text": text,
                    "bbox": bbox,
                    "reading_order": reading_order,
                    "provider": "pymupdf",
                    "warnings": [],
                    "font_size_max": max_size,
                }
            )
            reading_order += 1

        for table_index, table in enumerate(native_tables, start=1):
            try:
                rows = table.extract()
            except Exception:
                rows = []
            bbox = _normalize_bbox(getattr(table, "bbox", None), page.cropbox.width, page.cropbox.height)
            if bbox:
                table_rectangles.append(bbox)
            cells = _table_cells(rows, getattr(table, "cells", []), table_index)
            if not cells:
                continue
            row_count = len(rows)
            column_count = max((len(row) for row in rows), default=0)
            blocks.append(
                {
                    "block_id": f"p{page_index + 1}_table{table_index}",
                    "type": "table",
                    "text": None,
                    "bbox": bbox,
                    "reading_order": reading_order,
                    "provider": "pymupdf",
                    "warnings": [],
                    "table": {
                        "table_id": f"p{page_index + 1}_table{table_index}",
                        "bbox": bbox,
                        "row_count": row_count,
                        "column_count": column_count,
                        "cells": cells,
                    },
                }
            )
            reading_order += 1

        for text_block in text_candidates:
            if any(_overlap_ratio(text_block["bbox"], rect) >= 0.50 for rect in table_rectangles):
                continue
            text_block.pop("font_size_max", None)
            blocks.append(text_block)

        if not native_tables:
            fallback_blocks, fallback_warnings = _extract_pdfplumber_tables(path, page_index)
            warnings.extend(fallback_warnings)
            for block in fallback_blocks:
                block["reading_order"] = reading_order
                block["block_id"] = f"p{page_index + 1}_fallback_table{reading_order}"
                reading_order += 1
                blocks.append(block)
        blocks = order_blocks_column_major(blocks, float(page.cropbox.width))
        for index, block in enumerate(blocks, start=1):
            block["reading_order"] = index
        return blocks, warnings
    finally:
        document.close()


def _classify_text_block(text: str, bbox: list[float], page_height: float, font_size: float) -> str:
    if _FORMULA_MARKERS.search(text):
        return "formula"
    if _LIST_PREFIX.search(text):
        return "list"
    if bbox[1] <= page_height * 0.04:
        return "header"
    if bbox[3] >= page_height * 0.96:
        return "footer"
    if font_size >= 15.0 and len(text) <= 160:
        return "heading"
    if font_size > 0 and font_size < 8.0:
        return "footnote"
    return "paragraph"


def _normalize_bbox(raw_bbox: Any, page_width: float, page_height: float) -> list[float] | None:
    if not raw_bbox or len(raw_bbox) < 4:
        return None
    x0, y0, x1, y1 = (float(value) for value in raw_bbox[:4])
    bbox = [max(0.0, x0), max(0.0, y0), min(page_width, x1), min(page_height, y1)]
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        return None
    return bbox


def _table_cells(rows: list[list[Any]], cell_boxes: Any, table_index: int) -> list[dict[str, Any]]:
    if not rows:
        return []
    cells = []
    flat_index = 0
    for row_index, row in enumerate(rows):
        for column_index, value in enumerate(row):
            raw_box = cell_boxes[flat_index] if flat_index < len(cell_boxes) else None
            flat_index += 1
            bbox = [float(part) for part in raw_box] if raw_box and len(raw_box) == 4 else None
            cells.append(
                {
                    "row_index": row_index,
                    "column_index": column_index,
                    "row_span": 1,
                    "column_span": 1,
                    "text": "" if value is None else str(value).strip(),
                    "bbox": bbox,
                    "is_header": row_index == 0,
                }
            )
    return cells


def _extract_pdfplumber_tables(path: str | Path, page_index: int) -> tuple[list[dict[str, Any]], list[str]]:
    try:
        import pdfplumber
    except ImportError:
        return [], ["pdfplumber fallback unavailable; install project dependencies"]
    warnings: list[str] = []
    blocks: list[dict[str, Any]] = []
    try:
        with pdfplumber.open(path) as pdf:
            page = pdf.pages[page_index]
            for table_index, table in enumerate(page.find_tables(), start=1):
                rows = table.extract() or []
                column_count = max((len(row) for row in rows), default=0)
                cells = []
                for row_index, row in enumerate(rows):
                    for column_index, value in enumerate(row):
                        cells.append(
                            {
                                "row_index": row_index,
                                "column_index": column_index,
                                "row_span": 1,
                                "column_span": 1,
                                "text": "" if value is None else str(value).strip(),
                                "is_header": row_index == 0,
                            }
                        )
                bbox = [float(value) for value in table.bbox]
                blocks.append(
                    {
                        "block_id": f"p{page_index + 1}_pdfplumber_table{table_index}",
                        "type": "table",
                        "text": None,
                        "bbox": bbox,
                        "reading_order": table_index,
                        "provider": "pdfplumber",
                        "warnings": ["Fallback table cells do not include per-cell coordinates"],
                        "table": {
                            "table_id": f"p{page_index + 1}_pdfplumber_table{table_index}",
                            "bbox": bbox,
                            "row_count": len(rows),
                            "column_count": column_count,
                            "cells": cells,
                        },
                    }
                )
    except Exception as exc:
        warnings.append(f"pdfplumber table fallback failed: {type(exc).__name__}")
    return blocks, warnings


def _overlap_ratio(left: list[float], right: list[float]) -> float:
    width = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    height = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    intersection = width * height
    area = max(1e-9, (left[2] - left[0]) * (left[3] - left[1]))
    return intersection / area
