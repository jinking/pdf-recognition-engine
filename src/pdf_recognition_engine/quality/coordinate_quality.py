"""Coordinate quality dimension: finite values, bounds and explicit frames."""

from __future__ import annotations

import math
from typing import Any

from .models import DimensionReport

COORDINATE_BOUNDS = {
    "normalized_0_1": 1.0,
    "normalized_0_1000": 1000.0,
}


def _finite(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _numbers(value: Any) -> list[float] | None:
    if _finite(value):
        return [float(value)]
    if isinstance(value, (list, tuple)):
        result: list[float] = []
        for item in value:
            nested = _numbers(item)
            if nested is None:
                return None
            result.extend(nested)
        return result
    return None


def _xyxy_bounds(
    coordinates: Any, coordinate_system: str, page_width: float, page_height: float
) -> list[float] | None:
    numbers = _numbers(coordinates)
    if numbers is None:
        return None
    if coordinate_system in COORDINATE_BOUNDS:
        bound = COORDINATE_BOUNDS[coordinate_system]
        return [0.0, 0.0, bound, bound]
    if coordinate_system == "pdf_point":
        return [0.0, 0.0, page_width, page_height]
    return None


def _check_box_shape(coordinates: Any) -> str | None:
    if not isinstance(coordinates, (list, tuple)) or not coordinates:
        return "empty coordinates"
    if isinstance(coordinates[0], (list, tuple)):
        if len(coordinates) < 3:
            return "polygon has fewer than 3 points"
        xs = []
        ys = []
        for point in coordinates:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                return "polygon point is malformed"
            if not (_finite(point[0]) and _finite(point[1])):
                return "polygon point is non-finite"
            xs.append(float(point[0]))
            ys.append(float(point[1]))
        if max(xs) <= min(xs) or max(ys) <= min(ys):
            return "polygon has zero area"
        return None
    if len(coordinates) != 4:
        return "xyxy box must have 4 coordinates"
    if not all(_finite(item) for item in coordinates):
        return "xyxy box contains a non-finite value"
    x0, y0, x1, y1 = (float(item) for item in coordinates)
    if x1 <= x0 or y1 <= y0:
        return "xyxy box has non-positive area"
    return None


def _validate_provider_bbox(
    provider_bbox: Any,
    *,
    page_width: float,
    page_height: float,
) -> list[str]:
    if provider_bbox is None:
        return []
    if not isinstance(provider_bbox, dict):
        return ["provider_bbox is not an object"]
    system = provider_bbox.get("coordinate_system")
    coordinates = provider_bbox.get("coordinates")
    problems: list[str] = []
    shape_problem = _check_box_shape(coordinates)
    if shape_problem:
        problems.append(shape_problem)
    if not isinstance(system, str) or system == "unknown":
        problems.append("provider_bbox coordinate_system is unknown")
        return problems
    if system == "pixel_top_left":
        width = provider_bbox.get("image_width")
        height = provider_bbox.get("image_height")
        bounds: list[float] | None = None
        if (
            isinstance(width, (int, float))
            and not isinstance(width, bool)
            and width > 0
            and isinstance(height, (int, float))
            and not isinstance(height, bool)
            and height > 0
        ):
            bounds = [0.0, 0.0, float(width), float(height)]
    else:
        bounds = _xyxy_bounds(coordinates, system, page_width, page_height)
        if bounds is None:
            return problems + [f"unsupported provider coordinate_system {system!r}"]
    numbers = _numbers(coordinates)
    if bounds is not None and numbers is not None:
        tolerance = 0.01 * max(bounds[2] - bounds[0], bounds[3] - bounds[1], 1.0)
        xs = numbers[0::2]
        ys = numbers[1::2]
        if xs and ys and (
            min(xs) < bounds[0] - tolerance
            or max(xs) > bounds[2] + tolerance
            or min(ys) < bounds[1] - tolerance
            or max(ys) > bounds[3] + tolerance
        ):
            problems.append("provider_bbox coordinates exceed the declared coordinate bounds")
    return problems


def _validate_region_box(
    region: dict[str, Any],
    *,
    page_width: float,
    page_height: float,
    render_dpi: float | None,
) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    bbox = region.get("bbox")
    if bbox is None:
        return problems
    if not isinstance(bbox, dict):
        return [("coordinate_invalid_box", "region bbox is not an object")]
    coordinates = bbox.get("coordinates")
    shape_problem = _check_box_shape(coordinates)
    if shape_problem:
        code = "coordinate_non_finite" if "non-finite" in shape_problem else "coordinate_invalid_box"
        problems.append((code, shape_problem))
    system = bbox.get("coordinate_system")
    numbers = _numbers(coordinates)
    if numbers is None:
        if not any("non-finite" in message for _, message in problems):
            problems.append(("coordinate_non_finite", "region bbox contains non-finite coordinates"))
        return problems
    if system == "pixel_top_left":
        width = bbox.get("image_width")
        height = bbox.get("image_height")
        if not (
            isinstance(width, (int, float))
            and not isinstance(width, bool)
            and width > 0
            and isinstance(height, (int, float))
            and not isinstance(height, bool)
            and height > 0
        ):
            if render_dpi:
                width = page_width * float(render_dpi) / 72.0
                height = page_height * float(render_dpi) / 72.0
            else:
                return problems
        bounds = [0.0, 0.0, float(width), float(height)]
    elif system == "pdf_point":
        bounds = [0.0, 0.0, page_width, page_height]
    elif system in COORDINATE_BOUNDS:
        bound = COORDINATE_BOUNDS[system]
        bounds = [0.0, 0.0, bound, bound]
    else:
        return problems + [("coordinate_system_unknown", f"unsupported region coordinate_system {system!r}")]
    tolerance = max(1.0, 0.005 * max(bounds[2], bounds[3], 1.0))
    xs = numbers[0::2]
    ys = numbers[1::2]
    if xs and ys and (
        min(xs) < bounds[0] - tolerance
        or max(xs) > bounds[2] + tolerance
        or min(ys) < bounds[1] - tolerance
        or max(ys) > bounds[3] + tolerance
    ):
        problems.append(("coordinate_out_of_bounds", "region bbox exceeds the page/image bounds"))
    return problems


def evaluate_coordinate(page: dict[str, Any]) -> DimensionReport:
    report = DimensionReport("coordinate")
    if page.get("status") == "skipped":
        report.applicable = False
        return report
    page_width = page.get("page_width")
    page_height = page.get("page_height")
    if not (
        _finite(page_width)
        and _finite(page_height)
        and float(page_width) > 0
        and float(page_height) > 0
    ):
        report.failure("coordinate_invalid_page_geometry", "Page width/height is not a finite positive number")
        return report
    page_width = float(page_width)
    page_height = float(page_height)
    render_dpi = page.get("render_dpi")
    render_dpi = (
        float(render_dpi)
        if _finite(render_dpi) and float(render_dpi) > 0
        else None
    )
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    regions = [region for region in page.get("regions", []) if isinstance(region, dict)]
    if not blocks and not regions:
        report.applicable = False
        return report

    tolerance = 1.0
    block_out_of_bounds = 0
    block_invalid = 0
    block_non_finite = 0
    block_missing = 0
    for block in blocks:
        bbox = block.get("bbox")
        if bbox is None:
            block_missing += 1
            continue
        numbers = _numbers(bbox)
        if numbers is None:
            block_non_finite += 1
            report.failure(
                "coordinate_non_finite",
                f"Block {block.get('block_id')!r} bbox contains non-finite or non-numeric values",
            )
            continue
        if len(numbers) != 4:
            block_invalid += 1
            report.failure(
                "coordinate_invalid_box",
                f"Block {block.get('block_id')!r} bbox is not an xyxy box",
            )
            continue
        x0, y0, x1, y1 = numbers
        if x1 <= x0 or y1 <= y0:
            block_invalid += 1
            report.failure(
                "coordinate_invalid_box",
                f"Block {block.get('block_id')!r} bbox has non-positive area",
            )
            continue
        if (
            x0 < -tolerance
            or y0 < -tolerance
            or x1 > page_width + tolerance
            or y1 > page_height + tolerance
        ):
            block_out_of_bounds += 1
            report.failure(
                "coordinate_out_of_bounds",
                f"Block {block.get('block_id')!r} bbox exceeds the page bounds",
            )

    region_out_of_bounds = 0
    region_invalid = 0
    unverified = 0
    verified = 0
    for region in regions:
        alignment = region.get("alignment_status")
        if alignment == "unverified":
            unverified += 1
        else:
            verified += 1
        for code, message in _validate_region_box(
            region,
            page_width=page_width,
            page_height=page_height,
            render_dpi=render_dpi,
        ):
            if code == "coordinate_out_of_bounds":
                region_out_of_bounds += 1
            else:
                region_invalid += 1
            report.failure(code, f"Region {region.get('region_id')!r}: {message}")
        provider_problems = _validate_provider_bbox(
            region.get("provider_bbox"),
            page_width=page_width,
            page_height=page_height,
        )
        if provider_problems and alignment != "unverified":
            region_out_of_bounds += 1
            report.failure(
                "coordinate_out_of_bounds",
                f"Region {region.get('region_id')!r}: " + "; ".join(provider_problems),
            )
        if alignment == "unverified":
            report.warning(
                "region_coordinate_unverified",
                f"Region {region.get('region_id')!r} has unverified coordinates",
            )

    if block_missing:
        report.warning(
            "block_bbox_missing",
            f"{block_missing} block(s) have no bbox",
        )
    report.engineering_indicators = {
        "block_count": len(blocks),
        "block_missing_bbox_count": block_missing,
        "block_out_of_bounds_count": block_out_of_bounds,
        "block_invalid_box_count": block_invalid,
        "block_non_finite_count": block_non_finite,
        "region_count": len(regions),
        "verified_region_count": verified,
        "unverified_region_count": unverified,
        "region_out_of_bounds_count": region_out_of_bounds,
        "region_invalid_box_count": region_invalid,
    }
    return report
