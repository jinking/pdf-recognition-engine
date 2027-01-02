"""V1.2 region normalization and integrity rules."""

from __future__ import annotations

import math
from typing import Any, Mapping

COORDINATE_SYSTEMS = (
    "pixel_top_left",
    "normalized_0_1",
    "normalized_0_1000",
    "pdf_point",
    "unknown",
)
ALIGNMENT_STATUSES = ("verified", "unverified", "not_applicable")
NATIVE_PROVIDERS = ("pymupdf", "pdfplumber")
RAW_PROVIDER_ASSET_TYPES = ("provider_raw_json", "provider_raw_zip")


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _coordinates_finite(value: Any) -> bool:
    if _finite_number(value):
        return True
    if isinstance(value, (list, tuple)):
        return all(_coordinates_finite(item) for item in value)
    return False


def _bbox_coordinate_system(value: Any) -> str | None:
    if isinstance(value, Mapping):
        system = value.get("coordinate_system")
        if isinstance(system, str) and system:
            return system
    return None


def normalize_region(region: dict[str, Any], *, page_number: int | None = None) -> None:
    """Fill only derivable V1.2 fields; never invent a source or a coordinate.

    The only fields added are:
    * ``alignment_status`` defaulting to ``not_applicable``;
    * ``coordinate_system`` copied from the region bbox/provider_bbox when the
      region itself did not carry a top-level value;
    * for text-only regions with no geometry at all (for example PaddleOCR
      markdown image references), ``coordinate_system`` is recorded explicitly
      as ``unknown`` and an unverified alignment becomes ``not_applicable`` so
      the missing geometry is stated rather than silently left blank.
    """

    region.setdefault("alignment_status", "not_applicable")
    if not region.get("coordinate_system"):
        system = _bbox_coordinate_system(region.get("bbox")) or _bbox_coordinate_system(
            region.get("provider_bbox")
        )
        if system:
            region["coordinate_system"] = system
    geometry_missing = region.get("bbox") is None and region.get("provider_bbox") is None
    if geometry_missing:
        if not region.get("coordinate_system"):
            region["coordinate_system"] = "unknown"
        if region.get("alignment_status") == "unverified":
            region["alignment_status"] = "not_applicable"
    if page_number is not None:
        region.setdefault("page_number", page_number)


def validate_region(
    region: Any,
    *,
    index: int,
    page_number: int,
    assets: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    problems: list[str] = []
    path = f"pages[{page_number - 1}].regions[{index}]"
    if not isinstance(region, Mapping):
        return [f"{path}: region must be an object"]

    region_id = region.get("region_id")
    if not isinstance(region_id, str) or not region_id:
        problems.append(f"{path}: region_id must be a non-empty string")
        region_id = f"#{index}"
    else:
        path = f"{path}({region_id})"

    if region.get("page_number") != page_number:
        problems.append(
            f"{path}: page_number {region.get('page_number')!r} does not match owning page {page_number}"
        )

    provider = region.get("provider")
    if not isinstance(provider, str) or not provider:
        problems.append(f"{path}: source-less region has no provider")

    source_asset_id = region.get("source_asset_id")
    if not isinstance(source_asset_id, str) or not source_asset_id:
        problems.append(f"{path}: region has no source_asset_id")
    elif source_asset_id not in assets:
        problems.append(
            f"{path}: source_asset_id {source_asset_id!r} does not reference a document asset"
        )

    payload_id = region.get("provider_payload_asset_id")
    if payload_id is not None:
        if not isinstance(payload_id, str) or payload_id not in assets:
            problems.append(
                f"{path}: provider_payload_asset_id {payload_id!r} does not reference a document asset"
            )
        elif assets[payload_id].get("type") not in RAW_PROVIDER_ASSET_TYPES:
            problems.append(
                f"{path}: provider_payload_asset_id {payload_id!r} is not a raw provider asset"
            )
    elif isinstance(provider, str) and provider not in NATIVE_PROVIDERS:
        problems.append(
            f"{path}: provider {provider!r} region has no provider_payload_asset_id"
        )

    crop_asset_id = region.get("crop_asset_id")
    if crop_asset_id is not None and (
        not isinstance(crop_asset_id, str) or crop_asset_id not in assets
    ):
        problems.append(f"{path}: crop_asset_id {crop_asset_id!r} does not reference a document asset")

    bbox = region.get("bbox")
    if bbox is not None:
        if not isinstance(bbox, Mapping):
            problems.append(f"{path}: bbox must be an object or null")
        else:
            system = bbox.get("coordinate_system")
            if system not in COORDINATE_SYSTEMS or system == "unknown":
                problems.append(f"{path}: bbox coordinate_system is missing or unknown")
            if "coordinates" not in bbox:
                problems.append(f"{path}: bbox has no coordinates field")
            elif not _coordinates_finite(bbox.get("coordinates")):
                problems.append(f"{path}: bbox coordinates contain a non-finite or non-numeric value")

    provider_bbox = region.get("provider_bbox")
    if provider_bbox is not None:
        if not isinstance(provider_bbox, Mapping):
            problems.append(f"{path}: provider_bbox must be an object or null")
        else:
            system = provider_bbox.get("coordinate_system")
            if system not in COORDINATE_SYSTEMS or system == "unknown":
                problems.append(f"{path}: provider_bbox coordinate_system is missing or unknown")
            if "coordinates" not in provider_bbox:
                problems.append(f"{path}: provider_bbox has no coordinates field")
            elif not _coordinates_finite(provider_bbox.get("coordinates")):
                problems.append(
                    f"{path}: provider_bbox coordinates contain a non-finite or non-numeric value"
                )

    top_level_system = region.get("coordinate_system")
    if top_level_system is not None and top_level_system not in COORDINATE_SYSTEMS:
        problems.append(f"{path}: unsupported coordinate_system {top_level_system!r}")
    if bbox is None and provider_bbox is None and not top_level_system:
        problems.append(f"{path}: region has no explicit coordinate system or raw provider bbox")

    alignment = region.get("alignment_status")
    if alignment is not None and alignment not in ALIGNMENT_STATUSES:
        problems.append(f"{path}: unsupported alignment_status {alignment!r}")

    return problems
