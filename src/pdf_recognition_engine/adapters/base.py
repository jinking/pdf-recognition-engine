"""Shared helpers for provider adapters (V1.1 P1.2/P1.3/P1.4)."""

from __future__ import annotations

from typing import Any

from ..providers.base import PageInput
from ..regions.models import PageContext
from ..utils import stable_hash


def page_context_from_input(
    page: PageInput,
    *,
    payload_asset_id: str | None = None,
    asset_path_map: dict[str, str] | None = None,
) -> PageContext:
    """Build a PageContext from the V1.0 PageInput passed to providers."""

    return PageContext(
        page_number=page.page_number,
        page_width_pt=page.page_width,
        page_height_pt=page.page_height,
        pixel_width=page.pixel_width,
        pixel_height=page.pixel_height,
        render_dpi=page.render_dpi,
        rotation=page.rotation,
        source_type=page.source_type,
        source_page_asset_id=page.source_page_asset_id,
        ocr_input_asset_id=page.ocr_input_asset_id,
        provider_payload_asset_id=payload_asset_id,
        asset_path_map=dict(asset_path_map or {}),
    )


def deduplicate_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove duplicate block views while preserving repeated placements."""

    seen: set[tuple[str, str, str]] = set()
    output: list[dict[str, Any]] = []
    for block in blocks:
        block_type = str(block.get("type", ""))
        normalized_text = " ".join(str(block.get("text") or "").split())
        if block_type == "table":
            location = (
                stable_hash({"table": block.get("table", {}), "bbox": block.get("bbox")})
                if block.get("bbox")
                else f"reading-order:{block.get('reading_order', len(output) + 1)}"
            )
        elif block_type == "figure":
            if block.get("asset_id"):
                location = f"{block['asset_id']}:{block.get('reading_order', len(output) + 1)}"
            elif block.get("bbox"):
                location = stable_hash(block["bbox"])
            else:
                location = f"reading-order:{block.get('reading_order', len(output) + 1)}"
        elif block.get("bbox"):
            location = stable_hash(block["bbox"])
        else:
            location = f"reading-order:{block.get('reading_order', len(output) + 1)}"
        signature = (block_type, normalized_text, location)
        if signature in seen:
            continue
        seen.add(signature)
        output.append(block)
    return output
