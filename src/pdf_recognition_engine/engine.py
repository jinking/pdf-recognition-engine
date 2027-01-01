"""Page-by-page recognition orchestration with resumable output artifacts."""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.mineru_v4 import MinerUCloudV4Adapter
from .adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from .config import Settings
from .evidence import load_provider_index, verify_asset_consistency
from .ingestion import IngestedDocument, PageAsset, ingest_file
from .markdown import render_markdown
from .native_pdf import extract_native_page
from .output import (
    ARTIFACT_STATE_PROCESSING,
    ARTIFACT_STATE_PUBLISHED,
    ARTIFACT_STATE_VALIDATED,
    build_document_json,
    page_quality,
    timestamp,
    verify_manifest_artifacts,
)
from .preflight import (
    FEATURE_VERSION,
    analyze_image_page,
    analyze_pdf_page,
    merge_scanned_pdf_features,
)
from .providers.base import DocumentProvider, PageInput, ProviderError, ProviderResult
from .providers.factory import build_providers
from .regions import PageContext, assess_page_geometry, verify_page_geometry
from .routing import ROUTING_RULES_VERSION, RouteDecision, escalation_route, route_page
from .utils import atomic_write, sha256_bytes, sha256_file, stable_hash
from .validation import validate_document
from .version import MANIFEST_VERSION

logger = logging.getLogger("pdf_recognition_engine")


def run_document(
    path: str | Path,
    output_dir: str | Path,
    *,
    settings: Settings | None = None,
    password: str | None = None,
    providers: Mapping[str, DocumentProvider] | None = None,
    resume: bool = False,
    schema_path: str | Path | None = None,
) -> dict[str, Any]:
    """Process one file and write JSON, Markdown, and manifest artifacts."""

    config = settings or Settings.from_env()
    source_path = Path(path).expanduser().resolve()
    provider_map = dict(providers) if providers is not None else build_providers(config)
    config.cache_dir.mkdir(parents=True, exist_ok=True)
    started = timestamp()
    with tempfile.TemporaryDirectory(prefix="pdf-engine-", dir=config.cache_dir) as work_name:
        work_dir = Path(work_name)
        ingested = ingest_file(source_path, work_dir, config.render_dpi, password)
        document_id = f"doc_{ingested.source_sha256[:20]}"
        output_root = Path(output_dir)
        output_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = output_root / document_id
        staging = output_root / f".{document_id}.staging"
        previous = output_root / f".{document_id}.previous"
        _recover_interrupted_publish(target, staging, previous)
        if not resume and staging.exists():
            # Keep an earlier interrupted checkpoint instead of deleting it.
            _archive_stale_checkpoint(output_root, document_id, staging)

        previous_document_path: Path | None = None
        seed_root: Path | None = None
        if resume:
            if (staging / "document.json").exists():
                previous_document_path = staging / "document.json"
            elif (staging / "checkpoint.document.json").exists():
                previous_document_path = staging / "checkpoint.document.json"
            elif (target / "document.json").exists():
                previous_document_path = target / "document.json"
                seed_root = target
        if seed_root is not None:
            _seed_staging_from_target(seed_root, staging)
        staging.mkdir(parents=True, exist_ok=True, mode=0o700)

        old_pages: dict[int, dict[str, Any]] = {}
        old_fingerprints: dict[int, str] = {}
        all_assets: dict[str, dict[str, Any]] = {}
        if previous_document_path is not None:
            try:
                previous_document = json.loads(
                    previous_document_path.read_text(encoding="utf-8")
                )
                if (
                    previous_document.get("document", {}).get("source_sha256")
                    == ingested.source_sha256
                ):
                    stored_assets = previous_document.get("assets", [])
                    assets_valid = all(
                        _stored_asset_is_valid(staging, item)
                        for item in stored_assets
                    )
                    if assets_valid:
                        old_pages = {
                            page["page_number"]: page
                            for page in previous_document.get("pages", [])
                        }
                        all_assets = {
                            item["path"]: item
                            for item in stored_assets
                            if item.get("path")
                        }
                        old_fingerprints = {
                            int(item["page_number"]): item["input_sha256"]
                            for item in previous_document.get("processing", {}).get(
                                "pages", []
                            )
                            if "input_sha256" in item
                        }
            except (OSError, ValueError, KeyError, TypeError):
                old_pages = {}
                old_fingerprints = {}

        pdf_document = None
        if ingested.source_type == "pdf":
            import pymupdf as fitz

            pdf_document = fitz.open(source_path)
            if pdf_document.needs_pass and password:
                pdf_document.authenticate(password)
        pages: list[dict[str, Any]] = []
        processing_pages: list[dict[str, Any]] = []
        all_provider_versions: dict[str, dict[str, Any]] = {}
        try:
            for page_asset in ingested.pages:
                if pdf_document is not None:
                    features = analyze_pdf_page(pdf_document.load_page(page_asset.page_number - 1))
                    if features["source_type"] == "scanned_pdf":
                        raster_features = analyze_image_page(
                            page_asset.pixel_width,
                            page_asset.pixel_height,
                            page_asset.image_path,
                            source_type="scanned_pdf",
                        )
                        features = merge_scanned_pdf_features(features, raster_features)
                else:
                    features = analyze_image_page(
                        page_asset.pixel_width,
                        page_asset.pixel_height,
                        page_asset.image_path,
                    )
                page_asset.preflight = features
                page_asset.source_type = features["source_type"]
                decision = route_page(features, page_asset.source_type)
                page_fingerprint = stable_hash(
                    {
                        "source_page_sha256": page_asset.image_sha256,
                        "preflight_feature_version": features["feature_version"],
                        "engine_version": __version__,
                        "route_signature": _route_signature(decision, config),
                    }
                )
                page_render_asset = _persist_page_render(
                    page_asset,
                    staging / "assets",
                    is_ocr_page=decision.route != "native_pdf",
                )
                all_assets[page_render_asset["path"]] = page_render_asset
                geometry_context = PageContext(
                    page_number=page_asset.page_number,
                    page_width_pt=page_asset.page_width,
                    page_height_pt=page_asset.page_height,
                    pixel_width=page_asset.pixel_width,
                    pixel_height=page_asset.pixel_height,
                    render_dpi=page_asset.render_dpi,
                    rotation=page_asset.rotation,
                    source_type=page_asset.source_type,
                    source_page_asset_id=page_render_asset["asset_id"],
                    ocr_input_asset_id=page_render_asset["asset_id"],
                )
                geometry_warnings = verify_page_geometry(geometry_context)
                geometry_assessment = assess_page_geometry(geometry_context)
                geometry_context = PageContext(
                    page_number=page_asset.page_number,
                    page_width_pt=page_asset.page_width,
                    page_height_pt=page_asset.page_height,
                    pixel_width=page_asset.pixel_width,
                    pixel_height=page_asset.pixel_height,
                    render_dpi=page_asset.render_dpi,
                    rotation=page_asset.rotation,
                    source_type=page_asset.source_type,
                    source_page_asset_id=page_render_asset["asset_id"],
                    ocr_input_asset_id=page_render_asset["asset_id"],
                )
                geometry_warnings = verify_page_geometry(geometry_context)
                geometry_assessment = assess_page_geometry(geometry_context)
                previous_page = old_pages.get(page_asset.page_number)
                if (
                    previous_page
                    and previous_page.get("status") == "completed"
                    and old_fingerprints.get(page_asset.page_number) == page_fingerprint
                ):
                    page_record = previous_page
                    decision = RouteDecision(
                        decision.route,
                        decision.task_type,
                        "Reused completed page with identical source and feature fingerprints",
                        decision.candidates,
                        features.get("layout_complexity_score"),
                    )
                else:
                    page_record = _process_page(
                        page_asset,
                        decision,
                        source_path,
                        password,
                        provider_map,
                        config,
                        page_index=page_asset.page_number - 1,
                        assets_dir=staging / "assets",
                        page_render_asset_id=page_render_asset["asset_id"],
                    )
                for asset in page_record.pop("assets", []):
                    all_assets[asset["path"]] = asset
                # The provider index is the process level registry of raw
                # payloads: it keeps evidence of failed and superseded
                # attempts that never reached the final provider result.
                for asset in load_provider_index(staging):
                    all_assets[asset["path"]] = asset
                page_record["page_number"] = page_asset.page_number
                page_record["page_width"] = page_asset.page_width
                page_record["page_height"] = page_asset.page_height
                page_record["rotation"] = page_asset.rotation
                page_record["coordinate_system"] = "top_left_pdf_point"
                page_record["source_type"] = page_asset.source_type
                page_record["route"] = page_record.get("route", decision.route)
                page_record["render_dpi"] = page_asset.render_dpi
                page_record["source_page_asset_id"] = page_render_asset["asset_id"]
                page_record["page_geometry"] = geometry_assessment.as_dict()
                page_record["page_geometry"] = geometry_assessment.as_dict()
                if page_render_asset["type"] == "ocr_input_image":
                    page_record["ocr_input_asset_id"] = page_render_asset["asset_id"]
                    page_record["source_transform_status"] = "identity"
                else:
                    page_record.pop("ocr_input_asset_id", None)
                    page_record["source_transform_status"] = "not_applicable"
                page_record.setdefault("regions", [])
                page_record["quality"] = page_quality(features, page_record.get("blocks", []), page_record.get("warnings", []))
                if page_record["quality"]["text_completeness_status"] == "fail" and page_record["status"] == "completed":
                    page_record["status"] = "partial"
                page_record.setdefault("warnings", [])
                pages.append(page_record)
                processing_pages.append(
                    {
                        "page_number": page_asset.page_number,
                        "input_sha256": page_fingerprint,
                        "page_image_sha256": page_asset.image_sha256,
                        "render": page_asset.transform,
                        "preflight": features,
                        "route_decision": decision.as_dict(),
                        "page_geometry": geometry_assessment.as_dict(),
                        "geometry_warnings": geometry_warnings,
                    }
                )
                for attempt in page_record.get("processing_attempts", []):
                    provider_name = attempt.get("provider")
                    version_key = (
                        f"{provider_name}:{attempt.get('model_sku')}:{attempt.get('api_version')}"
                    )
                    if provider_name and version_key not in all_provider_versions:
                        version = {
                            "provider": provider_name,
                            "model_sku": attempt.get("model_sku"),
                            "api_version": attempt.get("api_version"),
                        }
                        all_provider_versions[version_key] = version

                document_json = build_document_json(
                    source_name=source_path.name,
                    source_sha256=ingested.source_sha256,
                    source_mime_type=ingested.source_mime_type,
                    source_type=ingested.source_type,
                    pages=list(pages) + _unprocessed_page_stubs(ingested.pages[len(pages) :]),
                    created_at=started,
                    completed_at=timestamp(),
                    processing_pages=processing_pages
                    + _unprocessed_fingerprint_stubs(ingested.pages[len(pages) :]),
                    provider_versions=list(all_provider_versions.values()),
                    assets=list(all_assets.values()),
                )
                # Write a checkpoint after every input page; failed pages remain
                # explicit and the checkpoint is never a published deliverable.
                _write_artifacts(
                    staging,
                    document_json,
                    ingested,
                    config,
                    artifact_state=ARTIFACT_STATE_PROCESSING,
                    checkpoint=True,
                    prefix="checkpoint.",
                )
        finally:
            if pdf_document is not None:
                pdf_document.close()

        final_document = build_document_json(
            source_name=source_path.name,
            source_sha256=ingested.source_sha256,
            source_mime_type=ingested.source_mime_type,
            source_type=ingested.source_type,
            pages=pages,
            created_at=started,
            completed_at=timestamp(),
            processing_pages=processing_pages,
            provider_versions=list(all_provider_versions.values()),
            assets=list(all_assets.values()),
        )
        schema_errors = validate_document(final_document, schema_path)
        if schema_errors:
            # The validated target (if any) and the previous checkpoint stay
            # untouched; no document.json is written for an invalid document.
            raise ValueError("Canonical document failed JSON Schema validation: " + "; ".join(schema_errors))
        asset_problems = verify_asset_consistency(staging, final_document.get("assets", []))
        if asset_problems:
            raise ValueError(
                "Asset consistency check failed: " + "; ".join(asset_problems)
            )
        _write_artifacts(
            staging,
            final_document,
            ingested,
            config,
            artifact_state=ARTIFACT_STATE_VALIDATED,
        )
        manifest_path = staging / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _remove_candidate_artifacts(staging)
            raise ValueError(f"Manifest verification failed: {type(exc).__name__}") from exc
        manifest_problems = verify_manifest_artifacts(
            staging, manifest, expected_state=ARTIFACT_STATE_VALIDATED
        )
        if manifest_problems:
            _remove_candidate_artifacts(staging)
            raise ValueError(
                "Manifest verification failed: " + "; ".join(manifest_problems)
            )
        _publish_staging(staging, target, previous)
        return final_document


def _process_page(
    asset: PageAsset,
    decision: RouteDecision,
    source_path: Path,
    password: str | None,
    providers: Mapping[str, DocumentProvider],
    settings: Settings,
    page_index: int,
    assets_dir: Path,
    page_render_asset_id: str | None = None,
) -> dict[str, Any]:
    if decision.route == "native_pdf":
        blocks, warnings = extract_native_page(source_path, page_index, password)
        attempt = {
            "provider": "pymupdf",
            "model_sku": None,
            "model_version": None,
            "api_version": None,
            "task_type": "native_text_and_structure",
            "started_at": timestamp(),
            "completed_at": timestamp(),
            "duration_ms": 0,
            "usage": None,
            "cost": 0.0,
            "status": "success" if blocks else "partial",
            "error_code": None,
            "input_sha256": asset.image_sha256,
            "response_sha256": stable_hash(blocks),
        }
        return {
            "page_number": asset.page_number,
            "route": decision.route,
            "status": "completed" if blocks else "partial",
            "blocks": blocks,
            "regions": [],
            "warnings": warnings,
            "processing_attempts": [attempt],
        }

    native_fallback: tuple[list[dict[str, Any]], list[str]] | None = None
    if asset.preflight.get("native_text_passes"):
        native_fallback = extract_native_page(source_path, page_index, password)
    native_attempt = _native_attempt(asset, native_fallback) if native_fallback else None

    provider_name = decision.route
    attempts: list[dict[str, Any]] = []
    all_warnings: list[str] = []
    collected_assets: list[dict[str, Any]] = []
    result = _call_provider(
        provider_name,
        decision.task_type,
        asset,
        providers,
        settings,
        attempts,
        assets_dir,
        page_render_asset_id,
    )
    if result is not None:
        collected_assets.extend(result.assets)
        all_warnings.extend(result.warnings)
        if result.status == "success" and result.blocks:
            blocks = result.blocks
            route = provider_name
            if native_fallback and native_fallback[0]:
                blocks = _merge_native_and_provider_blocks(native_fallback[0], result.blocks)
                route = "mixed"
                attempts.insert(0, native_attempt)
                all_warnings.append("Passing native text was preserved and merged with provider structure")
            return {
                "page_number": asset.page_number,
                "route": route,
                "status": "completed",
                "blocks": blocks,
                "regions": list(result.regions),
                "warnings": all_warnings,
                "processing_attempts": attempts,
                "assets": collected_assets,
            }
        all_warnings.extend(result.warnings or ["Provider returned no usable blocks"])

    escalation = escalation_route(provider_name)
    if escalation:
        escalated = _call_provider(
            escalation,
            "document_structure",
            asset,
            providers,
            settings,
            attempts,
            assets_dir,
            page_render_asset_id,
        )
        if escalated is not None:
            collected_assets.extend(escalated.assets)
            all_warnings.extend(escalated.warnings)
            if escalated.status == "success" and escalated.blocks:
                blocks = escalated.blocks
                route = escalation
                if native_fallback and native_fallback[0]:
                    blocks = _merge_native_and_provider_blocks(native_fallback[0], escalated.blocks)
                    route = "mixed"
                    attempts.insert(0, native_attempt)
                    all_warnings.append("Passing native text was preserved and merged with provider structure")
                return {
                    "page_number": asset.page_number,
                    "route": route,
                    "status": "completed",
                    "blocks": blocks,
                    "regions": list(escalated.regions),
                    "warnings": all_warnings,
                    "processing_attempts": attempts,
                    "assets": collected_assets,
                }
    if native_fallback and native_fallback[0]:
        native_blocks, native_warnings = native_fallback
        if native_attempt:
            attempts.insert(0, native_attempt)
        all_warnings.extend(native_warnings)
        all_warnings.append("Complex-layout provider did not complete; retained native PDF text as a partial fallback")
        return {
            "page_number": asset.page_number,
            "route": "native_pdf",
            "status": "partial",
            "blocks": native_blocks,
            "regions": [],
            "warnings": list(dict.fromkeys(all_warnings)),
            "processing_attempts": attempts,
        }
    return {
        "page_number": asset.page_number,
        "route": provider_name,
        "status": "failed",
        "blocks": [],
        "regions": [],
        "warnings": list(dict.fromkeys(all_warnings or ["No configured provider completed this page"])),
        "processing_attempts": attempts,
    }


def _native_attempt(asset: PageAsset, native_result: tuple[list[dict[str, Any]], list[str]] | None) -> dict[str, Any]:
    blocks = native_result[0] if native_result else []
    return {
        "provider": "pymupdf",
        "model_sku": None,
        "model_version": None,
        "api_version": None,
        "task_type": "native_text_and_structure",
        "started_at": timestamp(),
        "completed_at": timestamp(),
        "duration_ms": 0,
        "usage": None,
        "cost": 0.0,
        "status": "success" if blocks else "partial",
        "error_code": None if blocks else "native_empty_result",
        "input_sha256": asset.image_sha256,
        "response_sha256": stable_hash(blocks),
    }


def _merge_native_and_provider_blocks(
    native_blocks: list[dict[str, Any]], provider_blocks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    provider_tables = [
        block
        for block in provider_blocks
        if block.get("type") == "table" and _provider_table_has_content(block)
    ]
    retained_native: list[dict[str, Any]] = []
    for block in native_blocks:
        if block.get("type") == "table" and any(
            _bbox_overlap_ratio(block.get("bbox"), table.get("bbox")) >= 0.5
            for table in provider_tables
        ):
            continue
        retained_native.append(dict(block))

    native_text = [
        (normalized, block)
        for block in retained_native
        if (normalized := _normalize_block_text(block.get("text")))
    ]
    retained_provider: list[dict[str, Any]] = []
    for block in provider_blocks:
        if block.get("type") == "table" and not _provider_table_has_content(block):
            if any(
                native.get("type") == "table"
                and _bbox_overlap_ratio(native.get("bbox"), block.get("bbox")) >= 0.5
                for native in retained_native
            ):
                continue
        normalized = _normalize_block_text(block.get("text"))
        if normalized and block.get("type") not in {"table", "formula", "figure"} and any(
            normalized == native_normalized
            and _bbox_overlap_ratio(block.get("bbox"), native.get("bbox")) >= 0.5
            for native_normalized, native in native_text
        ):
            continue
        retained_provider.append(dict(block))

    merged = _merge_reading_order(retained_native, retained_provider)
    for order, block in enumerate(merged, start=1):
        block["reading_order"] = order
    return merged


def _provider_table_has_content(block: dict[str, Any]) -> bool:
    table = block.get("table")
    if not isinstance(table, dict):
        return False
    cells = table.get("cells") or []
    if any(str(cell.get("text") or "").strip() for cell in cells if isinstance(cell, dict)):
        return True
    return False


def _merge_reading_order(
    native_blocks: list[dict[str, Any]], provider_blocks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if not provider_blocks:
        return sorted(native_blocks, key=lambda block: _reading_order_number(block, 0))

    provider_entries = [
        (_reading_order_number(block, index + 1), index, block)
        for index, block in enumerate(provider_blocks)
    ]
    provider_entries.sort(key=lambda item: (item[0], item[1]))
    provider_centers = [
        (order, index, block, _bbox_center(block.get("bbox")))
        for order, index, block in provider_entries
    ]
    valid_centers = [center for _, _, _, center in provider_centers if center]
    width = max((center[0] for center in valid_centers), default=1.0) - min(
        (center[0] for center in valid_centers), default=0.0
    )
    height = max((center[1] for center in valid_centers), default=1.0) - min(
        (center[1] for center in valid_centers), default=0.0
    )
    width = max(width, 1.0)
    height = max(height, 1.0)
    ordered: list[tuple[float, int, int, dict[str, Any]]] = [
        (order, 1, index, block) for order, index, block in provider_entries
    ]

    for index, block in enumerate(native_blocks):
        center = _bbox_center(block.get("bbox"))
        anchored = [entry for entry in provider_centers if entry[3] is not None]
        if center and anchored:
            anchor = min(
                anchored,
                key=lambda entry: abs(center[0] - entry[3][0]) / width
                + abs(center[1] - entry[3][1]) / height,
            )
            anchor_order, _, _, anchor_center = anchor
            assert anchor_center is not None
            if center[1] < anchor_center[1]:
                offset = -0.25
            elif center[1] > anchor_center[1]:
                offset = 0.25
            elif center[0] < anchor_center[0]:
                offset = -0.25
            else:
                offset = 0.25
            order = anchor_order + offset
            spatial_tiebreak = int(center[1] * 1000 + center[0])
        else:
            order = _reading_order_number(block, len(provider_entries) + index + 1)
            spatial_tiebreak = index
        ordered.append((order, 0, spatial_tiebreak, block))

    ordered.sort(key=lambda item: (item[0], item[1], item[2]))
    return [block for _, _, _, block in ordered]


def _reading_order_number(block: dict[str, Any], fallback: int) -> float:
    try:
        return float(block.get("reading_order", fallback))
    except (TypeError, ValueError):
        return float(fallback)


def _bbox_center(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, list) or len(value) < 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value[:4])
    except (TypeError, ValueError):
        return None
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def _normalize_block_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _bbox_overlap_ratio(left: Any, right: Any) -> float:
    if not isinstance(left, list) or len(left) < 4 or not isinstance(right, list) or len(right) < 4:
        return 0.0
    width = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    height = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    intersection = width * height
    area_left = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    area_right = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    return intersection / max(min(area_left, area_right), 1e-9)


def _call_provider(
    provider_name: str,
    task_type: str,
    asset: PageAsset,
    providers: Mapping[str, DocumentProvider],
    settings: Settings,
    attempts: list[dict[str, Any]],
    assets_dir: Path,
    page_render_asset_id: str | None = None,
) -> ProviderResult | None:
    provider = providers.get(provider_name)
    if provider is None:
        required = {
            "paddle_text_ocr": "PADDLEOCR_ACCESS_TOKEN",
            "paddle_structure": "PADDLEOCR_ACCESS_TOKEN",
            "mineru_vlm": "MINERU_API_KEY and MINERU_ENDPOINT",
        }.get(provider_name, "provider configuration")
        attempts.append(
            {
                "provider": provider_name,
                "model_sku": None,
                "model_version": None,
                "api_version": None,
                "task_type": task_type,
                "started_at": timestamp(),
                "completed_at": timestamp(),
                "duration_ms": 0,
                "usage": None,
                "cost": None,
                "status": "failed",
                "error_code": "BLOCKED_EXTERNAL_CONFIGURATION",
                "input_sha256": asset.image_sha256,
                "response_sha256": None,
            }
        )
        logger.info("Provider unavailable: provider=%s missing configuration=%s", provider_name, required)
        return None

    page_input = PageInput(
        page_number=asset.page_number,
        image_path=asset.image_path,
        input_sha256=asset.image_sha256,
        page_width=asset.page_width,
        page_height=asset.page_height,
        pixel_width=asset.pixel_width,
        pixel_height=asset.pixel_height,
        source_type=asset.source_type,
        rotation=asset.rotation,
        assets_dir=assets_dir,
        document_dir=assets_dir.parent if assets_dir is not None else None,
        render_dpi=asset.render_dpi,
        source_page_asset_id=page_render_asset_id,
        ocr_input_asset_id=page_render_asset_id,
    )
    retries = max(1, settings.max_provider_retries)
    for attempt_index in range(retries):
        started = timestamp()
        wall_start = time.monotonic()
        try:
            result = provider.parse_page(page_input, task_type)
            duration_ms = int((time.monotonic() - wall_start) * 1000)
            attempt_record: dict[str, Any] = {
                "provider": result.provider,
                "model_sku": result.model_sku,
                "model_version": result.model_sku,
                "api_version": result.api_version,
                "task_type": task_type,
                "started_at": started,
                "completed_at": timestamp(),
                "duration_ms": duration_ms,
                "usage": result.usage,
                "cost": result.cost,
                "status": result.status,
                "error_code": None if result.status == "success" else "provider_partial_result",
                "input_sha256": asset.image_sha256,
                "response_sha256": result.raw_response_sha256,
                "remote_task_id": result.metadata.get("remote_task_id"),
                "remote_batch_id": result.metadata.get("remote_batch_id"),
                "remote_cleanup_status": result.metadata.get("remote_cleanup_status"),
            }
            if result.adapter_metadata:
                attempt_record["region_count"] = len(result.regions)
                attempt_record["adapter"] = dict(result.adapter_metadata)
                attempt_record["raw_payload_asset_id"] = result.adapter_metadata.get(
                    "raw_payload_asset_id"
                )
                attempt_record["raw_payload_sha256"] = result.adapter_metadata.get(
                    "raw_payload_sha256"
                )
                attempt_record["raw_payload_bytes"] = result.adapter_metadata.get(
                    "raw_payload_bytes"
                )
            attempts.append(attempt_record)
            return result
        except ProviderError as exc:
            attempts.append(
                _failed_attempt(
                    provider_name,
                    task_type,
                    asset,
                    started,
                    wall_start,
                    exc.code,
                    raw_payload_asset_id=exc.raw_payload_asset_id,
                    raw_payload_sha256=exc.raw_payload_sha256,
                    raw_payload_bytes=exc.raw_payload_bytes,
                )
            )
            logger.warning("Provider request failed: provider=%s code=%s", provider_name, exc.code)
            if not exc.retryable:
                return None
            if attempt_index + 1 < retries:
                time.sleep(settings.retry_backoff_seconds * (2**attempt_index))
        except Exception as exc:
            attempts.append(
                _failed_attempt(
                    provider_name,
                    task_type,
                    asset,
                    started,
                    wall_start,
                    type(exc).__name__,
                    raw_payload_asset_id=getattr(exc, "raw_payload_asset_id", None),
                    raw_payload_sha256=getattr(exc, "raw_payload_sha256", None),
                    raw_payload_bytes=getattr(exc, "raw_payload_bytes", None),
                )
            )
            logger.error("Provider adapter raised an unexpected error: provider=%s code=%s", provider_name, type(exc).__name__)
            return None
    return None


def _route_signature(decision: RouteDecision, settings: Settings) -> dict[str, Any]:
    primary = _provider_signature(decision.route, settings)
    escalated = escalation_route(decision.route)
    return {
        "route": decision.route,
        "task_type": decision.task_type,
        "rules_version": decision.rule_version,
        "endpoint": primary["endpoint"],
        "model": primary["model"],
        "api_version": primary["api_version"],
        "escalation": stable_hash(_provider_signature(escalated, settings)) if escalated else None,
        "adapter_versions": {
            "paddle": PaddleAIStudioJobsV2Adapter.adapter_version,
            "mineru": MinerUCloudV4Adapter.adapter_version,
        },
    }


def _persist_page_render(
    asset: PageAsset, assets_dir: Path, *, is_ocr_page: bool
) -> dict[str, Any]:
    """Keep the exact page image used for OCR / overlays under document assets."""

    payload = asset.image_path.read_bytes()
    filename = f"page-{asset.page_number:04d}.png"
    atomic_write(assets_dir / filename, payload)
    relative_path = f"assets/{filename}"
    return {
        "asset_id": relative_path,
        "type": "ocr_input_image" if is_ocr_page else "source_page_render",
        "path": relative_path,
        "sha256": sha256_bytes(payload),
        "page_number": asset.page_number,
        "width": asset.pixel_width,
        "height": asset.pixel_height,
        "render_dpi": asset.render_dpi,
    }


def _stored_asset_is_valid(target: Path, asset: dict[str, Any]) -> bool:
    relative_path = asset.get("path")
    if not relative_path:
        return False
    relative = Path(str(relative_path))
    if relative.is_absolute() or ".." in relative.parts:
        return False
    path = target / relative
    try:
        resolved_path = path.resolve(strict=True)
        resolved_path.relative_to(target.resolve())
    except (OSError, ValueError):
        return False
    return resolved_path.is_file() and (
        not asset.get("sha256") or sha256_file(resolved_path) == asset["sha256"]
    )


def _provider_signature(route: str | None, settings: Settings) -> dict[str, str | None]:
    provider_config: dict[str, str | None] = {"route": route, "endpoint": None, "model": None, "api_version": None}
    if route == "paddle_text_ocr":
        provider_config.update(
            endpoint=settings.paddle_job_url,
            model=settings.paddle_text_model,
            api_version="api/v2",
        )
    elif route == "paddle_structure":
        provider_config.update(
            endpoint=settings.paddle_job_url,
            model=settings.paddle_structure_model,
            api_version="api/v2",
        )
    elif route == "mineru_vlm":
        provider_config.update(
            endpoint=settings.mineru_endpoint,
            model=settings.mineru_mode,
            api_version="api/v4",
        )
    elif route in {"native_pdf", "pdfplumber"}:
        provider_config.update(model="pymupdf/pdfplumber", api_version=__version__)
    return provider_config


def _failed_attempt(
    provider: str,
    task_type: str,
    asset: PageAsset,
    started: str,
    wall_start: float,
    code: str,
    *,
    raw_payload_asset_id: str | None = None,
    raw_payload_sha256: str | None = None,
    raw_payload_bytes: int | None = None,
) -> dict[str, Any]:
    return {
        "provider": provider,
        "model_sku": None,
        "model_version": None,
        "api_version": None,
        "task_type": task_type,
        "started_at": started,
        "completed_at": timestamp(),
        "duration_ms": int((time.monotonic() - wall_start) * 1000),
        "usage": None,
        "cost": None,
        "status": "failed",
        "error_code": code,
        "input_sha256": asset.image_sha256,
        "response_sha256": None,
        "raw_payload_asset_id": raw_payload_asset_id,
        "raw_payload_sha256": raw_payload_sha256,
        "raw_payload_bytes": raw_payload_bytes,
    }


def _adapter_versions(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[tuple[str, str | None, str | None], dict[str, Any]] = {}
    for page in pages:
        for attempt in page.get("processing_attempts", []):
            adapter = attempt.get("adapter")
            if not isinstance(adapter, dict) or not adapter.get("adapter_name"):
                continue
            key = (
                str(adapter["adapter_name"]),
                adapter.get("adapter_version"),
                attempt.get("provider"),
            )
            if key in seen:
                continue
            seen[key] = {
                "adapter_name": adapter["adapter_name"],
                "adapter_version": adapter.get("adapter_version"),
                "provider": attempt.get("provider"),
                "provider_stage": adapter.get("provider_stage"),
                "api_version": adapter.get("api_version"),
            }
    return [seen[key] for key in sorted(seen)]


def _write_artifacts(
    root: Path,
    document: dict[str, Any],
    ingested: IngestedDocument,
    settings: Settings,
    *,
    artifact_state: str,
    checkpoint: bool = False,
    prefix: str = "",
) -> dict[str, Any]:
    public_document = {key: value for key, value in document.items() if not key.startswith("_")}
    document_name = f"{prefix}document.json"
    markdown_name = f"{prefix}document.md"
    manifest_name = f"{prefix}manifest.json"
    json_bytes = (json.dumps(public_document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    markdown_bytes = render_markdown(public_document).encode("utf-8")
    atomic_write(root / document_name, json_bytes)
    atomic_write(root / markdown_name, markdown_bytes)
    manifest: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "schema_version": public_document.get("schema_version"),
        "document_id": public_document["document"]["document_id"],
        "artifact_state": artifact_state,
        "checkpoint": checkpoint,
        "source_name": ingested.path.name,
        "source_sha256": ingested.source_sha256,
        "source_size_bytes": ingested.path.stat().st_size,
        "source_mime_type": ingested.source_mime_type,
        "source_type": ingested.source_type,
        "source_metadata": ingested.source_metadata,
        "page_count": len(ingested.pages),
        "configuration": {
            "render_dpi": settings.render_dpi,
            "max_provider_attempts": settings.max_provider_retries,
            "retry_backoff_seconds": settings.retry_backoff_seconds,
            "min_request_interval_seconds": settings.min_request_interval_seconds,
            "max_provider_concurrency": settings.max_provider_concurrency,
            "provider_ip_allowlist": [
                str(network) for network in settings.allowed_provider_ip_networks
            ],
            "routing_rules_version": ROUTING_RULES_VERSION,
            "preflight_feature_version": FEATURE_VERSION,
            "providers": {
                "paddleocr": {
                    "job_url": settings.paddle_job_url,
                    "text_model": settings.paddle_text_model,
                    "structure_model": settings.paddle_structure_model,
                    "vl_model": settings.paddle_vl_model,
                    "credential_configured": bool(settings.paddle_access_token),
                },
                "mineru": {
                    "endpoint": settings.mineru_endpoint,
                    "mode": settings.mineru_mode,
                    "credential_configured": bool(settings.mineru_api_key),
                },
            },
        },
        "started_at": public_document["document"].get("created_at"),
        "completed_at": public_document["document"].get("completed_at"),
        "document_status": public_document["document"]["status"],
        "adapters": _adapter_versions(public_document.get("pages", [])),
        "artifacts": {
            document_name: sha256_bytes(json_bytes),
            markdown_name: sha256_bytes(markdown_bytes),
            "assets": [
                {"path": asset["path"], "sha256": asset.get("sha256")}
                for asset in public_document.get("assets", [])
            ],
        },
    }
    if artifact_state in {ARTIFACT_STATE_VALIDATED, ARTIFACT_STATE_PUBLISHED}:
        manifest["validated_at"] = timestamp()
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(root / manifest_name, manifest_bytes)
    return manifest


def _manifest_artifact_state(root: Path) -> str | None:
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    state = manifest.get("artifact_state") if isinstance(manifest, dict) else None
    return state if isinstance(state, str) else None


def _finalize_validated_target(target: Path, previous: Path | None) -> None:
    """Mark a fully validated target directory as published after recovery."""

    problems: list[str] = []
    try:
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        manifest = None
        problems.append(f"manifest is missing or unreadable ({type(exc).__name__})")
    if manifest is not None:
        problems.extend(
            verify_manifest_artifacts(
                target, manifest, expected_state=ARTIFACT_STATE_VALIDATED
            )
        )
    try:
        document = json.loads((target / "document.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        document = None
        problems.append(f"document.json is missing or unreadable ({type(exc).__name__})")
    if document is not None:
        problems.extend(
            verify_asset_consistency(target, document.get("assets", []))
        )
    if problems:
        if previous is not None and previous.exists():
            shutil.rmtree(target, ignore_errors=True)
            previous.rename(target)
        raise ValueError(
            "Interrupted publish recovery failed validation: " + "; ".join(problems)
        )
    _mark_published(target)
    if previous is not None and previous.exists():
        shutil.rmtree(previous, ignore_errors=True)


def _mark_published(target: Path) -> None:
    manifest_path = target / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["artifact_state"] = ARTIFACT_STATE_PUBLISHED
    manifest["published_at"] = timestamp()
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(manifest_path, manifest_bytes)


def _recover_interrupted_publish(target: Path, staging: Path, previous: Path) -> None:
    """Finish or roll back a two-step directory swap interrupted between renames.

    Publication is a recoverable single-process publish, not a single atomic
    directory exchange; this recovery runs at the start of the next document
    run to finish or roll back an interrupted swap.
    """

    if previous.exists():
        if not target.exists():
            previous.rename(target)
        elif _manifest_artifact_state(target) == ARTIFACT_STATE_VALIDATED:
            _finalize_validated_target(target, previous)
        else:
            shutil.rmtree(previous, ignore_errors=True)
    if target.exists() and _manifest_artifact_state(target) == ARTIFACT_STATE_VALIDATED:
        _finalize_validated_target(target, None)


def _publish_staging(staging: Path, target: Path, previous: Path) -> None:
    """Promote a validated staging directory with a recoverable two-step publish.

    The validated candidate is moved into place with two directory renames
    (``target -> previous`` then ``staging -> target``).  This is a
    **recoverable publish**, not a single atomic directory exchange: while the
    two renames are in flight the formal target directory may be temporarily
    absent, and a crash between them is repaired by
    :func:`_recover_interrupted_publish` on the next run.  The design assumes a
    single-process CLI with no concurrent readers of the output directory; if
    concurrent reads are ever required, a versioned-directory plus atomic
    pointer-switch scheme would be needed instead.
    """

    if previous.exists():
        shutil.rmtree(previous, ignore_errors=True)
    moved_old_target = False
    if target.exists():
        target.rename(previous)
        moved_old_target = True
    try:
        _install_staging_directory(staging, target)
    except Exception:
        if moved_old_target and previous.exists() and not target.exists():
            previous.rename(target)
        raise
    _mark_published(target)
    if previous.exists():
        shutil.rmtree(previous, ignore_errors=True)


def _install_staging_directory(staging: Path, target: Path) -> None:
    staging.rename(target)


def _remove_candidate_artifacts(root: Path) -> None:
    for name in ("document.json", "document.md", "manifest.json"):
        (root / name).unlink(missing_ok=True)


def _archive_stale_checkpoint(output_root: Path, document_id: str, staging: Path) -> None:
    archive_root = output_root / ".checkpoints"
    archive_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    staging.rename(archive_root / f"{document_id}-{time.time_ns()}")


def _seed_staging_from_target(source_root: Path, staging: Path) -> None:
    staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    for directory_name in ("assets", "provider"):
        source_dir = source_root / directory_name
        if source_dir.is_dir() and not source_dir.is_symlink():
            _copy_directory_tree(source_dir, staging / directory_name)


def _copy_directory_tree(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    for entry in sorted(source.iterdir()):
        if entry.is_symlink():
            continue
        destination_entry = destination / entry.name
        if entry.is_dir():
            _copy_directory_tree(entry, destination_entry)
        elif entry.is_file():
            destination_entry.write_bytes(entry.read_bytes())
            destination_entry.chmod(0o600)


def _unprocessed_page_stubs(remaining: list[PageAsset]) -> list[dict[str, Any]]:
    return [
        {
            "page_number": asset.page_number,
            "page_width": asset.page_width,
            "page_height": asset.page_height,
            "rotation": asset.rotation,
            "coordinate_system": "top_left_pdf_point",
            "source_type": asset.source_type,
            "route": "unassigned",
            "status": "skipped",
            "blocks": [],
            "quality": {
                "text_completeness_status": "not_applicable",
                "structure_status": "not_applicable",
                "reading_order_status": "not_applicable",
                "table_status": "not_applicable",
                "needs_review": True,
                "warnings": ["Page has not been processed yet; checkpoint only"],
            },
            "processing_attempts": [],
        }
        for asset in remaining
    ]


def _unprocessed_fingerprint_stubs(remaining: list[PageAsset]) -> list[dict[str, Any]]:
    return [
        {
            "page_number": asset.page_number,
            "input_sha256": stable_hash(
                {"source_page_sha256": asset.image_sha256, "preflight_feature_version": FEATURE_VERSION}
            ),
            "page_image_sha256": asset.image_sha256,
            "render": asset.transform,
        }
        for asset in remaining
    ]
