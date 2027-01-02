"""Asset and provenance quality dimension."""

from __future__ import annotations

from typing import Any

from .models import DimensionReport

NATIVE_PROVIDERS = ("pymupdf", "pdfplumber")
RAW_PROVIDER_ASSET_TYPES = ("provider_raw_json", "provider_raw_zip")


def evaluate_asset(
    page: dict[str, Any],
    assets: list[dict[str, Any]] | None,
) -> DimensionReport:
    report = DimensionReport("asset")
    if page.get("status") == "skipped":
        report.applicable = False
        return report
    asset_map: dict[str, dict[str, Any]] | None = None
    if assets is not None:
        asset_map = {
            str(asset.get("asset_id")): asset
            for asset in assets
            if isinstance(asset, dict) and asset.get("asset_id")
        }
    regions = [region for region in page.get("regions", []) if isinstance(region, dict)]
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    region_ids = {
        region.get("region_id")
        for region in regions
        if isinstance(region.get("region_id"), str)
    }

    missing_source = 0
    missing_payload = 0
    unresolved_references = 0
    for region in regions:
        region_id = region.get("region_id")
        source_asset_id = region.get("source_asset_id")
        provider = region.get("provider")
        provider_payload_id = region.get("provider_payload_asset_id")
        if not isinstance(source_asset_id, str) or not source_asset_id:
            missing_source += 1
            report.failure(
                "asset_reference_missing",
                f"Region {region_id!r} has no source_asset_id",
            )
        elif asset_map is not None and source_asset_id not in asset_map:
            unresolved_references += 1
            report.failure(
                "asset_reference_missing",
                f"Region {region_id!r} source_asset_id {source_asset_id!r} is not registered in document assets",
            )
        if provider not in NATIVE_PROVIDERS:
            if not isinstance(provider_payload_id, str) or not provider_payload_id:
                missing_payload += 1
                report.failure(
                    "asset_reference_missing",
                    f"Region {region_id!r} has no provider_payload_asset_id",
                )
            elif asset_map is not None:
                asset = asset_map.get(provider_payload_id)
                if asset is None:
                    unresolved_references += 1
                    report.failure(
                        "asset_reference_missing",
                        f"Region {region_id!r} provider_payload_asset_id {provider_payload_id!r} is not registered in document assets",
                    )
                elif asset.get("type") not in RAW_PROVIDER_ASSET_TYPES:
                    unresolved_references += 1
                    report.failure(
                        "asset_reference_missing",
                        f"Region {region_id!r} provider_payload_asset_id {provider_payload_id!r} is not a raw provider asset",
                    )
        crop_id = region.get("crop_asset_id")
        if isinstance(crop_id, str) and asset_map is not None and crop_id not in asset_map:
            unresolved_references += 1
            report.failure(
                "asset_reference_missing",
                f"Region {region_id!r} crop_asset_id {crop_id!r} is not registered in document assets",
            )

    provider_blocks = 0
    blocks_with_relation = 0
    unknown_region_refs = 0
    for block in blocks:
        block_region_ids = block.get("region_ids")
        if not isinstance(block_region_ids, list):
            block_region_ids = []
        for region_id in block_region_ids:
            if region_id not in region_ids:
                unknown_region_refs += 1
                report.failure(
                    "block_region_relation_missing",
                    f"Block {block.get('block_id')!r} references unknown region {region_id!r}",
                )
        provider = block.get("provider")
        if provider in NATIVE_PROVIDERS:
            continue
        provider_blocks += 1
        if block_region_ids:
            blocks_with_relation += 1
        else:
            report.failure(
                "block_region_relation_missing",
                f"Block {block.get('block_id')!r} from provider {provider!r} has no source region relation",
            )

    page_asset_id = page.get("source_page_asset_id")
    if isinstance(page_asset_id, str) and asset_map is not None and page_asset_id not in asset_map:
        unresolved_references += 1
        report.failure(
            "asset_reference_missing",
            f"Page source_page_asset_id {page_asset_id!r} is not registered in document assets",
        )

    report.engineering_indicators = {
        "region_count": len(regions),
        "regions_missing_source_asset": missing_source,
        "regions_missing_provider_payload": missing_payload,
        "region_count_in_page": len(region_ids),
        "provider_block_count": provider_blocks,
        "provider_blocks_with_region_relation": blocks_with_relation,
        "unknown_region_references": unknown_region_refs,
        "unresolved_asset_references": unresolved_references,
        "document_assets_available": asset_map is not None,
    }
    return report
