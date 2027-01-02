"""Canonical Document JSON assembly and page-level quality signals."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from .. import __version__
from ..preflight import FEATURE_VERSION
from ..routing import ROUTING_RULES_VERSION
from ..version import SCHEMA_VERSION

DEFAULT_SCHEMA_VERSION = SCHEMA_VERSION

# V1.0 asset `kind` values mapped onto the V1.1 asset `type` enum.
_KIND_TO_ASSET_TYPE = {
    "page_render": "source_page_render",
    "pdf_render": "source_page_render",
    "image_normalization": "ocr_input_image",
    "figure": "figure",
    "crop": "crop",
    "source_attachment": "source_attachment",
    "provider_raw_json": "provider_raw_json",
    "provider_raw_zip": "provider_raw_zip",
}


def timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def normalize_asset(asset: dict[str, Any]) -> dict[str, Any]:
    """Ensure an asset carries the V1.1 required ``asset_id``/``type``/``path``."""

    output = dict(asset)
    output.setdefault("asset_id", output.get("path"))
    if not output.get("type"):
        mapped = _KIND_TO_ASSET_TYPE.get(str(output.get("kind") or ""))
        if mapped:
            output["type"] = mapped
    return output


def page_quality(features: dict[str, Any], blocks: list[dict[str, Any]], warnings: list[str]) -> dict[str, Any]:
    has_content = any((block.get("text") or "").strip() or block.get("type") in {"table", "figure", "formula"} for block in blocks)
    table_candidates = features.get("table_candidate_count") or 0
    actual_tables = sum(1 for block in blocks if block.get("type") == "table")
    text_status = "pass" if has_content else "fail"
    if features.get("source_type") == "native_pdf" and features.get("extractable_char_count", 0) == 0:
        text_status = "fail"
    if features.get("source_type") == "image" and has_content:
        text_status = "pass"
    structure_status = "warning" if features.get("layout_complexity_score", 0) >= 40 else "pass"
    if table_candidates and not actual_tables:
        structure_status = "warning"
    if not table_candidates and not any(block.get("type") in {"table", "formula", "figure"} for block in blocks):
        table_status = "not_applicable"
    else:
        table_status = "pass" if actual_tables or not table_candidates else "warning"
    reading_order_status = "warning" if features.get("reading_order_risk") else "pass"
    quality_warnings = list(dict.fromkeys(warnings))
    if not has_content:
        quality_warnings.append("No text or structure blocks were produced")
    if table_candidates and not actual_tables:
        quality_warnings.append("A table candidate was detected but no table block was recovered")
    if features.get("layout_complexity_score", 0) and features.get("layout_complexity_score", 0) >= 40:
        quality_warnings.append("Complex layout feature score is an uncalibrated routing signal")
    needs_review = bool(quality_warnings or text_status == "fail" or structure_status == "warning" or reading_order_status == "warning")
    return {
        "text_layer_quality": features.get("native_text_quality") if features.get("source_type") != "image" else None,
        "text_completeness_status": text_status,
        "structure_status": structure_status,
        "reading_order_status": reading_order_status,
        "table_status": table_status,
        "needs_review": needs_review,
        "warnings": list(dict.fromkeys(quality_warnings)),
    }


def document_status(pages: list[dict[str, Any]]) -> str:
    if not pages or all(page.get("status") == "failed" for page in pages):
        return "failed"
    if any(page.get("status") != "completed" for page in pages):
        return "partial"
    return "completed"


def build_document_json(
    *,
    source_name: str,
    source_sha256: str,
    source_mime_type: str,
    source_type: str,
    pages: list[dict[str, Any]],
    created_at: str,
    completed_at: str,
    processing_pages: list[dict[str, Any]],
    provider_versions: list[dict[str, Any]],
    assets: list[dict[str, Any]] | None = None,
    schema_version: str = DEFAULT_SCHEMA_VERSION,
) -> dict[str, Any]:
    status = document_status(pages)
    failed_count = sum(1 for page in pages if page.get("status") == "failed")
    passed_count = sum(1 for page in pages if page.get("status") == "completed" and not page["quality"]["needs_review"])
    review_count = sum(1 for page in pages if page["quality"]["needs_review"])
    quality_status = "pass" if failed_count == 0 and review_count == 0 else ("fail" if failed_count == len(pages) else "partial")
    reports = [
        page.get("quality_report")
        for page in pages
        if isinstance(page.get("quality_report"), dict)
    ]
    action_counts = Counter(str(report.get("recommended_action") or "unknown") for report in reports)
    quality_policy_version = next(
        (
            report.get("quality_policy_version")
            for report in reports
            if report.get("quality_policy_version")
        ),
        None,
    )
    hard_failure_pages = sum(1 for report in reports if report.get("hard_failures"))
    quality_summary = {
        "status": quality_status,
        "pages_passed": passed_count,
        "pages_failed": failed_count,
        "pages_needing_review": review_count,
        "human_review_status": "pending" if review_count else "not_required",
        "quality_policy_version": quality_policy_version,
        "pages_by_recommended_action": {key: action_counts[key] for key in sorted(action_counts)},
        "pages_with_hard_failures": hard_failure_pages,
        "warnings": [
            f"page {page['page_number']}: {warning}"
            for page in pages
            for warning in page["quality"]["warnings"]
        ],
    }
    return {
        "schema_version": schema_version,
        "document": {
            "document_id": f"doc_{source_sha256[:20]}",
            "source_name": source_name,
            "source_sha256": source_sha256,
            "source_mime_type": source_mime_type,
            "source_type": source_type,
            "page_count": len(pages),
            "language": ["zh-CN"],
            "created_at": created_at,
            "completed_at": completed_at,
            "status": status,
        },
        "pages": pages,
        "processing": {
            "engine_version": __version__,
            "routing_rules_version": ROUTING_RULES_VERSION,
            "preflight_feature_version": FEATURE_VERSION,
            "providers": provider_versions,
            "pages": processing_pages,
        },
        "quality_summary": quality_summary,
        "assets": [normalize_asset(asset) for asset in (assets or [])],
    }
