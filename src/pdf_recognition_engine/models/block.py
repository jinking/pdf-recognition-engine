"""V1.2 block-to-region relation helpers and integrity rules."""

from __future__ import annotations

from typing import Any, Mapping


def normalize_block_relations(block: dict[str, Any]) -> dict[str, Any] | None:
    """Move a legacy embedded ``source_region`` into canonical ``region_ids``.

    Returns the embedded region (if any) so the page normalizer can register it
    in ``Page.regions``.  The legacy embedded field is removed from the block;
    its data is preserved by the page-level region list.
    """

    legacy = block.pop("source_region", None)
    embedded: dict[str, Any] | None = None
    region_ids = [item for item in (block.get("region_ids") or []) if isinstance(item, str) and item]
    if isinstance(legacy, Mapping):
        region_id = legacy.get("region_id")
        if isinstance(region_id, str) and region_id:
            if region_id not in region_ids:
                region_ids.insert(0, region_id)
        embedded = dict(legacy)
    block["region_ids"] = region_ids
    return embedded


def validate_block(
    block: Any,
    *,
    index: int,
    page_number: int,
    regions: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    problems: list[str] = []
    path = f"pages[{page_number - 1}].blocks[{index}]"
    if not isinstance(block, Mapping):
        return [f"{path}: block must be an object"]
    block_id = block.get("block_id")
    if isinstance(block_id, str) and block_id:
        path = f"{path}({block_id})"

    region_ids = block.get("region_ids")
    if not isinstance(region_ids, list):
        return problems + [f"{path}: region_ids must be an array"]
    seen: set[str] = set()
    for region_id in region_ids:
        if not isinstance(region_id, str) or not region_id:
            problems.append(f"{path}: region_ids contains a non-string or empty reference")
            continue
        if region_id in seen:
            problems.append(f"{path}: duplicate region reference {region_id!r}")
            continue
        seen.add(region_id)
        if region_id not in regions:
            problems.append(
                f"{path}: region_ids references unknown region {region_id!r} on page {page_number}"
            )

    legacy = block.get("source_region")
    if legacy is not None:
        if not isinstance(legacy, Mapping):
            problems.append(f"{path}: legacy source_region must be an object or null")
        else:
            legacy_id = legacy.get("region_id")
            if not isinstance(legacy_id, str) or not legacy_id:
                problems.append(f"{path}: legacy source_region has no region_id")
            else:
                if legacy_id not in seen:
                    problems.append(
                        f"{path}: embedded legacy source_region {legacy_id!r} is not listed in region_ids"
                    )
                canonical = regions.get(legacy_id)
                if canonical is not None and dict(canonical) != dict(legacy):
                    problems.append(
                        f"{path}: embedded legacy source_region {legacy_id!r} disagrees with Page.regions"
                    )
    return problems
