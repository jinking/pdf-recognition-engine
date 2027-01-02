"""Unified OCR region and adapter result models (V1.1 P1.2)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

PROVIDER_STAGES = ("raw_ocr", "postprocessed_parser_output", "native_extraction", "unknown")
GRANULARITIES = ("character", "line", "block", "cell", "table", "page")
COORDINATE_SYSTEMS = (
    "pixel_top_left",
    "normalized_0_1",
    "normalized_0_1000",
    "pdf_point",
    "unknown",
)
COORDINATE_FRAMES = (
    "source_page",
    "ocr_input_image",
    "rectified_page",
    "provider_rendered_page",
    "unknown",
)
SCORE_STATUSES = ("available", "partially_available", "not_provided", "not_applicable")
ALIGNMENT_STATUSES = ("verified", "unverified", "not_applicable")
PAGE_NUMBER_SOURCES = ("caller_assigned", "provider_page_idx", "page_array_index")


@dataclass(frozen=True)
class PageContext:
    """Geometry and provenance of the source page handed to an adapter."""

    page_number: int
    page_width_pt: float
    page_height_pt: float
    pixel_width: int
    pixel_height: int
    render_dpi: float | None = None
    rotation: int = 0
    source_type: str = "scanned_pdf"
    source_page_asset_id: str | None = None
    ocr_input_asset_id: str | None = None
    ocr_input_width: int | None = None
    ocr_input_height: int | None = None
    provider_payload_asset_id: str | None = None
    asset_path_map: Mapping[str, str] = field(default_factory=dict)

    @property
    def recorded_dpi(self) -> float | None:
        """Return the explicitly recorded render DPI, or ``None`` if invalid.

        A missing, non-finite or non-positive ``render_dpi`` is not replaced by
        an estimate: geometry verification must never derive its own expected
        value from the pixel size it is supposed to cross-check.
        """

        if self.render_dpi is None or isinstance(self.render_dpi, bool):
            return None
        try:
            value = float(self.render_dpi)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        return value

    @property
    def derived_dpi(self) -> float | None:
        """DPI inferred from page and pixel sizes (informational only).

        This is a derived diagnostic value.  It is never used to decide whether
        geometry is trusted, because it is computed from the pixel dimensions
        that a real DPI cross-check is meant to validate.
        """

        values = (
            self.page_width_pt,
            self.page_height_pt,
            self.pixel_width,
            self.pixel_height,
        )
        if any(isinstance(value, bool) for value in values):
            return None
        try:
            numbers = [float(value) for value in values]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(value) and value > 0 for value in numbers):
            return None
        width_pt, height_pt, pixel_width, _pixel_height = numbers
        visible_width = height_pt if self.rotation in {90, 270} else width_pt
        if visible_width <= 0:
            return None
        dpi = pixel_width / visible_width * 72.0
        return dpi if math.isfinite(dpi) else None

    @property
    def ocr_input_matches_render(self) -> bool:
        if not self.ocr_input_width or not self.ocr_input_height:
            return True
        return (self.ocr_input_width, self.ocr_input_height) == (
            self.pixel_width,
            self.pixel_height,
        )

    def with_ocr_input_size(self, width: int | None, height: int | None) -> "PageContext":
        return PageContext(
            page_number=self.page_number,
            page_width_pt=self.page_width_pt,
            page_height_pt=self.page_height_pt,
            pixel_width=self.pixel_width,
            pixel_height=self.pixel_height,
            render_dpi=self.render_dpi,
            rotation=self.rotation,
            source_type=self.source_type,
            source_page_asset_id=self.source_page_asset_id,
            ocr_input_asset_id=self.ocr_input_asset_id,
            ocr_input_width=width,
            ocr_input_height=height,
            provider_payload_asset_id=self.provider_payload_asset_id,
            asset_path_map=self.asset_path_map,
        )

    def with_payload_asset(self, asset_id: str | None) -> "PageContext":
        return PageContext(
            page_number=self.page_number,
            page_width_pt=self.page_width_pt,
            page_height_pt=self.page_height_pt,
            pixel_width=self.pixel_width,
            pixel_height=self.pixel_height,
            render_dpi=self.render_dpi,
            rotation=self.rotation,
            source_type=self.source_type,
            source_page_asset_id=self.source_page_asset_id,
            ocr_input_asset_id=self.ocr_input_asset_id,
            ocr_input_width=self.ocr_input_width,
            ocr_input_height=self.ocr_input_height,
            provider_payload_asset_id=asset_id,
            asset_path_map=self.asset_path_map,
        )


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _contains_non_finite_number(value: Any) -> bool:
    """Return True when ``value`` contains NaN, Infinity or -Infinity."""

    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return not _is_finite_number(value)
    if isinstance(value, (list, tuple)):
        return any(_contains_non_finite_number(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_non_finite_number(item) for item in value.values())
    return False


def provider_bbox_dict(
    *,
    fmt: str,
    coordinates: Any,
    coordinate_system: str,
    coordinate_frame: str,
    source_field: str | None = None,
    page_width_pt: float | None = None,
    page_height_pt: float | None = None,
    image_width: int | None = None,
    image_height: int | None = None,
    source_transform_id: str | None = None,
) -> dict[str, Any]:
    """Build a ``providerBBox`` dictionary for the canonical document.

    Finite raw provider coordinates are retained verbatim.  The canonical
    document must be strict JSON (RFC 8259), so raw coordinates containing
    NaN/Infinity cannot be emitted as numbers.  They are not clipped or
    replaced by zero: the canonical representation keeps the frame metadata
    and marks them explicitly with ``coordinates_status="invalid_non_finite"``
    and an empty ``coordinates`` array, while the untouched raw provider
    response remains in the archived evidence payload.
    """

    coordinates_safe = not _contains_non_finite_number(coordinates)
    payload: dict[str, Any] = {
        "format": fmt,
        "coordinates": coordinates if coordinates_safe else [],
        "coordinate_system": coordinate_system,
        "coordinate_frame": coordinate_frame,
    }
    if not coordinates_safe:
        payload["coordinates_status"] = "invalid_non_finite"
    if source_field:
        payload["source_field"] = source_field
    if page_width_pt is not None and _is_finite_number(page_width_pt):
        payload["page_width_pt"] = page_width_pt
    if page_height_pt is not None and _is_finite_number(page_height_pt):
        payload["page_height_pt"] = page_height_pt
    if image_width is not None and _is_finite_number(image_width):
        payload["image_width"] = image_width
    if image_height is not None and _is_finite_number(image_height):
        payload["image_height"] = image_height
    if source_transform_id:
        payload["source_transform_id"] = source_transform_id
    return payload


def derive_score_status(
    recognition_score: float | None, detection_score: float | None
) -> str:
    """Derive the controlled score_status value from the scores that exist.

    The rule is the same for every provider:

    * both scores present -> "available";
    * exactly one of them present -> "partially_available";
    * no score at all -> "not_provided".

    A missing score is never written as 0 and never invented from a provider
    internal score.  PaddleOCR returns recognition scores but no detection
    scores, so its text lines are "partially_available"; MinerU returns no
    scores at all, so its blocks are "not_provided".
    """

    if recognition_score is not None and detection_score is not None:
        return "available"
    if recognition_score is not None or detection_score is not None:
        return "partially_available"
    return "not_provided"


@dataclass
class TextRegion:
    """Provider-neutral text region with raw and unified coordinates."""

    region_id: str
    page_number: int
    provider: str
    provider_stage: str
    granularity: str
    text: str
    score_status: str
    bbox: dict[str, Any] | None = None
    provider_bbox: dict[str, Any] | None = None
    page_number_source: str = "caller_assigned"
    provider_version: str | None = None
    api_version: str | None = None
    model: str | None = None
    recognition_score: float | None = None
    detection_score: float | None = None
    source_fields: dict[str, str] = field(default_factory=dict)
    provider_internal_scores: Any = None
    source_asset_id: str | None = None
    provider_payload_asset_id: str | None = None
    alignment_status: str = "not_applicable"

    def __post_init__(self) -> None:
        if self.score_status not in SCORE_STATUSES:
            raise ValueError(
                f"unsupported score_status {self.score_status!r}; "
                f"expected one of {', '.join(SCORE_STATUSES)}"
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "region_id": self.region_id,
            "page_number": self.page_number,
            "page_number_source": self.page_number_source,
            "provider": self.provider,
            "provider_stage": self.provider_stage,
            "granularity": self.granularity,
            "text": self.text,
            "bbox": self.bbox,
            "provider_bbox": self.provider_bbox,
            "recognition_score": self.recognition_score,
            "detection_score": self.detection_score,
            "score_status": self.score_status,
            "source_fields": dict(self.source_fields),
            "provider_payload_asset_id": self.provider_payload_asset_id,
            "alignment_status": self.alignment_status,
        }
        for key in (
            "provider_version",
            "api_version",
            "model",
            "provider_internal_scores",
            "source_asset_id",
        ):
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        return payload


@dataclass
class AdapterResult:
    """Structured output of one provider adapter for one page."""

    provider: str
    adapter_name: str
    adapter_version: str
    provider_version: str | None
    api_version: str | None
    model: str | None
    provider_stage: str
    page_number: int
    page_number_source: str
    raw_text: str | None = None
    provider_text: list[str] = field(default_factory=list)
    regions: list[TextRegion] = field(default_factory=list)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    raw_payload_asset_id: str | None = None
    raw_payload_sha256: str | None = None
    raw_payload_bytes: int | None = None
    provider_config: dict[str, Any] = field(default_factory=dict)
    provider_internal_scores: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    status: str = "success"

    def to_metadata(self) -> dict[str, Any]:
        """Adapter provenance that is safe to embed in processing attempts."""

        return {
            "adapter_name": self.adapter_name,
            "adapter_version": self.adapter_version,
            "provider_version": self.provider_version,
            "api_version": self.api_version,
            "model": self.model,
            "provider_stage": self.provider_stage,
            "page_number_source": self.page_number_source,
            "raw_payload_asset_id": self.raw_payload_asset_id,
            "raw_payload_sha256": self.raw_payload_sha256,
            "raw_payload_bytes": self.raw_payload_bytes,
            "raw_text_available": self.raw_text is not None,
            "region_count": len(self.regions),
            "provider_config": self.provider_config,
            "provider_internal_scores": self.provider_internal_scores,
            "adapter_extra": dict(self.extra),
        }


class OcrProviderAdapter(Protocol):
    adapter_name: str
    adapter_version: str

    def parse(self, raw_payload: bytes, context: PageContext) -> AdapterResult: ...
