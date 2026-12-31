"""Markdown-derived block view shared by provider adapters.

Markdown never carries source coordinates.  Blocks built from it keep
``bbox = None`` and carry an explicit warning; adapters record the same view as
block-level regions with ``alignment_status = "unverified"``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any


def markdown_blocks(
    text: str,
    page_number: int,
    provider_name: str,
    start_order: int,
    *,
    asset_path_map: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    output: list[dict[str, Any]] = []
    lines = text.splitlines()
    order = start_order
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue
        image = re.fullmatch(r"!\[([^]]*)\]\((.+?)\)", line)
        if image:
            source = image.group(2).strip().strip("<>")
            asset_id = (asset_path_map or {}).get(source) or (asset_path_map or {}).get(
                PurePosixPath(source).name
            )
            output.append(
                markdown_block(
                    page_number,
                    provider_name,
                    order,
                    image.group(1),
                    "figure",
                    asset_id=asset_id,
                    warnings=[
                        "PaddleOCR image reference does not include a mappable source coordinate"
                        if asset_id
                        else "PaddleOCR image reference has no downloaded local asset"
                    ],
                )
            )
            order += 1
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            output.append(
                markdown_block(
                    page_number,
                    provider_name,
                    order,
                    heading.group(2),
                    "heading",
                    heading_level=len(heading.group(1)),
                )
            )
            order += 1
            index += 1
            continue
        if line.startswith("|"):
            table_lines = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                table_lines.append(lines[index].strip())
                index += 1
            rows = [
                split_md_row(row)
                for row in table_lines
                if not re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?", row)
            ]
            if rows:
                column_count = max(len(row) for row in rows)
                cells = [
                    {
                        "row_index": row_index,
                        "column_index": column_index,
                        "row_span": 1,
                        "column_span": 1,
                        "text": value,
                        "is_header": row_index == 0,
                    }
                    for row_index, row in enumerate(rows)
                    for column_index, value in enumerate(row)
                ]
                output.append(
                    {
                        "block_id": f"p{page_number}_paddle_b{order}",
                        "type": "table",
                        "text": None,
                        "bbox": None,
                        "reading_order": order,
                        "provider": provider_name,
                        "warnings": ["PaddleOCR returned a Markdown table without cell geometry"],
                        "table": {
                            "table_id": f"p{page_number}_paddle_table{order}",
                            "bbox": None,
                            "row_count": len(rows),
                            "column_count": column_count,
                            "cells": cells,
                        },
                    }
                )
                order += 1
            continue
        if line.startswith("$") or re.search(r"\\(?:frac|sqrt|sum|int)", line):
            latex = line.strip("$").strip()
            output.append(
                {
                    "block_id": f"p{page_number}_paddle_b{order}",
                    "type": "formula",
                    "text": line,
                    "bbox": None,
                    "reading_order": order,
                    "provider": provider_name,
                    "warnings": [],
                    "formula": {
                        "raw_text": line,
                        "latex": latex,
                        "recognition_status": "recognized",
                    },
                }
            )
        else:
            output.append(markdown_block(page_number, provider_name, order, line, "paragraph"))
        order += 1
        index += 1
    return output, order


def markdown_block(
    page_number: int,
    provider_name: str,
    order: int,
    text: str,
    block_type: str,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "block_id": f"p{page_number}_paddle_b{order}",
        "type": block_type,
        "text": text.strip(),
        "bbox": None,
        "reading_order": order,
        "provider": provider_name,
        "warnings": ["Provider Markdown did not include a mappable source coordinate"],
        **extra,
    }


def split_md_row(row: str) -> list[str]:
    value = row.strip().strip("|")
    return [cell.strip().replace("\\|", "|") for cell in value.split("|")]
