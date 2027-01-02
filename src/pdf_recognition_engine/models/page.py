"""V1.2 page relation normalization and validation."""

from __future__ import annotations

from typing import Any, Mapping

from .block import normalize_block_relations, validate_block
from .region import normalize_region, validate_region


def normalize_page_relations(page: dict[str, Any]) -> None:
    """Convert legacy embedded regions into Page.regions + Block.region_ids."""

    page_number = page.get("page_number")
    regions = page.get("regions")
    if not isinstance(regions, list):
        regions = []
    region_by_id: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for region in regions:
        if not isinstance(region, dict):
            ordered.append(region)
            continue
        region_id = region.get("region_id")
        if isinstance(region_id, str) and region_id:
            if region_id in region_by_id:
                raise ValueError(f"Page {page_number} has duplicate region_id {region_id!r}")
            region_by_id[region_id] = region
        normalize_region(region, page_number=page_number if isinstance(page_number, int) else None)
        ordered.append(region)

    blocks = page.get("blocks")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            embedded = normalize_block_relations(block)
            if embedded is None:
                continue
            embedded_id = embedded.get("region_id")
            normalize_region(
                embedded, page_number=page_number if isinstance(page_number, int) else None
            )
            if isinstance(embedded_id, str) and embedded_id:
                existing = region_by_id.get(embedded_id)
                if existing is None:
                    region_by_id[embedded_id] = embedded
                    ordered.append(embedded)
                elif existing is not embedded and dict(existing) != dict(embedded):
                    raise ValueError(
                        f"Page {page_number} block {block.get('block_id')!r} embeds region "
                        f"{embedded_id!r} that conflicts with Page.regions"
                    )
    page["regions"] = ordered


def validate_page(
    page: Any,
    *,
    index: int,
    assets: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    problems: list[str] = []
    path = f"pages[{index}]"
    if not isinstance(page, Mapping):
        return [f"{path}: page must be an object"]
    page_number = page.get("page_number")
    if not isinstance(page_number, int) or isinstance(page_number, bool) or page_number < 1:
        return [f"{path}: page_number must be a positive integer"]
    path = f"pages[{index}](page {page_number})"

    coordinate_system = page.get("coordinate_system")
    if not isinstance(coordinate_system, str) or not coordinate_system:
        problems.append(f"{path}: page coordinate_system must be explicit")

    regions = page.get("regions")
    if not isinstance(regions, list):
        problems.append(f"{path}: regions must be an array")
        regions = []
    region_map: dict[str, Mapping[str, Any]] = {}
    for region_index, region in enumerate(regions):
        problems.extend(
            validate_region(
                region,
                index=region_index,
                page_number=page_number,
                assets=assets,
            )
        )
        if isinstance(region, Mapping):
            region_id = region.get("region_id")
            if isinstance(region_id, str) and region_id:
                if region_id in region_map:
                    problems.append(f"{path}: duplicate region_id {region_id!r} within page")
                else:
                    region_map[region_id] = region

    blocks = page.get("blocks")
    if not isinstance(blocks, list):
        problems.append(f"{path}: blocks must be an array")
        blocks = []
    block_ids: set[str] = set()
    for block_index, block in enumerate(blocks):
        problems.extend(
            validate_block(
                block,
                index=block_index,
                page_number=page_number,
                regions=region_map,
            )
        )
        if isinstance(block, Mapping):
            block_id = block.get("block_id")
            if isinstance(block_id, str) and block_id:
                if block_id in block_ids:
                    problems.append(f"{path}: duplicate block_id {block_id!r} within page")
                block_ids.add(block_id)
    return problems
