"""Canonical Document JSON assembly and page-level quality signals."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .preflight import FEATURE_VERSION
from .routing import ROUTING_RULES_VERSION
from .utils import loads_strict_json, sha256_file
from .version import SCHEMA_VERSION

DEFAULT_SCHEMA_VERSION = SCHEMA_VERSION

# Publication lifecycle.  A document directory is only a final deliverable
# once its manifest says ``published``; processing checkpoints and validated
# staging candidates are never allowed to claim that state.
ARTIFACT_STATE_PROCESSING = "processing"
ARTIFACT_STATE_VALIDATED = "validated"
ARTIFACT_STATE_PUBLISHED = "published"
ARTIFACT_STATES = (
    ARTIFACT_STATE_PROCESSING,
    ARTIFACT_STATE_VALIDATED,
    ARTIFACT_STATE_PUBLISHED,
)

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
        "quality_summary": {
            "status": quality_status,
            "pages_passed": passed_count,
            "pages_failed": failed_count,
            "pages_needing_review": review_count,
            "warnings": [
                f"page {page['page_number']}: {warning}"
                for page in pages
                for warning in page["quality"]["warnings"]
            ],
        },
        "assets": [normalize_asset(asset) for asset in (assets or [])],
    }


def verify_manifest_artifacts(
    root: Path,
    manifest: dict[str, Any],
    *,
    expected_state: str | None = None,
) -> list[str]:
    """Cross-check a manifest against the files and canonical document on disk."""

    problems: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest is not an object"]
    state = manifest.get("artifact_state")
    if state not in ARTIFACT_STATES:
        problems.append("manifest artifact_state is missing or not a known state")
    if expected_state is not None and state != expected_state:
        problems.append(
            f"manifest artifact_state is {state!r}, expected {expected_state!r}"
        )
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict):
        problems.append("manifest artifacts is not an object")
        artifacts = {}
    for name in ("document.json", "document.md"):
        expected_digest = artifacts.get(name)
        artifact_path = root / name
        if not isinstance(expected_digest, str) or not expected_digest:
            problems.append(f"manifest has no digest for {name}")
        elif not artifact_path.is_file():
            problems.append(f"manifest artifact is missing on disk: {name}")
        elif sha256_file(artifact_path) != expected_digest:
            problems.append(f"manifest digest does not match the file on disk: {name}")
    document: Any = None
    try:
        document = loads_strict_json(
            (root / "document.json").read_text(encoding="utf-8"),
            label="Canonical document",
        )
    except (OSError, ValueError):
        problems.append("document.json is missing or unreadable while verifying the manifest")
    if isinstance(document, dict):
        document_section = document.get("document") if isinstance(document.get("document"), dict) else {}
        if manifest.get("schema_version") != document.get("schema_version"):
            problems.append("manifest schema_version does not match document.json")
        if manifest.get("document_id") != document_section.get("document_id"):
            problems.append("manifest document_id does not match document.json")
        if manifest.get("source_sha256") != document_section.get("source_sha256"):
            problems.append("manifest source_sha256 does not match document.json")
        if manifest.get("document_status") != document_section.get("status"):
            problems.append("manifest document_status does not match document.json")
        if manifest.get("page_count") != document_section.get("page_count"):
            problems.append("manifest page_count does not match document.json")
        document_assets = document.get("assets") if isinstance(document.get("assets"), list) else []
        document_asset_map = {
            str(asset.get("path")): asset.get("sha256")
            for asset in document_assets
            if isinstance(asset, dict)
        }
        manifest_assets = artifacts.get("assets")
        if not isinstance(manifest_assets, list):
            problems.append("manifest artifacts.assets is not a list")
        else:
            manifest_asset_map = {
                str(asset.get("path")): asset.get("sha256")
                for asset in manifest_assets
                if isinstance(asset, dict)
            }
            if manifest_asset_map != document_asset_map:
                problems.append("manifest artifacts.assets does not match document.json assets")
            for relative_path, digest in manifest_asset_map.items():
                if not relative_path:
                    problems.append("manifest lists an asset with an empty path")
                    continue
                candidate = Path(relative_path)
                if candidate.is_absolute() or ".." in candidate.parts:
                    problems.append(f"manifest asset path escapes the document directory: {relative_path}")
                    continue
                asset_path = root / candidate
                if not asset_path.is_file():
                    problems.append(f"manifest asset is missing on disk: {relative_path}")
                    continue
                if digest and sha256_file(asset_path) != digest:
                    problems.append(f"manifest asset digest does not match the file on disk: {relative_path}")
    return problems
