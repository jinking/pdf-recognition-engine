"""Content-block structure quality dimension."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .models import DimensionReport

VALID_BLOCK_TYPES = {
    "heading",
    "paragraph",
    "list",
    "table",
    "formula",
    "figure",
    "caption",
    "header",
    "footer",
    "footnote",
    "stamp",
    "handwriting",
    "unknown",
}


def evaluate_structure(page: dict[str, Any], features: dict[str, Any]) -> DimensionReport:
    report = DimensionReport("structure")
    if page.get("status") == "skipped":
        report.applicable = False
        return report
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    type_counts = Counter(str(block.get("type") or "") for block in blocks)
    invalid_types = sorted(
        block_type for block_type in type_counts if block_type not in VALID_BLOCK_TYPES
    )
    missing_payloads = 0
    for block in blocks:
        block_type = block.get("type")
        if block_type == "table" and not isinstance(block.get("table"), dict):
            missing_payloads += 1
            report.failure(
                "table_payload_missing",
                f"Table block {block.get('block_id')!r} has no table payload",
            )
        if block_type == "formula" and not isinstance(block.get("formula"), dict):
            missing_payloads += 1
            report.failure(
                "formula_payload_missing",
                f"Formula block {block.get('block_id')!r} has no formula payload",
            )
    block_ids = [block.get("block_id") for block in blocks]
    duplicate_ids = sorted(
        {block_id for block_id in block_ids if block_ids.count(block_id) > 1}
    )
    missing_ids = sum(1 for block in blocks if not block.get("block_id"))

    report.engineering_indicators = {
        "block_count": len(blocks),
        "block_type_counts": dict(type_counts),
        "invalid_block_type_count": len(invalid_types),
        "missing_payload_count": missing_payloads,
        "duplicate_block_id_count": len(duplicate_ids),
        "missing_block_id_count": missing_ids,
        "preflight_layout_complexity_score": features.get("layout_complexity_score"),
    }
    if invalid_types:
        report.failure(
            "invalid_block_type",
            "Unsupported block type(s): " + ", ".join(invalid_types),
        )
    if duplicate_ids:
        report.failure(
            "duplicate_block_id",
            "Duplicate block_id(s): " + ", ".join(str(item) for item in duplicate_ids),
        )
    if missing_ids:
        report.failure("missing_block_id", f"{missing_ids} block(s) have no block_id")
    if not blocks:
        if page.get("status") in {"failed", "partial"} or page.get("route") != "native_pdf":
            report.failure(
                "no_content_blocks",
                "Page has no content blocks",
            )
        else:
            report.failure("no_content_blocks", "Page has no content blocks")
        return report
    unknown_ratio = type_counts.get("unknown", 0) / len(blocks)
    if unknown_ratio >= 0.5:
        report.warning(
            "unclassified_blocks",
            f"{type_counts.get('unknown', 0)} of {len(blocks)} blocks are unclassified",
        )
    elif type_counts.get("unknown"):
        report.warning(
            "unclassified_blocks",
            f"{type_counts.get('unknown')} block(s) are unclassified",
        )
    return report
