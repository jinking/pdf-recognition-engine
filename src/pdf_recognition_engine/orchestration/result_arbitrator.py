"""Per-dimension result arbitration between a primary and a fallback result.

Provider success is never treated as proof of better recognition quality and
provider confidence is never compared.  The primary result stays the base;
a fallback may only repair the specific dimension(s) that caused the
escalation, and only when the recovery can be verified from engineering
evidence.  When recovery cannot be confirmed the primary result is kept and
the dimension is marked unresolved for human review.

Arbitration is per page and per dimension:

``text`` / ``table`` / ``formula``
    The candidate's recovered blocks are adopted only when the candidate
    carries verifiable content for that dimension (text present, table with
    non-empty cells, formula with LaTeX) and its own quality evaluation for
    the dimension passes.

``reading_order``
    The primary blocks are never replaced; their order is changed only when
    the candidate has a verified reading order and every primary block can be
    mapped one-to-one to a candidate block.

``coordinate``
    Only the primary block bounding boxes are replaced with validated
    candidate coordinates; the primary text is preserved.  Replacement is
    applied only when every primary block ends up with valid coordinates.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from hashlib import sha256
from typing import Any

from ..quality.policy import CONTENT_FAILURE_CODES

DOMAIN_DIMENSIONS: tuple[str, ...] = (
    "text",
    "table",
    "formula",
    "reading_order",
    "coordinate",
)

# Dimension -> (content failure type, required capability)
DIMENSION_REQUIREMENT: dict[str, tuple[str, str]] = {
    "text": ("text_missing", "text_recognition"),
    "table": ("table_structure_missing", "table_structure"),
    "formula": ("formula_missing", "formula_recognition"),
    "reading_order": ("reading_order_error", "reading_order"),
    "coordinate": ("coordinate_anomaly", "coordinate_extraction"),
}
_DIMENSION_BY_FAILURE_TYPE = {
    "text_missing": "text",
    "table_structure_missing": "table",
    "formula_missing": "formula",
    "reading_order_error": "reading_order",
    "coordinate_anomaly": "coordinate",
}
_DIMENSION_BY_FAILURE_CODE = {
    code: _DIMENSION_BY_FAILURE_TYPE[failure_type]
    for code, failure_type in CONTENT_FAILURE_CODES.items()
}

NON_TEXT_BLOCK_TYPES = {"table", "formula", "figure"}
COORDINATE_MATCH_SIMILARITY = 0.5
COORDINATE_MIN_COVERAGE = 0.5


def _normalize(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _finite(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def valid_bbox(
    bbox: Any,
    *,
    page_width: float | None = None,
    page_height: float | None = None,
) -> bool:
    """Return True when ``bbox`` is a finite, non-empty, in-bounds xyxy box."""

    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return False
    if not all(_finite(item) for item in bbox[:4]):
        return False
    x0, y0, x1, y1 = (float(item) for item in bbox[:4])
    if x1 <= x0 or y1 <= y0:
        return False
    if page_width is not None and (x0 < -1.0 or x1 > float(page_width) + 1.0):
        return False
    if page_height is not None and (y0 < -1.0 or y1 > float(page_height) + 1.0):
        return False
    return True


def _block_text(block: Mapping[str, Any]) -> str:
    value = block.get("final_text")
    if not isinstance(value, str) or not value.strip():
        value = block.get("text")
    return value if isinstance(value, str) else ""


def _is_text_block(block: Mapping[str, Any]) -> bool:
    return block.get("type") not in NON_TEXT_BLOCK_TYPES


def _table_structured(block: Mapping[str, Any]) -> bool:
    table = block.get("table")
    if not isinstance(table, Mapping):
        return False
    cells = table.get("cells")
    if not isinstance(cells, list) or not cells:
        return False
    non_empty = [
        cell
        for cell in cells
        if isinstance(cell, Mapping) and str(cell.get("text") or "").strip()
    ]
    if not non_empty:
        return False
    row_count = table.get("row_count")
    column_count = table.get("column_count")
    if isinstance(row_count, int) and row_count <= 0:
        return False
    if isinstance(column_count, int) and column_count <= 0:
        return False
    return True


def _formula_latex(block: Mapping[str, Any]) -> str:
    payload = block.get("formula")
    if isinstance(payload, Mapping):
        latex = payload.get("latex")
        if isinstance(latex, str):
            return latex.strip()
    return ""


def _blocks_digest(blocks: Sequence[Mapping[str, Any]]) -> str:
    import json

    encoded = json.dumps(
        list(blocks), ensure_ascii=False, sort_keys=True, default=str
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def _dimension_status(record: Mapping[str, Any], dimension: str) -> str | None:
    report = record.get("quality_report")
    if not isinstance(report, Mapping):
        return None
    dimensions = report.get("dimensions")
    if not isinstance(dimensions, Mapping):
        return None
    entry = dimensions.get(dimension)
    if not isinstance(entry, Mapping):
        return None
    status = entry.get("status")
    return str(status) if isinstance(status, str) else None


def _primary_dimension_deficient(record: Mapping[str, Any], dimension: str) -> bool:
    status = _dimension_status(record, dimension)
    return status in {"fail", "warning"}


def _candidate_dimension_usable(record: Mapping[str, Any], dimension: str) -> bool:
    status = _dimension_status(record, dimension)
    if status is None:
        # Without a candidate quality report the content evidence below is the
        # only verification available; it stays strict.
        return True
    return status in {"pass", "not_applicable"}


def deficient_dimensions(primary: Mapping[str, Any]) -> list[str]:
    """Return domain dimensions that justify capability-driven escalation."""

    report = primary.get("quality_report")
    if not isinstance(report, Mapping):
        return []
    dimensions = report.get("dimensions")
    if not isinstance(dimensions, Mapping):
        return []
    deficient: list[str] = []
    for name in DOMAIN_DIMENSIONS:
        entry = dimensions.get(name)
        if not isinstance(entry, Mapping):
            continue
        if entry.get("status") not in {"fail", "warning"}:
            continue
        findings = entry.get("findings") or []
        codes = {
            str(finding.get("code"))
            for finding in findings
            if isinstance(finding, Mapping)
        }
        if any(code in _DIMENSION_BY_FAILURE_CODE for code in codes):
            deficient.append(name)
    return deficient


def _bbox_center(bbox: Any) -> tuple[float, float] | None:
    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return None
    if not all(_finite(item) for item in bbox[:4]):
        return None
    x0, y0, x1, y1 = (float(item) for item in bbox[:4])
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def _iou(left: Any, right: Any) -> float:
    if not (
        isinstance(left, (list, tuple))
        and isinstance(right, (list, tuple))
        and len(left) >= 4
        and len(right) >= 4
    ):
        return 0.0
    if not all(_finite(item) for item in [*left[:4], *right[:4]]):
        return 0.0
    lx0, ly0, lx1, ly1 = (float(item) for item in left[:4])
    rx0, ry0, rx1, ry1 = (float(item) for item in right[:4])
    width = max(0.0, min(lx1, rx1) - max(lx0, rx0))
    height = max(0.0, min(ly1, ry1) - max(ly0, ry0))
    intersection = width * height
    if intersection <= 0:
        return 0.0
    left_area = max(0.0, lx1 - lx0) * max(0.0, ly1 - ly0)
    right_area = max(0.0, rx1 - rx0) * max(0.0, ry1 - ry0)
    union = left_area + right_area - intersection
    return intersection / union if union > 0 else 0.0


def _match_blocks(
    primary_blocks: list[dict[str, Any]],
    candidate_blocks: list[dict[str, Any]],
) -> dict[int, int]:
    """One-to-one primary index -> candidate index mapping.

    Exact normalized text wins, then bbox IoU, then fuzzy text similarity.
    """

    mapping: dict[int, int] = {}
    used_candidate: set[int] = set()
    # 1. exact text
    for p_index, p_block in enumerate(primary_blocks):
        text = _normalize(_block_text(p_block))
        if not text:
            continue
        for c_index, c_block in enumerate(candidate_blocks):
            if c_index in used_candidate:
                continue
            if _normalize(_block_text(c_block)) == text:
                mapping[p_index] = c_index
                used_candidate.add(c_index)
                break
    # 2. bbox IoU
    for p_index, p_block in enumerate(primary_blocks):
        if p_index in mapping:
            continue
        best_index = None
        best_iou = 0.0
        for c_index, c_block in enumerate(candidate_blocks):
            if c_index in used_candidate:
                continue
            score = _iou(p_block.get("bbox"), c_block.get("bbox"))
            if score > best_iou:
                best_iou = score
                best_index = c_index
        if best_index is not None and best_iou >= 0.3:
            mapping[p_index] = best_index
            used_candidate.add(best_index)
    # 3. fuzzy text
    for p_index, p_block in enumerate(primary_blocks):
        if p_index in mapping:
            continue
        text = _normalize(_block_text(p_block))
        if not text:
            continue
        best_index = None
        best_ratio = 0.0
        for c_index, c_block in enumerate(candidate_blocks):
            if c_index in used_candidate:
                continue
            other = _normalize(_block_text(c_block))
            if not other:
                continue
            ratio = SequenceMatcher(None, text, other, autojunk=False).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_index = c_index
        if best_index is not None and best_ratio >= COORDINATE_MATCH_SIMILARITY:
            mapping[p_index] = best_index
            used_candidate.add(best_index)
    return mapping


class _PageMerger:
    """Mutable working copy of the primary page used during arbitration."""

    def __init__(
        self,
        primary: Mapping[str, Any],
        candidate: Mapping[str, Any] | None,
        *,
        page_width: float | None,
        page_height: float | None,
    ) -> None:
        self.page_width = page_width
        self.page_height = page_height
        self.blocks: list[dict[str, Any]] = [
            copy.deepcopy(dict(block))
            for block in primary.get("blocks", [])
            if isinstance(block, Mapping)
        ]
        self.regions: list[dict[str, Any]] = [
            copy.deepcopy(dict(region))
            for region in primary.get("regions", [])
            if isinstance(region, Mapping)
        ]
        self.candidate = candidate
        self.candidate_label = (
            str(candidate.get("route") or "fallback") if candidate is not None else "fallback"
        )
        self.candidate_blocks: list[dict[str, Any]] = (
            [dict(block) for block in candidate.get("blocks", []) if isinstance(block, Mapping)]
            if candidate is not None
            else []
        )
        self.candidate_regions: dict[str, dict[str, Any]] = {}
        if candidate is not None:
            for region in candidate.get("regions", []):
                if isinstance(region, Mapping) and isinstance(region.get("region_id"), str):
                    self.candidate_regions[region["region_id"]] = dict(region)
        self._region_ids = {
            region.get("region_id")
            for region in self.regions
            if isinstance(region.get("region_id"), str)
        }
        self._block_ids = {
            block.get("block_id")
            for block in self.blocks
            if isinstance(block.get("block_id"), str)
        }
        self.imported_count = 0

    def remove_dimension_blocks(self, dimension: str) -> int:
        def keep(block: Mapping[str, Any]) -> bool:
            block_type = block.get("type")
            if dimension == "table":
                return block_type != "table"
            if dimension == "formula":
                return block_type != "formula"
            if dimension == "text":
                return not _is_text_block(block)
            return True

        before = len(self.blocks)
        self._block_ids = set()
        self.blocks = [block for block in self.blocks if keep(block)]
        for block in self.blocks:
            if isinstance(block.get("block_id"), str):
                self._block_ids.add(block["block_id"])
        return before - len(self.blocks)

    def import_candidate_block(self, candidate_block: Mapping[str, Any]) -> dict[str, Any]:
        block = copy.deepcopy(dict(candidate_block))
        # Region references must resolve inside the merged page.
        new_region_ids: list[str] = []
        for region_id in block.get("region_ids") or []:
            if not isinstance(region_id, str) or not region_id:
                continue
            region = self.candidate_regions.get(region_id)
            if region is None:
                continue
            target_id = region_id
            if target_id in self._region_ids:
                target_id = f"{self.candidate_label}_{region_id}"
                suffix = 2
                while target_id in self._region_ids:
                    target_id = f"{self.candidate_label}_{region_id}_{suffix}"
                    suffix += 1
            if target_id != region_id or target_id not in self._region_ids:
                copied = copy.deepcopy(region)
                copied["region_id"] = target_id
                self.regions.append(copied)
                self._region_ids.add(target_id)
            new_region_ids.append(target_id)
        block["region_ids"] = new_region_ids
        original_id = block.get("block_id")
        base = original_id if isinstance(original_id, str) and original_id else "imported_block"
        block_id = f"{self.candidate_label}_{base}"
        suffix = 2
        while block_id in self._block_ids:
            block_id = f"{self.candidate_label}_{base}_{suffix}"
            suffix += 1
        block["block_id"] = block_id
        self._block_ids.add(block_id)
        self.blocks.append(block)
        self.imported_count += 1
        return block

    def insert_blocks_in_reading_order(
        self, imported: list[dict[str, Any]], *, before_block_index: int | None = None
    ) -> None:
        """Insert imported blocks then renumber reading_order sequentially."""

        if not imported:
            return
        if before_block_index is not None:
            for offset, block in enumerate(imported):
                self.blocks.insert(before_block_index + offset, block)
        # Renumber in the current order unless a caller reorders later.
        for index, block in enumerate(self.blocks, start=1):
            block["reading_order"] = index

    def renumber(self) -> None:
        for index, block in enumerate(self.blocks, start=1):
            block["reading_order"] = index


def _decision(
    dimension: str,
    *,
    source: str,
    target: str | None,
    target_capability: bool | None,
    decision: str,
    reason: str,
) -> dict[str, Any]:
    failure_type, capability = DIMENSION_REQUIREMENT[dimension]
    return {
        "dimension": dimension,
        "source_provider": source,
        "target_provider": target,
        "failure_type": failure_type,
        "required_capability": capability,
        "target_capability": target_capability,
        "decision": decision,
        "decision_reason": reason,
    }


def _candidate_text_blocks(candidate_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        block
        for block in candidate_blocks
        if _is_text_block(block) and _block_text(block).strip()
    ]


def _has_valid_coordinates(
    blocks: list[dict[str, Any]],
    *,
    page_width: float | None,
    page_height: float | None,
) -> bool:
    boxes = [block.get("bbox") for block in blocks if block.get("bbox") is not None]
    if not boxes:
        return False
    return all(valid_bbox(box, page_width=page_width, page_height=page_height) for box in boxes)


def _reading_order_complete(blocks: list[dict[str, Any]]) -> bool:
    if not blocks:
        return False
    orders: list[int] = []
    for block in blocks:
        value = block.get("reading_order")
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        orders.append(value)
    return len(set(orders)) == len(orders) and min(orders) >= 1


def arbitrate_page(
    primary: Mapping[str, Any],
    candidate: Mapping[str, Any] | None,
    *,
    target_dimensions: Sequence[str] | None = None,
    target_capability: Mapping[str, bool] | None = None,
    page_width: float | None = None,
    page_height: float | None = None,
    no_candidate_reason: str = "no_capable_fallback_available",
) -> dict[str, Any]:
    """Arbitrate one fallback result against the primary result per dimension."""

    primary_route = str(primary.get("route") or "unknown")
    candidate_route = (
        str(candidate.get("route") or "unknown") if candidate is not None else None
    )
    targets = list(target_dimensions or deficient_dimensions(primary))
    targets = [dimension for dimension in DOMAIN_DIMENSIONS if dimension in targets]
    capability_map = dict(target_capability or {})

    merger = _PageMerger(
        primary,
        candidate,
        page_width=page_width,
        page_height=page_height,
    )
    decisions: list[dict[str, Any]] = []
    replaced: list[str] = []
    unresolved: list[str] = []

    for dimension in targets:
        capability_ok = capability_map.get(dimension)
        if not _primary_dimension_deficient(primary, dimension):
            # No evidence that the primary dimension is actually worse: keep
            # it.  A successful fallback is never preferred just because it
            # ran last.
            decisions.append(
                _decision(
                    dimension,
                    source=primary_route,
                    target=candidate_route,
                    target_capability=capability_ok,
                    decision="preserve",
                    reason="primary_dimension_not_deficient_no_evidence_of_improvement",
                )
            )
            continue
        if candidate is None:
            decisions.append(
                _decision(
                    dimension,
                    source=primary_route,
                    target=None,
                    target_capability=False if capability_ok is None else bool(capability_ok),
                    decision="preserve",
                    reason=no_candidate_reason,
                )
            )
            unresolved.append(dimension)
            continue
        if capability_ok is False:
            decisions.append(
                _decision(
                    dimension,
                    source=primary_route,
                    target=candidate_route,
                    target_capability=False,
                    decision="preserve",
                    reason="candidate_lacks_required_capability",
                )
            )
            unresolved.append(dimension)
            continue

        result = _arbitrate_dimension(
            merger,
            dimension,
            primary_route=primary_route,
            candidate_route=str(candidate_route),
        )
        decisions.append(result["decision"])
        if result["decision"]["decision"] == "replace":
            replaced.append(dimension)
        else:
            unresolved.append(dimension)

    preserved = [
        dimension
        for dimension in DOMAIN_DIMENSIONS
        if dimension not in replaced and dimension not in unresolved
    ]
    # Dimensions that were not targets are preserved with an explicit record.
    for dimension in preserved:
        decisions.append(
            _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=None,
                decision="preserve",
                reason="dimension_not_targeted_primary_result_retained",
            )
        )
    if replaced:
        merger.renumber()
    candidate_result = None
    if candidate is not None:
        candidate_result = {
            "provider": candidate_route,
            "task_type": candidate.get("task_type"),
            "status": candidate.get("status"),
            "failure_type": candidate.get("failure_type"),
            "block_count": len(merger.candidate_blocks),
            "region_count": len(merger.candidate_regions),
            "blocks_sha256": _blocks_digest(merger.candidate_blocks),
            "dimensions_status": {
                dimension: _dimension_status(candidate, dimension)
                for dimension in DOMAIN_DIMENSIONS
            },
            "selected_dimensions": list(replaced),
            "blocks": copy.deepcopy(merger.candidate_blocks),
            "regions": copy.deepcopy(list(merger.candidate_regions.values())),
        }
    primary_result = {
        "provider": primary_route,
        "task_type": primary.get("task_type"),
        "status": primary.get("status"),
        "failure_type": primary.get("failure_type"),
        "block_count": len(primary.get("blocks", []) or []),
        "region_count": len(primary.get("regions", []) or []),
        "blocks_sha256": _blocks_digest(
            [block for block in primary.get("blocks", []) if isinstance(block, Mapping)]
        ),
        "dimensions_status": {
            dimension: _dimension_status(primary, dimension)
            for dimension in DOMAIN_DIMENSIONS
        },
        "selected_dimensions": list(preserved),
    }
    return {
        "blocks": merger.blocks,
        "regions": merger.regions,
        "candidate_results": [primary_result] + ([candidate_result] if candidate_result else []),
        "arbitration_decisions": decisions,
        "preserved_dimensions": preserved,
        "replaced_dimensions": replaced,
        "unresolved_dimensions": unresolved,
        "selected_result": {
            "provider": primary_route,
            "task_type": primary.get("task_type"),
            "route": primary_route,
            "fallback_provider": candidate_route if replaced else None,
            "preserved_dimensions": list(preserved),
            "replaced_dimensions": list(replaced),
            "unresolved_dimensions": list(unresolved),
            "blocks_from_primary": len(primary.get("blocks", []) or []),
            "blocks_from_fallback": merger.imported_count,
        },
    }


def _arbitrate_dimension(
    merger: _PageMerger,
    dimension: str,
    *,
    primary_route: str,
    candidate_route: str,
) -> dict[str, Any]:
    candidate = merger.candidate
    assert candidate is not None
    if not _candidate_dimension_usable(candidate, dimension):
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="preserve",
                reason="candidate_dimension_not_verified",
            )
        }

    def reject(reason: str) -> dict[str, Any]:
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="preserve",
                reason=reason,
            )
        }

    if dimension == "text":
        recovered = _candidate_text_blocks(merger.candidate_blocks)
        if not recovered:
            return reject("candidate_has_no_verified_text")
        merger.remove_dimension_blocks("text")
        for candidate_block in recovered:
            merger.import_candidate_block(candidate_block)
        merger.renumber()
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="replace",
                reason="primary_text_missing_candidate_text_adopted",
            )
        }

    if dimension == "table":
        tables = [
            block
            for block in merger.candidate_blocks
            if block.get("type") == "table" and _table_structured(block)
        ]
        if not tables:
            return reject("candidate_has_no_verified_table_structure")
        merger.remove_dimension_blocks("table")
        for candidate_block in tables:
            merger.import_candidate_block(candidate_block)
        merger.renumber()
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="replace",
                reason="primary_table_structure_missing_candidate_table_adopted",
            )
        }

    if dimension == "formula":
        formulas = [
            block
            for block in merger.candidate_blocks
            if block.get("type") == "formula" and _formula_latex(block)
        ]
        if not formulas:
            return reject("candidate_has_no_formula_with_latex")
        merger.remove_dimension_blocks("formula")
        for candidate_block in formulas:
            merger.import_candidate_block(candidate_block)
        merger.renumber()
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="replace",
                reason="primary_formula_missing_candidate_formula_adopted",
            )
        }

    if dimension == "reading_order":
        candidate_blocks = merger.candidate_blocks
        if not _reading_order_complete(candidate_blocks):
            return reject("candidate_reading_order_not_explicit")
        mapping = _match_blocks(merger.blocks, candidate_blocks)
        if len(mapping) < len(merger.blocks) or not merger.blocks:
            return reject(
                f"candidate_blocks_do_not_cover_primary_blocks:{len(mapping)}/{len(merger.blocks)}"
            )
        indexed = list(enumerate(merger.blocks))
        indexed.sort(
            key=lambda item: (
                candidate_blocks[mapping[item[0]]].get("reading_order", 0),
                item[0],
            )
        )
        merger.blocks = [block for _, block in indexed]
        merger.renumber()
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="replace",
                reason="candidate_reading_order_verified_for_all_primary_blocks",
            )
        }

    if dimension == "coordinate":
        candidate_blocks = merger.candidate_blocks
        if not _has_valid_coordinates(
            candidate_blocks,
            page_width=merger.page_width,
            page_height=merger.page_height,
        ):
            return reject("candidate_coordinates_not_valid")
        mapping = _match_blocks(merger.blocks, candidate_blocks)
        total = len(merger.blocks)
        if total == 0:
            return reject("primary_has_no_blocks")
        if len(mapping) < max(1, math.ceil(COORDINATE_MIN_COVERAGE * total)):
            return reject(f"coordinate_mapping_coverage_too_low:{len(mapping)}/{total}")
        updated: dict[int, Any] = {}
        for primary_index, candidate_index in mapping.items():
            candidate_bbox = candidate_blocks[candidate_index].get("bbox")
            if valid_bbox(
                candidate_bbox,
                page_width=merger.page_width,
                page_height=merger.page_height,
            ):
                updated[primary_index] = copy.deepcopy(candidate_bbox)
        if not updated:
            return reject("no_valid_candidate_coordinate_mapped")
        original = [copy.deepcopy(block.get("bbox")) for block in merger.blocks]
        for primary_index, bbox in updated.items():
            merger.blocks[primary_index]["bbox"] = bbox
        all_valid = all(
            valid_bbox(
                block.get("bbox"),
                page_width=merger.page_width,
                page_height=merger.page_height,
            )
            for block in merger.blocks
        )
        if not all_valid:
            for primary_index, bbox in enumerate(original):
                merger.blocks[primary_index]["bbox"] = bbox
            return reject("primary_blocks_remain_without_valid_coordinates")
        return {
            "decision": _decision(
                dimension,
                source=primary_route,
                target=candidate_route,
                target_capability=True,
                decision="replace",
                reason=f"candidate_valid_coordinates_adopted_for_{len(updated)}_primary_blocks",
            )
        }

    return reject("dimension_not_arbitrated")
