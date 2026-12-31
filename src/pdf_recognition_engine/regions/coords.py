"""Coordinate systems, frames, and deterministic conversions (V1.1 P1.2).

Every bbox carries its own coordinate system and frame.  Conversions are only
performed by the explicit functions in this module; unsupported or ambiguous
conversions raise ``CoordinateError`` instead of guessing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .models import (
    COORDINATE_FRAMES,
    COORDINATE_SYSTEMS,
    PageContext,
)

GEOMETRY_RELATIVE_TOLERANCE = 0.02
VALID_ROTATIONS = (0, 90, 180, 270)

PIXEL_SYSTEM = "pixel_top_left"
NORMALIZED_0_1 = "normalized_0_1"
NORMALIZED_0_1000 = "normalized_0_1000"
PDF_POINT = "pdf_point"
FRAME_SOURCE_PAGE = "source_page"
FRAME_OCR_INPUT = "ocr_input_image"


class CoordinateError(ValueError):
    """Raised when a bbox cannot be converted without guessing."""


def _number(value: Any, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CoordinateError(f"{label} is not a number")
    result = float(value)
    if not math.isfinite(result):
        raise CoordinateError(f"{label} is not finite")
    return result


def parse_xyxy(raw: Any) -> list[float] | None:
    """Return a validated ``[x0, y0, x1, y1]`` box or ``None``."""

    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        values = [_number(value, label="bbox") for value in raw]
    except CoordinateError:
        return None
    if values[2] <= values[0] or values[3] <= values[1]:
        return None
    return values


def parse_polygon(raw: Any) -> list[list[float]] | None:
    """Return a validated polygon (list of ``[x, y]``) or ``None``."""

    if not isinstance(raw, (list, tuple)):
        return None
    points: list[list[float]] = []
    try:
        if raw and all(isinstance(point, (list, tuple)) and len(point) >= 2 for point in raw):
            points = [
                [_number(point[0], label="polygon"), _number(point[1], label="polygon")]
                for point in raw
            ]
        elif len(raw) >= 6 and len(raw) % 2 == 0 and all(
            isinstance(value, (int, float)) and not isinstance(value, bool) for value in raw
        ):
            values = [_number(value, label="polygon") for value in raw]
            points = [[values[index], values[index + 1]] for index in range(0, len(values), 2)]
    except CoordinateError:
        return None
    if len(points) < 3:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    if max(xs) <= min(xs) or max(ys) <= min(ys):
        return None
    return points


def box_within_bounds(box: list[float], width: float, height: float) -> bool:
    """Return True when every coordinate lies inside the declared image size."""

    if width <= 0 or height <= 0:
        return False
    return (
        0.0 <= box[0] <= width
        and 0.0 <= box[1] <= height
        and 0.0 <= box[2] <= width
        and 0.0 <= box[3] <= height
    )


def polygon_within_bounds(points: list[list[float]], width: float, height: float) -> bool:
    """Return True when every polygon vertex lies inside the declared image size."""

    if width <= 0 or height <= 0 or not points:
        return False
    return all(
        0.0 <= point[0] <= width and 0.0 <= point[1] <= height for point in points
    )


def parse_xyxy_within(raw: Any, width: float, height: float) -> list[float] | None:
    """Return a structurally valid box that also lies inside the image bounds."""

    box = parse_xyxy(raw)
    if box is None or not box_within_bounds(box, width, height):
        return None
    return box


def parse_polygon_within(raw: Any, width: float, height: float) -> list[list[float]] | None:
    """Return a structurally valid polygon that also lies inside the image bounds."""

    points = parse_polygon(raw)
    if points is None or not polygon_within_bounds(points, width, height):
        return None
    return points


def polygon_to_xyxy(points: list[list[float]]) -> list[float]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def xyxy_to_polygon(box: list[float]) -> list[list[float]]:
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def bbox_coordinates(fmt: str, coordinates: Any) -> list[float] | None:
    """Validate coordinates for the declared format and return an xyxy box."""

    if fmt == "polygon":
        points = parse_polygon(coordinates)
        return polygon_to_xyxy(points) if points else None
    if fmt == "xyxy":
        return parse_xyxy(coordinates)
    return None


def normalized_to_pixels(
    box: list[float], width: float, height: float, *, scale: float
) -> list[float]:
    if scale <= 0:
        raise CoordinateError("normalization scale must be positive")
    if width <= 0 or height <= 0:
        raise CoordinateError("target pixel size must be positive")
    return [
        box[0] / scale * width,
        box[1] / scale * height,
        box[2] / scale * width,
        box[3] / scale * height,
    ]


def normalized_to_points(
    box: list[float], width: float, height: float, *, scale: float
) -> list[float]:
    if scale <= 0:
        raise CoordinateError("normalization scale must be positive")
    if width <= 0 or height <= 0:
        raise CoordinateError("target size must be positive")
    return [
        box[0] / scale * width,
        box[1] / scale * height,
        box[2] / scale * width,
        box[3] / scale * height,
    ]


def pixels_to_points(
    box: list[float],
    *,
    pixel_width: float,
    pixel_height: float,
    target_width: float,
    target_height: float,
) -> list[float]:
    if pixel_width <= 0 or pixel_height <= 0 or target_width <= 0 or target_height <= 0:
        raise CoordinateError("pixel and target geometry must be positive")
    sx = target_width / pixel_width
    sy = target_height / pixel_height
    return [box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy]


def points_to_pixels(
    box: list[float],
    *,
    point_width: float,
    point_height: float,
    pixel_width: float,
    pixel_height: float,
) -> list[float]:
    return pixels_to_points(
        box,
        pixel_width=point_width,
        pixel_height=point_height,
        target_width=pixel_width,
        target_height=pixel_height,
    )


def _inverse_rotate_point(
    x: float, y: float, width: float, height: float, rotation: int
) -> tuple[float, float]:
    if rotation == 90:
        return y, height - x
    if rotation == 180:
        return width - x, height - y
    if rotation == 270:
        return width - y, x
    return x, y


def _visible_points_size(
    page_width: float, page_height: float, rotation: int
) -> tuple[float, float]:
    if rotation in {90, 270}:
        return page_height, page_width
    return page_width, page_height


def pixel_box_to_page_points(
    box: list[float],
    *,
    pixel_width: float,
    pixel_height: float,
    page_width: float,
    page_height: float,
    rotation: int = 0,
    clamp: bool = False,
) -> list[float] | None:
    """Convert a pixel xyxy box into source-page PDF points (unrotated CropBox).

    The pixel box must lie inside the declared pixel canvas, and the mapped
    box must lie inside the unrotated page.  Illegal boxes are refused instead
    of being clipped: clipping would manufacture a verified coordinate that
    the provider never produced.  ``clamp`` is accepted for API compatibility
    only and never clips.
    """

    del clamp
    if rotation not in VALID_ROTATIONS:
        return None
    if pixel_width <= 0 or pixel_height <= 0 or page_width <= 0 or page_height <= 0:
        return None
    if len(box) != 4:
        return None
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    if not box_within_bounds(box, pixel_width, pixel_height):
        return None
    visible_width, visible_height = _visible_points_size(
        page_width, page_height, rotation
    )
    sx = visible_width / pixel_width
    sy = visible_height / pixel_height
    visible_points = [
        (box[0] * sx, box[1] * sy),
        (box[2] * sx, box[1] * sy),
        (box[2] * sx, box[3] * sy),
        (box[0] * sx, box[3] * sy),
    ]
    original_points = [
        _inverse_rotate_point(x, y, page_width, page_height, rotation)
        for x, y in visible_points
    ]
    eps = 1e-6
    if any(
        x < -eps or x > page_width + eps or y < -eps or y > page_height + eps
        for x, y in original_points
    ):
        return None
    mapped = [
        min(point[0] for point in original_points),
        min(point[1] for point in original_points),
        max(point[0] for point in original_points),
        max(point[1] for point in original_points),
    ]
    if mapped[2] <= mapped[0] or mapped[3] <= mapped[1]:
        return None
    return mapped


def pixel_points_to_page_points(
    points: list[list[float]],
    *,
    pixel_width: float,
    pixel_height: float,
    page_width: float,
    page_height: float,
    rotation: int = 0,
    clamp: bool = False,
) -> list[list[float]] | None:
    """Convert polygon pixel points into source-page PDF points (rotation aware).

    Out-of-bounds polygons are refused, never clipped.
    """

    del clamp
    if rotation not in VALID_ROTATIONS:
        return None
    if not points or pixel_width <= 0 or pixel_height <= 0:
        return None
    if page_width <= 0 or page_height <= 0:
        return None
    if not polygon_within_bounds(points, pixel_width, pixel_height):
        return None
    visible_width, visible_height = _visible_points_size(
        page_width, page_height, rotation
    )
    sx = visible_width / pixel_width
    sy = visible_height / pixel_height
    visible = [(point[0] * sx, point[1] * sy) for point in points]
    original = [
        _inverse_rotate_point(x, y, page_width, page_height, rotation)
        for x, y in visible
    ]
    eps = 1e-6
    if any(
        x < -eps or x > page_width + eps or y < -eps or y > page_height + eps
        for x, y in original
    ):
        return None
    xs = [point[0] for point in original]
    ys = [point[1] for point in original]
    if max(xs) <= min(xs) or max(ys) <= min(ys):
        return None
    return [[point[0], point[1]] for point in original]


def ensure_same_frame(first: dict[str, Any], second: dict[str, Any]) -> None:
    """Refuse to merge bboxes declared in different coordinate frames."""

    left_frame = first.get("coordinate_frame")
    right_frame = second.get("coordinate_frame")
    left_system = first.get("coordinate_system")
    right_system = second.get("coordinate_system")
    if left_frame != right_frame or left_system != right_system:
        raise CoordinateError(
            "Cannot merge bboxes across coordinate frames or systems: "
            f"{left_system}/{left_frame} vs {right_system}/{right_frame}"
        )


def validate_bbox_dict(bbox: Any) -> list[str]:
    """Return schema-level problems for a serialized bbox dictionary."""

    if not isinstance(bbox, dict):
        return ["bbox is not an object"]
    problems: list[str] = []
    fmt = bbox.get("format")
    if fmt not in {"polygon", "xyxy"}:
        problems.append("bbox format must be polygon or xyxy")
    elif bbox_coordinates(str(fmt), bbox.get("coordinates")) is None:
        problems.append("bbox coordinates are invalid, non-finite, or degenerate")
    if bbox.get("coordinate_system") not in COORDINATE_SYSTEMS:
        problems.append("bbox coordinate_system is not a known system")
    if bbox.get("coordinate_frame") not in COORDINATE_FRAMES:
        problems.append("bbox coordinate_frame is not a known frame")
    return problems


def expected_render_pixels(context: PageContext) -> tuple[float, float] | None:
    """Return the render pixel size implied by the page geometry and DPI.

    A 90 or 270 degree page rotation swaps the rendered width and height.
    """

    dpi = context.render_dpi or context.effective_dpi
    if not dpi or dpi <= 0:
        return None
    if context.page_width_pt <= 0 or context.page_height_pt <= 0:
        return None
    if context.rotation in {90, 270}:
        return (
            context.page_height_pt * dpi / 72.0,
            context.page_width_pt * dpi / 72.0,
        )
    return (
        context.page_width_pt * dpi / 72.0,
        context.page_height_pt * dpi / 72.0,
    )


@dataclass(frozen=True)
class PageGeometryAssessment:
    """Result of cross-checking declared page, render and OCR input geometry."""

    trusted: bool
    warnings: tuple[str, ...]
    problems: tuple[str, ...]
    rotation: int
    source_page_pt: tuple[float, float]
    visible_page_pt: tuple[float, float]
    expected_render_px: tuple[float, float] | None
    render_px: tuple[int, int]
    ocr_input_px: tuple[int, int] | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "trusted": self.trusted,
            "warnings": list(self.warnings),
            "problems": list(self.problems),
            "rotation": self.rotation,
            "source_page_pt": list(self.source_page_pt),
            "visible_page_pt": list(self.visible_page_pt),
            "expected_render_px": list(self.expected_render_px)
            if self.expected_render_px is not None
            else None,
            "render_px": list(self.render_px),
            "ocr_input_px": list(self.ocr_input_px)
            if self.ocr_input_px is not None
            else None,
        }


def assess_page_geometry(context: PageContext) -> PageGeometryAssessment:
    """Cross-check source page, rendered page and OCR input geometry.

    The relative error compares the actual rendered pixel size with the
    expected pixel size derived from page points and DPI:

        abs(pixel - expected) / expected

    A box is only coordinate-verified when ``trusted`` is True.  Missing page
    geometry is never silently considered trusted.
    """

    warnings: list[str] = []
    problems: list[str] = []
    rotation = int(context.rotation)
    if rotation not in VALID_ROTATIONS:
        message = f"Page rotation {rotation} is not one of 0/90/180/270 degrees"
        warnings.append(message)
        problems.append(message)
    source_ok = context.page_width_pt > 0 and context.page_height_pt > 0
    if not source_ok:
        message = "Page geometry is missing a positive pdf point size"
        warnings.append(message)
        problems.append(message)
    render_ok = context.pixel_width > 0 and context.pixel_height > 0
    if not render_ok:
        message = "Page geometry has no positive render pixel size"
        warnings.append(message)
        problems.append(message)

    visible_width = context.page_height_pt if rotation in {90, 270} else context.page_width_pt
    visible_height = context.page_width_pt if rotation in {90, 270} else context.page_height_pt
    if not source_ok or rotation not in VALID_ROTATIONS:
        visible_width, visible_height = 0.0, 0.0

    expected = expected_render_pixels(context)
    if expected is None:
        if source_ok and render_ok:
            message = "Render DPI is missing; rendered pixel size cannot be cross-checked"
            warnings.append(message)
            problems.append(message)
    elif render_ok and source_ok:
        expected_width, expected_height = expected
        relative_error_x = abs(context.pixel_width - expected_width) / expected_width
        relative_error_y = abs(context.pixel_height - expected_height) / expected_height
        if relative_error_x > GEOMETRY_RELATIVE_TOLERANCE:
            message = (
                "Render pixel width does not match page size at the configured render DPI "
                f"(relative error {relative_error_x:.4f})"
            )
            warnings.append(message)
            problems.append(message)
        if relative_error_y > GEOMETRY_RELATIVE_TOLERANCE:
            message = (
                "Render pixel height does not match page size at the configured render DPI "
                f"(relative error {relative_error_y:.4f})"
            )
            warnings.append(message)
            problems.append(message)

    ocr_input_px: tuple[int, int] | None = None
    if context.ocr_input_width or context.ocr_input_height:
        if (
            not context.ocr_input_width
            or not context.ocr_input_height
            or context.ocr_input_width <= 0
            or context.ocr_input_height <= 0
        ):
            message = "Provider OCR input image size is incomplete or non-positive"
            warnings.append(message)
            problems.append(message)
        else:
            ocr_input_px = (int(context.ocr_input_width), int(context.ocr_input_height))
            if ocr_input_px != (context.pixel_width, context.pixel_height):
                warnings.append(
                    "Provider OCR input image size differs from the rendered source page; "
                    "coordinates stay in the ocr_input_image frame and use the recorded "
                    "known-scale transform"
                )

    return PageGeometryAssessment(
        trusted=not problems,
        warnings=tuple(warnings),
        problems=tuple(problems),
        rotation=rotation,
        source_page_pt=(float(context.page_width_pt), float(context.page_height_pt)),
        visible_page_pt=(float(visible_width), float(visible_height)),
        expected_render_px=expected,
        render_px=(int(context.pixel_width), int(context.pixel_height)),
        ocr_input_px=ocr_input_px,
    )


def verify_page_geometry(context: PageContext) -> list[str]:
    """Cross-check declared page geometry and report inconsistencies."""

    return list(assess_page_geometry(context).warnings)
