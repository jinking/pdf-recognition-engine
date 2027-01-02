"""Table quality dimension (engineering checks)."""

from __future__ import annotations

from typing import Any

from .models import DimensionReport


def evaluate_table(page: dict[str, Any], features: dict[str, Any]) -> DimensionReport:
    report = DimensionReport("table")
    if page.get("status") == "skipped":
        report.applicable = False
        return report
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    tables = [block for block in blocks if block.get("type") == "table"]
    table_candidates = int(features.get("table_candidate_count") or 0)

    if not tables and not table_candidates:
        report.applicable = False
        report.engineering_indicators = {
            "table_candidate_count": table_candidates,
            "table_block_count": 0,
        }
        return report

    total_rows = 0
    total_columns = 0
    total_cells = 0
    empty_cells = 0
    out_of_range_cells = 0
    invalid_structures = 0
    for block in tables:
        table = block.get("table")
        if not isinstance(table, dict):
            invalid_structures += 1
            report.failure(
                "table_payload_missing",
                f"Table block {block.get('block_id')!r} has no table payload",
            )
            continue
        row_count = table.get("row_count")
        column_count = table.get("column_count")
        cells = table.get("cells")
        if (
            not isinstance(row_count, int)
            or isinstance(row_count, bool)
            or row_count < 0
            or not isinstance(column_count, int)
            or isinstance(column_count, bool)
            or column_count < 0
            or not isinstance(cells, list)
        ):
            invalid_structures += 1
            report.failure(
                "table_invalid_structure",
                f"Table block {block.get('block_id')!r} has invalid row/column/cell structure",
            )
            continue
        total_rows += row_count
        total_columns += column_count
        total_cells += len(cells)
        if row_count == 0 or column_count == 0:
            invalid_structures += 1
            report.failure(
                "table_empty_structure",
                f"Table block {block.get('block_id')!r} has zero rows or columns",
            )
            continue
        for cell in cells:
            if not isinstance(cell, dict):
                out_of_range_cells += 1
                continue
            row_index = cell.get("row_index")
            column_index = cell.get("column_index")
            text = str(cell.get("text") or "").strip()
            if not text:
                empty_cells += 1
            if (
                not isinstance(row_index, int)
                or not isinstance(column_index, int)
                or row_index < 0
                or column_index < 0
                or row_index >= row_count
                or column_index >= column_count
                or int(cell.get("row_span") or 0) < 1
                or int(cell.get("column_span") or 0) < 1
            ):
                out_of_range_cells += 1
        if cells and empty_cells == len(cells):
            report.failure(
                "table_empty_cells",
                f"Table block {block.get('block_id')!r} has no non-empty cells",
            )

    if table_candidates and not tables:
        report.failure(
            "table_candidate_not_recovered",
            f"Preflight detected {table_candidates} table candidate(s) but no table block was recovered",
        )
    if out_of_range_cells:
        report.failure(
            "table_cell_index_out_of_range",
            f"{out_of_range_cells} table cell(s) are outside the declared row/column grid",
        )
    if empty_cells:
        report.warning(
            "table_empty_cells_present",
            f"{empty_cells} table cell(s) are empty",
        )
    report.engineering_indicators = {
        "table_candidate_count": table_candidates,
        "table_block_count": len(tables),
        "total_rows": total_rows,
        "total_columns": total_columns,
        "total_cells": total_cells,
        "empty_cell_count": empty_cells,
        "out_of_range_cell_count": out_of_range_cells,
        "invalid_structure_count": invalid_structures,
    }
    return report
