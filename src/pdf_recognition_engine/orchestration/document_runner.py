"""Document-level orchestration: ingestion, resume, checkpointing, publication."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import __version__
from ..adapters.mineru_v4 import MinerUCloudV4Adapter
from ..adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from ..config import Settings
from ..ingestion import PageAsset, ingest_file
from ..models import normalize_page_relations
from ..output import build_document_json, page_quality, timestamp
from ..output.publisher import write_artifacts
from ..preflight import FEATURE_VERSION
from ..providers.base import DocumentProvider
from ..providers.factory import build_providers
from ..quality import evaluate_page_quality
from ..routing import (
    RouteDecision,
    RoutePlan,
    build_forced_route_plan,
    build_route_plan,
    plan_route,
)
from ..utils import atomic_write, sha256_bytes, sha256_file, stable_hash
from ..validation import validate_document
from .page_processor import process_page


def run_document(
    path: str | Path,
    output_dir: str | Path,
    *,
    settings: Settings | None = None,
    password: str | None = None,
    providers: Mapping[str, DocumentProvider] | None = None,
    resume: bool = False,
    schema_path: str | Path | None = None,
    route_override: str | None = None,
) -> dict[str, Any]:
    """Process one file and write JSON, Markdown, and manifest artifacts.

    ``route_override`` restricts a run to one engine (benchmark comparison
    modes).  It disables fallback escalation and native-text merging.
    """

    from .. import engine as engine_module

    config = settings or Settings.from_env()
    source_path = Path(path).expanduser().resolve()
    provider_map = dict(providers) if providers is not None else build_providers(config)
    config.cache_dir.mkdir(parents=True, exist_ok=True)
    started = timestamp()
    with tempfile.TemporaryDirectory(prefix="pdf-engine-", dir=config.cache_dir) as work_name:
        work_dir = Path(work_name)
        ingested = ingest_file(source_path, work_dir, config.render_dpi, password)
        document_id = f"doc_{ingested.source_sha256[:20]}"
        target = Path(output_dir) / document_id
        target.mkdir(parents=True, exist_ok=True, mode=0o700)

        old_pages: dict[int, dict[str, Any]] = {}
        old_fingerprints: dict[int, str] = {}
        all_assets: dict[str, dict[str, Any]] = {}
        existing_document_path = target / "document.json"
        if resume and existing_document_path.exists():
            try:
                previous = json.loads(existing_document_path.read_text(encoding="utf-8"))
                if previous.get("document", {}).get("source_sha256") == ingested.source_sha256:
                    stored_assets = previous.get("assets", [])
                    assets_valid = all(_stored_asset_is_valid(target, item) for item in stored_assets)
                    if assets_valid:
                        old_pages = {page["page_number"]: page for page in previous.get("pages", [])}
                        all_assets = {
                            item["path"]: item
                            for item in stored_assets
                            if item.get("path")
                        }
                        old_fingerprints = {
                            int(item["page_number"]): item["input_sha256"]
                            for item in previous.get("processing", {}).get("pages", [])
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
                    features = engine_module.analyze_pdf_page(pdf_document.load_page(page_asset.page_number - 1))
                    if features["source_type"] == "scanned_pdf":
                        raster_features = engine_module.analyze_image_page(
                            page_asset.pixel_width,
                            page_asset.pixel_height,
                            page_asset.image_path,
                            source_type="scanned_pdf",
                        )
                        features = engine_module.merge_scanned_pdf_features(features, raster_features)
                else:
                    features = engine_module.analyze_image_page(
                        page_asset.pixel_width,
                        page_asset.pixel_height,
                        page_asset.image_path,
                    )
                page_asset.preflight = features
                page_asset.source_type = features["source_type"]
                if route_override:
                    task_type = {
                        "native_pdf": "native_text_and_structure",
                        "paddle_text_ocr": "text_ocr",
                        "paddle_structure": "document_structure",
                        "mineru_vlm": "document_structure",
                    }.get(route_override, "document_structure")
                    decision = RouteDecision(
                        route_override,
                        task_type,
                        f"Benchmark forced single-engine mode: {route_override}",
                        (route_override,),
                        features.get("layout_complexity_score"),
                    )
                    plan = build_forced_route_plan(route_override, task_type, reason=decision.reason)
                else:
                    decision, plan = plan_route(features, page_asset.source_type)
                page_fingerprint = stable_hash(
                    {
                        "source_page_sha256": page_asset.image_sha256,
                        "preflight_feature_version": features["feature_version"],
                        "engine_version": __version__,
                        "route_signature": _route_signature(decision, plan, config),
                    }
                )
                page_render_asset = _persist_page_render(
                    page_asset,
                    target / "assets",
                    is_ocr_page=decision.route != "native_pdf",
                )
                all_assets[page_render_asset["path"]] = page_render_asset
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
                    plan = build_route_plan(decision, features)
                else:
                    page_record = process_page(
                        page_asset,
                        decision,
                        plan,
                        source_path,
                        password,
                        provider_map,
                        config,
                        page_index=page_asset.page_number - 1,
                        assets_dir=target / "assets",
                        page_render_asset_id=page_render_asset["asset_id"],
                        base_assets=list(all_assets.values()),
                        allow_native_merge=route_override is None,
                    )
                for asset in page_record.pop("assets", []):
                    all_assets[asset["path"]] = asset
                # The provider index is the process level registry of raw
                # payloads: it keeps evidence of failed and superseded
                # attempts that never reached the final provider result.
                for asset in engine_module.load_provider_index(target):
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
                if page_render_asset["type"] == "ocr_input_image":
                    page_record["ocr_input_asset_id"] = page_render_asset["asset_id"]
                    page_record["source_transform_status"] = "identity"
                else:
                    page_record.pop("ocr_input_asset_id", None)
                    page_record["source_transform_status"] = "not_applicable"
                normalize_page_relations(page_record)
                page_record["route_plan"] = plan.as_dict()
                page_record["quality"] = page_quality(features, page_record.get("blocks", []), page_record.get("warnings", []))
                report_dict = page_record.get("quality_report")
                if not isinstance(report_dict, dict):
                    quality_report = evaluate_page_quality(
                        page_record,
                        features,
                        assets=list(all_assets.values()),
                        fallback_available=False,
                        budget_remaining=0,
                    )
                    report_dict = quality_report.to_dict()
                    page_record["quality_report"] = report_dict
                page_record["quality"]["quality_overall_status"] = report_dict.get("overall_status")
                page_record["quality"]["recommended_action"] = report_dict.get("recommended_action")
                page_record["quality"]["quality_policy_version"] = report_dict.get("quality_policy_version")
                # The V1.2 quality report is authoritative for the review decision:
                # a page whose final recommended_action is "accept" must not stay
                # flagged for human review because of a legacy heuristic warning
                # (e.g. a pre-escalation PaddleOCR warning left on the draft).
                page_record["quality"]["needs_review"] = report_dict.get("recommended_action") != "accept"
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
                        "route_plan": plan.as_dict(),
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
                # Write a checkpoint after every input page; failed pages remain explicit.
                write_artifacts(target, document_json, ingested, config)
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
            raise ValueError("Canonical document failed JSON Schema validation: " + "; ".join(schema_errors))
        asset_problems = engine_module.verify_asset_consistency(target, final_document.get("assets", []))
        if asset_problems:
            raise ValueError(
                "Asset consistency check failed: " + "; ".join(asset_problems)
            )
        write_artifacts(target, final_document, ingested, config)
        return final_document




def _route_signature(decision: RouteDecision, plan: RoutePlan, settings: Settings) -> dict[str, Any]:
    primary = _provider_signature(decision.route, settings)
    return {
        "route": decision.route,
        "task_type": decision.task_type,
        "rules_version": decision.rule_version,
        "endpoint": primary["endpoint"],
        "model": primary["model"],
        "api_version": primary["api_version"],
        "fallbacks": [
            {"route": name, "signature": _provider_signature(name, settings)}
            for name in plan.fallbacks
        ],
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
            "regions": [],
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

