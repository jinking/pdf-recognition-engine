"""V1.2 document model validation and V1.0/V1.1 -> V1.2 migration."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from .page import normalize_page_relations, validate_page

MODEL_VERSION = "1.2.0"


def validate_document_model(document: Any) -> list[str]:
    """Semantic validation for a V1.2 canonical document.

    JSON Schema validates shape; this function validates the data relations
    that JSON Schema cannot express: unique region IDs per page, block region
    references, region page ownership, asset references and explicit
    coordinate systems.
    """

    if not isinstance(document, Mapping):
        return ["document: must be an object"]
    if str(document.get("schema_version")) != MODEL_VERSION:
        return []
    assets = document.get("assets")
    asset_map: dict[str, Mapping[str, Any]] = {}
    problems: list[str] = []
    if not isinstance(assets, list):
        problems.append("assets: must be an array")
        assets = []
    for index, asset in enumerate(assets):
        if not isinstance(asset, Mapping):
            problems.append(f"assets[{index}]: must be an object")
            continue
        asset_id = asset.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id:
            problems.append(f"assets[{index}]: asset_id must be a non-empty string")
            continue
        if asset_id in asset_map:
            problems.append(f"assets[{index}]: duplicate asset_id {asset_id!r}")
            continue
        asset_map[asset_id] = asset
    pages = document.get("pages")
    if not isinstance(pages, list):
        problems.append("pages: must be an array")
        pages = []
    seen_pages: set[int] = set()
    for index, page in enumerate(pages):
        problems.extend(validate_page(page, index=index, assets=asset_map))
        if isinstance(page, Mapping):
            page_number = page.get("page_number")
            if isinstance(page_number, int):
                if page_number in seen_pages:
                    problems.append(f"pages[{index}]: duplicate page_number {page_number}")
                seen_pages.add(page_number)
    return problems


def _upgrade_block_region(
    block: dict[str, Any], page_number: int, fallback_asset_id: str | None
) -> int:
    """Migrate one block in place; return the number of filled compatibility fields."""

    adjustments = 0
    legacy = block.pop("source_region", None)
    region_ids = [item for item in (block.get("region_ids") or []) if isinstance(item, str) and item]
    if isinstance(legacy, dict):
        region = dict(legacy)
        if not region.get("region_id"):
            region["region_id"] = f"p{page_number}_legacy_{block.get('block_id', 'block')}"
            adjustments += 1
        region_id = str(region["region_id"])
        if region_id not in region_ids:
            region_ids.insert(0, region_id)
        if not region.get("alignment_status"):
            region["alignment_status"] = "not_applicable"
            adjustments += 1
        if not region.get("coordinate_system"):
            system = None
            for key in ("bbox", "provider_bbox"):
                box = region.get(key)
                if isinstance(box, dict) and box.get("coordinate_system"):
                    system = box["coordinate_system"]
                    break
            if system:
                region["coordinate_system"] = system
                adjustments += 1
        if not region.get("source_asset_id") and fallback_asset_id:
            region["source_asset_id"] = fallback_asset_id
            adjustments += 1
        block.setdefault("_migrated_regions", []).append(region)
    block["region_ids"] = region_ids
    return adjustments


def migrate_document_to_v12(document: Any) -> dict[str, Any]:
    """Return a V1.2 document derived from a V1.0/V1.1/V1.2 document.

    Existing data is preserved:
    * embedded ``Block.source_region`` objects move into ``Page.regions`` and
      are referenced from ``Block.region_ids``;
    * all other fields are kept unchanged;
    * compatibility defaults are only derived from data already on the page
      (``source_page_asset_id`` / ``ocr_input_asset_id``) and the number of
      derived fields is recorded in ``document.migration``.
    """

    if not isinstance(document, Mapping):
        raise ValueError("document must be a JSON object")
    original_version = str(document.get("schema_version") or "")
    if original_version not in {"1.0.0", "1.1.0", "1.2.0"}:
        raise ValueError(f"Unsupported schema_version for migration: {original_version!r}")
    upgraded = copy.deepcopy(dict(document))
    if original_version == MODEL_VERSION:
        return upgraded

    filled_fields = 0
    for page in upgraded.get("pages", []):
        if not isinstance(page, dict):
            continue
        page_number = page.get("page_number")
        if not isinstance(page_number, int):
            continue
        page.setdefault("regions", [])
        fallback_asset_id = page.get("ocr_input_asset_id") or page.get("source_page_asset_id")
        if not isinstance(fallback_asset_id, str) or not fallback_asset_id:
            fallback_asset_id = None
        regions = page["regions"]
        if not isinstance(regions, list):
            regions = []
            page["regions"] = regions
        region_by_id = {
            region.get("region_id"): region
            for region in regions
            if isinstance(region, dict) and isinstance(region.get("region_id"), str)
        }
        for block in page.get("blocks", []):
            if not isinstance(block, dict):
                continue
            filled_fields += _upgrade_block_region(block, page_number, fallback_asset_id)
            embedded_regions = block.pop("_migrated_regions", [])
            for region in embedded_regions:
                region_id = region["region_id"]
                existing = region_by_id.get(region_id)
                if existing is None:
                    regions.append(region)
                    region_by_id[region_id] = region
                elif dict(existing) != dict(region):
                    raise ValueError(
                        f"Page {page_number} block {block.get('block_id')!r} embeds region "
                        f"{region_id!r} that conflicts with an existing Page.regions entry"
                    )
        normalize_page_relations(page)

    upgraded["schema_version"] = MODEL_VERSION
    upgraded["migration"] = {
        "from_schema_version": original_version,
        "to_schema_version": MODEL_VERSION,
        "derived_compatibility_fields": filled_fields,
        "note": (
            "Legacy embedded Block.source_region values were preserved in Page.regions and "
            "referenced through Block.region_ids; provider raw evidence was not modified."
        ),
    }
    return upgraded
