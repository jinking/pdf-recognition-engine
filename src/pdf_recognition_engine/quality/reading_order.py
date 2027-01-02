"""Column-aware reading order detection and quality checks."""

from __future__ import annotations

import math
from typing import Any

from .models import DimensionReport


def _bbox(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    try:
        numbers = [float(item) for item in value[:4]]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in numbers):
        return None
    if numbers[2] <= numbers[0] or numbers[3] <= numbers[1]:
        return None
    return numbers


def _block_box(block: dict[str, Any]) -> list[float] | None:
    return _bbox(block.get("bbox"))


def detect_column_gutters(
    blocks: list[dict[str, Any]], page_width: float
) -> list[tuple[float, float]]:
    """Return vertical whitespace gutters separating distinct text columns."""

    if not page_width or page_width <= 0:
        return []
    boxes: list[list[float]] = []
    for block in blocks:
        if block.get("type") in {"figure"}:
            continue
        box = _block_box(block)
        if box is None:
            continue
        # Full-width blocks (title, table, footer) must not hide a gutter.
        if box[2] - box[0] >= page_width * 0.65:
            continue
        boxes.append(box)
    if len(boxes) < 4:
        return []
    intervals = sorted((box[0], box[2]) for box in boxes)
    merged: list[list[float]] = []
    for start, end in intervals:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    minimum_gap = max(8.0, page_width * 0.05)
    gutters: list[tuple[float, float]] = []
    for left, right in zip(merged, merged[1:]):
        gap_start, gap_end = left[1], right[0]
        if gap_end - gap_start < minimum_gap:
            continue
        left_count = sum(1 for box in boxes if box[2] <= gap_start + 1e-6)
        right_count = sum(1 for box in boxes if box[0] >= gap_end - 1e-6)
        if left_count >= 2 and right_count >= 2:
            gutters.append((gap_start, gap_end))
    return gutters


def _column_index(box: list[float], gutters: list[tuple[float, float]]) -> int:
    center = (box[0] + box[2]) / 2.0
    index = 0
    for gap_start, gap_end in gutters:
        if center > gap_start and center < gap_end:
            # A center inside a gutter is ambiguous; keep it attached to the
            # nearest column on the left.
            break
        if center >= gap_end:
            index += 1
    return index


def detect_columns(blocks: list[dict[str, Any]], page_width: float) -> int:
    gutters = detect_column_gutters(blocks, page_width)
    return len(gutters) + 1 if gutters else 1


def order_blocks_column_major(
    blocks: list[dict[str, Any]], page_width: float
) -> list[dict[str, Any]]:
    """Order blocks with column-aware reading order instead of naive y-sorting.

    Full-width blocks split the page into horizontal bands; inside each band
    blocks are read column by column (left to right, top to bottom).  Blocks
    without a usable bbox keep their original relative position at the end of
    their band.
    """

    if len(blocks) < 2 or not page_width or page_width <= 0:
        return list(blocks)
    boxes = {id(block): _block_box(block) for block in blocks}
    full_width: list[tuple[int, dict[str, Any], list[float]]] = []
    for index, block in enumerate(blocks):
        box = boxes[id(block)]
        if box is None:
            continue
        if box[2] - box[0] >= page_width * 0.65:
            full_width.append((index, block, box))
    full_width.sort(key=lambda item: (item[2][1], item[2][0], item[0]))
    gutters = detect_column_gutters(blocks, page_width)

    keyed: list[tuple[tuple[float, int, float, float, int], dict[str, Any]]] = []
    full_width_ids = {id(block) for _, block, _ in full_width}
    for index, block in enumerate(blocks):
        box = boxes[id(block)]
        if id(block) in full_width_ids:
            position = next(
                order
                for order, (_, candidate, _) in enumerate(full_width)
                if candidate is block
            )
            key = (float(2 * position + 1), 0, box[1], box[0], index)
        else:
            if box is None:
                key = (10_000.0, 0, 0.0, 0.0, index)
            else:
                above = sum(
                    1 for _, _, other in full_width if other[1] < box[1]
                )
                column = _column_index(box, gutters) if gutters else 0
                key = (float(2 * above), column, box[1], box[0], index)
        keyed.append((key, block))
    keyed.sort(key=lambda item: item[0])
    return [block for _, block in keyed]


def _actual_order(blocks: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    orders: list[int] = []
    for block in blocks:
        value = block.get("reading_order")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        orders.append(value)
    return [block for _, block in sorted(zip(orders, blocks), key=lambda item: item[0])]


def evaluate_reading_order(
    page: dict[str, Any], features: dict[str, Any]
) -> DimensionReport:
    report = DimensionReport("reading_order")
    if page.get("status") == "skipped":
        report.applicable = False
        return report
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    if len(blocks) < 2:
        report.applicable = False
        report.engineering_indicators = {"block_count": len(blocks)}
        return report

    orders = [block.get("reading_order") for block in blocks]
    invalid_orders = [
        value
        for value in orders
        if isinstance(value, bool) or not isinstance(value, int)
    ]
    duplicate_orders = sorted(
        {value for value in orders if isinstance(value, int) and orders.count(value) > 1}
    )
    actual = _actual_order(blocks)
    page_width = page.get("page_width")
    page_width = float(page_width) if isinstance(page_width, (int, float)) and not isinstance(page_width, bool) and page_width > 0 else 0.0
    gutters = detect_column_gutters(blocks, page_width) if page_width else []
    detected_columns = len(gutters) + 1 if gutters else 1
    preflight_columns = features.get("column_count_candidate")
    column_count = max(
        detected_columns,
        int(preflight_columns) if isinstance(preflight_columns, int) and not isinstance(preflight_columns, bool) else 1,
    )
    order_matches_columns = None
    if detected_columns >= 2 and actual is not None:
        expected = order_blocks_column_major(blocks, page_width)
        order_matches_columns = [id(block) for block in expected] == [id(block) for block in actual]

    report.engineering_indicators = {
        "block_count": len(blocks),
        "detected_column_count": detected_columns,
        "preflight_column_count_candidate": preflight_columns,
        "multi_column": column_count >= 2,
        "column_aware_order_verified": order_matches_columns,
        "duplicate_reading_order_count": len(duplicate_orders),
        "invalid_reading_order_count": len(invalid_orders),
    }
    if invalid_orders:
        report.failure(
            "reading_order_invalid",
            f"{len(invalid_orders)} block(s) have a non-integer reading_order",
        )
    if duplicate_orders:
        report.failure(
            "reading_order_duplicate",
            "Duplicate reading_order values: " + ", ".join(str(item) for item in duplicate_orders),
        )
    if detected_columns >= 2 and order_matches_columns is False:
        report.warning(
            "multi_column_reading_order_risk",
            f"Blocks are not ordered column-by-column on a {detected_columns}-column page",
        )
    elif column_count >= 2 and detected_columns < 2:
        report.warning(
            "multi_column_reading_order_risk",
            "Preflight detected a multi-column layout but column-major reading order could not be verified",
        )
    elif features.get("reading_order_risk") is True:
        report.warning(
            "reading_order_visual_risk",
            "Preflight reported a visual reading-order risk (overlap or column signal)",
        )
    return report
