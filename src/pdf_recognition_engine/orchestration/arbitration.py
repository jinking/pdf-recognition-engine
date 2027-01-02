"""Conservative arbitration of primary and fallback recognition results."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ..models import normalize_page_relations
from ..quality.models import QualityReport
from ..quality.policy import (
    ESCALATION_FAILURE_CODES,
    ESCALATION_WARNING_CODES,
    FINDING_DIMENSIONS,
    FINDING_REQUIRED_CAPABILITIES,
)


@dataclass(frozen=True)
class ArbitrationOutcome:
    record: dict[str, Any]
    adopted: bool
    reason: str
    resolved_codes: tuple[str, ...] = ()


def _findings(report: QualityReport) -> dict[str, str]:
    return {
        finding.code: name
        for name, dimension in report.dimensions.items()
        for finding in dimension.findings
    }


def _valid_box(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return False
    try:
        x0, y0, x1, y1 = (float(item) for item in value[:4])
    except (TypeError, ValueError):
        return False
    return all(math.isfinite(item) for item in (x0, y0, x1, y1)) and x1 > x0 and y1 > y0


def _iou(left: Any, right: Any) -> float:
    if not (_valid_box(left) and _valid_box(right)):
        return 0.0
    lx0, ly0, lx1, ly1 = (float(item) for item in left[:4])
    rx0, ry0, rx1, ry1 = (float(item) for item in right[:4])
    width = max(0.0, min(lx1, rx1) - max(lx0, rx0))
    height = max(0.0, min(ly1, ry1) - max(ly0, ry0))
    intersection = width * height
    if intersection <= 0:
        return 0.0
    union = (lx1 - lx0) * (ly1 - ly0) + (rx1 - rx0) * (ry1 - ry0) - intersection
    return intersection / union if union > 0 else 0.0


def _text(block: dict[str, Any]) -> str:
    value = block.get("final_text") or block.get("text") or ""
    return " ".join(str(value).casefold().split())


def _same_block(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left.get("type") != right.get("type"):
        return False
    left_text, right_text = _text(left), _text(right)
    if left_text and right_text and left_text == right_text:
        if _valid_box(left.get("bbox")) and _valid_box(right.get("bbox")):
            return _iou(left.get("bbox"), right.get("bbox")) >= 0.1
        return True
    return _iou(left.get("bbox"), right.get("bbox")) >= 0.5


def _valid_table(block: dict[str, Any]) -> bool:
    table = block.get("table")
    return bool(
        isinstance(table, dict)
        and isinstance(table.get("row_count"), int)
        and not isinstance(table.get("row_count"), bool)
        and table["row_count"] > 0
        and isinstance(table.get("column_count"), int)
        and not isinstance(table.get("column_count"), bool)
        and table["column_count"] > 0
        and isinstance(table.get("cells"), list)
        and table["cells"]
    )


def _valid_formula(block: dict[str, Any]) -> bool:
    formula = block.get("formula")
    if isinstance(formula, dict) and any(
        isinstance(formula.get(key), str) and formula[key].strip()
        for key in ("latex", "raw_text")
    ):
        return True
    return isinstance(block.get("text"), str) and bool(block["text"].strip())


def _is_text_block(block: dict[str, Any]) -> bool:
    return block.get("type") in {
        "heading", "paragraph", "list", "caption", "header", "footer",
        "footnote", "stamp", "handwriting", "unknown",
    } and bool(_text(block))


def _target_codes(report: QualityReport) -> tuple[str, ...]:
    allowed = ESCALATION_FAILURE_CODES | ESCALATION_WARNING_CODES
    return tuple(sorted(code for code in _findings(report) if code in allowed))


def _candidate_resolves(
    target_codes: tuple[str, ...], candidate_report: QualityReport
) -> tuple[bool, tuple[str, ...]]:
    candidate_findings = _findings(candidate_report)
    unresolved: set[str] = set()
    for code in target_codes:
        if code in candidate_findings:
            unresolved.add(code)
        dimension_name = FINDING_DIMENSIONS.get(code)
        if dimension_name:
            dimension = candidate_report.dimensions.get(dimension_name)
            if dimension is None or dimension.status == "fail":
                unresolved.add(code)
    return not unresolved, tuple(sorted(unresolved))


def _prepare_added_blocks(
    merged: dict[str, Any],
    candidate_record: dict[str, Any],
    blocks: list[dict[str, Any]],
    *,
    extra_region_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    existing_block_ids = {
        block.get("block_id")
        for block in merged.get("blocks", [])
        if isinstance(block, dict) and isinstance(block.get("block_id"), str)
    }
    existing_region_ids = {
        region.get("region_id")
        for region in merged.get("regions", [])
        if isinstance(region, dict) and isinstance(region.get("region_id"), str)
    }
    candidate_regions = {
        region.get("region_id"): region
        for region in candidate_record.get("regions", [])
        if isinstance(region, dict) and isinstance(region.get("region_id"), str)
    }
    needed_region_ids = {
        region_id
        for block in blocks
        for region_id in (block.get("region_ids") or [])
        if isinstance(region_id, str)
    }
    needed_region_ids.update(extra_region_ids or set())
    region_map: dict[str, str] = {}
    new_regions: list[dict[str, Any]] = []
    provider_suffix = str(
        next(
            (
                attempt.get("provider")
                for attempt in reversed(candidate_record.get("processing_attempts", []))
                if isinstance(attempt, dict) and attempt.get("provider")
            ),
            "fallback",
        )
    ).replace(" ", "_")
    for index, old_id in enumerate(sorted(needed_region_ids)):
        source_region = candidate_regions.get(old_id)
        if source_region is None:
            continue
        new_id = old_id
        if new_id in existing_region_ids:
            new_id = f"{old_id}_{provider_suffix}_{index + 1}"
        while new_id in existing_region_ids:
            new_id = f"{new_id}_x"
        region_map[old_id] = new_id
        existing_region_ids.add(new_id)
        cloned_region = deepcopy(source_region)
        cloned_region["region_id"] = new_id
        new_regions.append(cloned_region)

    if new_regions:
        merged.setdefault("regions", []).extend(new_regions)

    prepared: list[dict[str, Any]] = []
    for index, source_block in enumerate(blocks):
        cloned = deepcopy(source_block)
        old_id = cloned.get("block_id")
        if not isinstance(old_id, str) or not old_id:
            old_id = f"fallback_block_{index + 1}"
        new_id = old_id
        if new_id in existing_block_ids:
            new_id = f"{old_id}_{provider_suffix}_{index + 1}"
        while new_id in existing_block_ids:
            new_id = f"{new_id}_x"
        cloned["block_id"] = new_id
        existing_block_ids.add(new_id)
        cloned["region_ids"] = [
            region_map[region_id]
            for region_id in (cloned.get("region_ids") or [])
            if region_id in region_map
        ]
        prepared.append(cloned)
    return prepared, region_map


def _box_in_page(value: Any, page: dict[str, Any]) -> bool:
    if not _valid_box(value):
        return False
    width, height = page.get("page_width"), page.get("page_height")
    if not (
        isinstance(width, (int, float)) and not isinstance(width, bool)
        and isinstance(height, (int, float)) and not isinstance(height, bool)
        and width > 0 and height > 0
    ):
        return True
    x0, y0, x1, y1 = (float(item) for item in value[:4])
    return x0 >= -1.0 and y0 >= -1.0 and x1 <= float(width) + 1.0 and y1 <= float(height) + 1.0


def arbitrate_page_results(
    primary_record: dict[str, Any],
    candidate_record: dict[str, Any],
    primary_report: QualityReport,
    candidate_report: QualityReport,
) -> ArbitrationOutcome:
    """Merge only resolved candidate capabilities; never replace primary text."""
    target_codes = _target_codes(primary_report)
    if not target_codes:
        return ArbitrationOutcome(primary_record, False, "arbitration_no_targeted_quality_finding")
    resolved, unresolved = _candidate_resolves(target_codes, candidate_report)
    if not resolved:
        return ArbitrationOutcome(
            primary_record,
            False,
            "arbitration_retained_primary_unresolved:" + ",".join(unresolved),
        )

    capabilities = {
        FINDING_REQUIRED_CAPABILITIES[code]
        for code in target_codes
        if code in FINDING_REQUIRED_CAPABILITIES
    }
    merged = deepcopy(primary_record)
    primary_blocks = [
        block for block in merged.get("blocks", []) if isinstance(block, dict)
    ]
    candidate_blocks = [
        block for block in candidate_record.get("blocks", []) if isinstance(block, dict)
    ]
    added: list[dict[str, Any]] = []
    changed = False

    if "tables" in capabilities:
        for candidate in [
            block for block in candidate_blocks
            if block.get("type") == "table" and _valid_table(block)
        ]:
            primary_tables = [block for block in primary_blocks if block.get("type") == "table"]
            overlapping = [
                block for block in primary_tables
                if _iou(block.get("bbox"), candidate.get("bbox")) >= 0.25
            ]
            if not overlapping and len(primary_tables) == 1:
                overlapping = primary_tables
            if any(_valid_table(block) for block in overlapping):
                continue
            if overlapping:
                primary_blocks = [block for block in primary_blocks if block not in overlapping]
                merged["blocks"] = primary_blocks
            added.append(candidate)
            changed = True

    if "formulas" in capabilities:
        for candidate in [
            block for block in candidate_blocks
            if block.get("type") == "formula" and _valid_formula(block)
        ]:
            primary_formulas = [
                block for block in primary_blocks if block.get("type") == "formula"
            ]
            overlapping = [
                block for block in primary_formulas
                if _iou(block.get("bbox"), candidate.get("bbox")) >= 0.25
            ]
            if not overlapping and len(primary_formulas) == 1:
                overlapping = primary_formulas
            if any(_valid_formula(block) for block in overlapping):
                continue
            if overlapping:
                primary_blocks = [block for block in primary_blocks if block not in overlapping]
                merged["blocks"] = primary_blocks
            added.append(candidate)
            changed = True

    if "text_ocr" in capabilities:
        existing_text = [block for block in primary_blocks if _is_text_block(block)]
        for candidate in [block for block in candidate_blocks if _is_text_block(block)]:
            if any(_same_block(existing, candidate) for existing in existing_text):
                continue
            if any(_iou(existing.get("bbox"), candidate.get("bbox")) >= 0.5 for existing in existing_text):
                continue
            added.append(candidate)
            existing_text.append(candidate)
            changed = True

    if "coordinates" in capabilities:
        for primary in primary_blocks:
            if _box_in_page(primary.get("bbox"), merged):
                continue
            matches = [
                candidate for candidate in candidate_blocks
                if _same_block(primary, candidate)
                and _box_in_page(candidate.get("bbox"), candidate_record)
            ]
            if matches:
                primary["bbox"] = deepcopy(matches[0]["bbox"])
                changed = True

    region_updates: dict[str, list[str]] = {}
    if "regions" in capabilities:
        candidate_regions = {
            region.get("region_id"): region
            for region in candidate_record.get("regions", [])
            if isinstance(region, dict) and isinstance(region.get("region_id"), str)
        }
        primary_regions = {
            region.get("region_id"): region
            for region in merged.get("regions", [])
            if isinstance(region, dict) and isinstance(region.get("region_id"), str)
        }
        for primary in primary_blocks:
            current_ids = primary.get("region_ids") or []
            current_unverified = any(
                primary_regions.get(region_id, {}).get("alignment_status") == "unverified"
                for region_id in current_ids
            )
            missing_relation = not current_ids or any(
                region_id not in primary_regions for region_id in current_ids
            )
            if not (current_unverified or missing_relation):
                continue
            matches = [
                candidate for candidate in candidate_blocks
                if _same_block(primary, candidate)
            ]
            if not matches:
                continue
            candidate_ids = [
                region_id
                for region_id in (matches[0].get("region_ids") or [])
                if region_id in candidate_regions
                and candidate_regions[region_id].get("alignment_status") != "unverified"
            ]
            if candidate_ids:
                region_updates[str(primary.get("block_id"))] = candidate_ids
                changed = True

    if "reading_order" in capabilities:
        text_primary = [block for block in primary_blocks if _is_text_block(block)]
        matched: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for primary in text_primary:
            candidates = [
                candidate for candidate in candidate_blocks
                if _same_block(primary, candidate)
                and isinstance(candidate.get("reading_order"), int)
                and not isinstance(candidate.get("reading_order"), bool)
            ]
            if candidates:
                matched.append((primary, candidates[0]))
        if len(text_primary) >= 2 and len(matched) == len(text_primary):
            for primary, candidate in matched:
                primary["reading_order"] = candidate["reading_order"]
            changed = True

    if not changed:
        return ArbitrationOutcome(
            primary_record,
            False,
            "arbitration_retained_primary_no_safe_component_merge",
        )

    merged["blocks"] = primary_blocks
    extra_region_ids = {
        region_id for region_ids in region_updates.values() for region_id in region_ids
    }
    prepared_added, region_map = _prepare_added_blocks(
        merged,
        candidate_record,
        added,
        extra_region_ids=extra_region_ids,
    )
    merged["blocks"].extend(prepared_added)
    for block in primary_blocks:
        region_ids = region_updates.get(str(block.get("block_id")))
        if region_ids:
            block["region_ids"] = [
                region_map[region_id] for region_id in region_ids if region_id in region_map
            ]
    merged["regions"] = merged.get("regions") or []
    merged["assets"] = list(merged.get("assets") or [])
    known_assets = {
        asset.get("asset_id")
        for asset in merged["assets"]
        if isinstance(asset, dict) and asset.get("asset_id")
    }
    for asset in candidate_record.get("assets", []):
        if isinstance(asset, dict) and asset.get("asset_id") not in known_assets:
            merged["assets"].append(deepcopy(asset))
            known_assets.add(asset.get("asset_id"))
    merged["processing_attempts"] = deepcopy(
        candidate_record.get("processing_attempts")
        or primary_record.get("processing_attempts")
        or []
    )
    merged["warnings"] = list(dict.fromkeys([
        *(merged.get("warnings") or []),
        "Fallback output was selectively merged; primary text blocks were retained",
    ]))
    merged["route"] = "mixed"
    normalize_page_relations(merged)
    return ArbitrationOutcome(
        merged,
        True,
        "arbitration_selective_merge_resolved:" + ",".join(target_codes),
        target_codes,
    )
