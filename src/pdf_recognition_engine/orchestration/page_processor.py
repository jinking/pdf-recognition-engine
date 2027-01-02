"""Page-level recognition: provider calls, merge and quality attachment."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..config import Settings
from ..ingestion import PageAsset
from ..models import normalize_page_relations
from ..native_pdf import extract_native_page
from ..output import timestamp
from ..providers.base import DocumentProvider, PageInput, ProviderError, ProviderResult
from ..quality import evaluate_page_quality
from ..quality.policy import required_capabilities_for_report
from ..routing import (
    FAILURE_INVALID_RESULT,
    FAILURE_QUALITY,
    FAILURE_TRANSPORT,
    RouteDecision,
    RoutePlan,
    classify_provider_exception,
    count_failure,
    escalation_task_type,
    new_routing_trace,
    next_escalation_candidate,
    record_escalation,
    result_failure_type,
)
from ..utils import stable_hash
from .arbitration import arbitrate_page_results

logger = logging.getLogger("pdf_recognition_engine")


def process_page(
    asset: PageAsset,
    decision: RouteDecision,
    plan: RoutePlan,
    source_path: Path,
    password: str | None,
    providers: Mapping[str, DocumentProvider],
    settings: Settings,
    page_index: int,
    assets_dir: Path,
    page_render_asset_id: str | None = None,
    base_assets: list[dict[str, Any]] | None = None,
    allow_native_merge: bool = True,
) -> dict[str, Any]:
    features = dict(asset.preflight or {})
    base_asset_list = list(base_assets or [])
    trace = new_routing_trace(plan)
    attempts: list[dict[str, Any]] = []
    warnings: list[str] = []
    collected_assets: list[dict[str, Any]] = []
    native_fallback: tuple[list[dict[str, Any]], list[str]] | None = None
    native_attempt: dict[str, Any] | None = None
    best_success: tuple[dict[str, Any], Any] | None = None
    provider_route: str | None = None
    task_type = decision.task_type

    if decision.route == "native_pdf":
        blocks, native_warnings = extract_native_page(source_path, page_index, password)
        native_attempt = _native_attempt(asset, (blocks, native_warnings))
        attempts.append(native_attempt)
        trace["attempted_routes"].append("native_pdf")
        warnings.extend(native_warnings)
        if blocks:
            native_fallback = (blocks, native_warnings)
        record = _build_draft_record(
            asset,
            "native_pdf",
            "completed" if blocks else "partial",
            blocks,
            [],
            warnings,
            attempts,
            collected_assets,
            page_render_asset_id,
        )
        report, candidate = _evaluate_with_capability_routing(
            record, features, base_asset_list + collected_assets, plan, trace, providers
        )
        if report.recommended_action == "escalate" and candidate:
            failure_type = (
                FAILURE_QUALITY
                if report.overall_status in {"fail", "warning"}
                else FAILURE_INVALID_RESULT
            )
            count_failure(trace, failure_type)
            record_escalation(
                trace,
                source="native_pdf",
                target=candidate,
                failure_type=failure_type,
                reasons=report.decision_reasons,
                hard_failures=report.hard_failures,
                warnings=report.warnings,
            )
            provider_route = candidate
            task_type = escalation_task_type(candidate)
        else:
            return _attach_quality(record, report, trace)
    else:
        if allow_native_merge and features.get("native_text_passes"):
            native_fallback = extract_native_page(source_path, page_index, password)
            native_attempt = _native_attempt(asset, native_fallback)
        provider_route = decision.route

    while provider_route is not None:
        trace["attempted_routes"].append(provider_route)
        attempt_start = len(attempts)
        result = _call_provider(
            provider_route,
            task_type,
            asset,
            providers,
            settings,
            attempts,
            assets_dir,
            page_render_asset_id,
        )
        for attempt in attempts[attempt_start:]:
            failure = attempt.get("failure_type")
            if failure == FAILURE_TRANSPORT:
                trace["transport_retry_count"] += 1
                count_failure(trace, failure)
            elif failure:
                count_failure(trace, failure)
        if result is not None:
            collected_assets.extend(result.assets)
            warnings.extend(result.warnings)
            failure_type = result_failure_type(result)
            if failure_type is None:
                blocks = result.blocks
                route = provider_route
                if native_fallback and native_fallback[0]:
                    blocks = _merge_native_and_provider_blocks(native_fallback[0], result.blocks)
                    route = "mixed"
                    if native_attempt is not None and native_attempt not in attempts:
                        attempts.insert(0, native_attempt)
                    warnings.append(
                        "Passing native text was preserved and merged with provider structure"
                    )
                record = _build_draft_record(
                    asset,
                    route,
                    "completed",
                    blocks,
                    list(result.regions),
                    warnings,
                    attempts,
                    collected_assets,
                    page_render_asset_id,
                )
                report, candidate = _evaluate_with_capability_routing(
                    record, features, base_asset_list + collected_assets, plan, trace, providers
                )
                success_attempt = attempts[-1]
                success_attempt["quality_action"] = report.recommended_action
                success_attempt["quality_overall_status"] = report.overall_status
                if report.overall_status in {"fail", "warning"}:
                    success_attempt["failure_type"] = FAILURE_QUALITY
                    count_failure(trace, FAILURE_QUALITY)

                if best_success is not None:
                    primary_record, primary_report = best_success
                    arbitration = arbitrate_page_results(
                        primary_record, record, primary_report, report
                    )
                    trace["decision_reasons"].append(arbitration.reason)
                    if arbitration.adopted:
                        final_record = arbitration.record
                    else:
                        final_record = primary_record
                        final_record["warnings"] = list(dict.fromkeys([
                            *(final_record.get("warnings") or []),
                            arbitration.reason,
                        ]))
                    final_record["processing_attempts"] = attempts
                    final_record["assets"] = collected_assets
                    final_report = _evaluate_record(
                        final_record,
                        features,
                        base_asset_list + collected_assets,
                        plan,
                        trace,
                        fallback_available=False,
                    )
                    return _attach_quality(final_record, final_report, trace)

                best_success = (record, report)
                if report.recommended_action == "escalate" and candidate:
                    record_escalation(
                        trace,
                        source=provider_route,
                        target=candidate,
                        failure_type=FAILURE_QUALITY,
                        reasons=report.decision_reasons,
                        hard_failures=report.hard_failures,
                        warnings=report.warnings,
                    )
                    task_type = escalation_task_type(candidate)
                    provider_route = candidate
                    continue
                return _attach_quality(record, report, trace)
            warnings.append("Provider returned no usable blocks")
        candidate = next_escalation_candidate(plan, trace["attempted_routes"], providers)
        if candidate:
            tail = attempts[attempt_start:]
            if any(item.get("failure_type") == FAILURE_INVALID_RESULT for item in tail):
                failure_type = FAILURE_INVALID_RESULT
            else:
                failure_type = FAILURE_TRANSPORT
                if not tail:
                    count_failure(trace, failure_type)
            record_escalation(
                trace,
                source=provider_route,
                target=candidate,
                failure_type=failure_type,
            )
            task_type = escalation_task_type(candidate)
            provider_route = candidate
            continue
        break

    if best_success is not None:
        record, _ = best_success
        report = _evaluate_record(
            record,
            features,
            base_asset_list + collected_assets,
            plan,
            trace,
            fallback_available=False,
        )
        return _attach_quality(record, report, trace)

    if native_fallback and native_fallback[0]:
        native_blocks, native_warnings = native_fallback
        if native_attempt is not None and native_attempt not in attempts:
            attempts.insert(0, native_attempt)
        warnings.extend(native_warnings)
        warnings.append(
            "Complex-layout provider did not complete; retained native PDF text as a partial fallback"
        )
        record = _build_draft_record(
            asset,
            "native_pdf",
            "partial",
            native_blocks,
            [],
            warnings,
            attempts,
            collected_assets,
            page_render_asset_id,
        )
        report = _evaluate_record(
            record,
            features,
            base_asset_list + collected_assets,
            plan,
            trace,
            fallback_available=False,
        )
        return _attach_quality(record, report, trace)

    if "native_pdf" in trace["attempted_routes"]:
        record = _build_draft_record(
            asset,
            "native_pdf",
            "partial",
            [],
            [],
            warnings,
            attempts,
            collected_assets,
            page_render_asset_id,
        )
    else:
        record = _build_draft_record(
            asset,
            decision.route,
            "failed",
            [],
            [],
            list(dict.fromkeys(warnings or ["No configured provider completed this page"])),
            attempts,
            collected_assets,
            page_render_asset_id,
        )
    report = _evaluate_record(
        record,
        features,
        base_asset_list + collected_assets,
        plan,
        trace,
        fallback_available=False,
    )
    return _attach_quality(record, report, trace)


def _build_draft_record(
    asset: PageAsset,
    route: str,
    status: str,
    blocks: list[dict[str, Any]],
    regions: list[dict[str, Any]],
    warnings: list[str],
    attempts: list[dict[str, Any]],
    collected_assets: list[dict[str, Any]],
    page_render_asset_id: str | None,
) -> dict[str, Any]:
    record = {
        "page_number": asset.page_number,
        "page_width": asset.page_width,
        "page_height": asset.page_height,
        "rotation": asset.rotation,
        "coordinate_system": "top_left_pdf_point",
        "source_type": asset.source_type,
        "route": route,
        "status": status,
        "blocks": blocks,
        "regions": list(regions),
        "warnings": list(dict.fromkeys(warnings)),
        "processing_attempts": attempts,
        "assets": collected_assets,
        "source_page_asset_id": page_render_asset_id,
        "render_dpi": asset.render_dpi,
    }
    normalize_page_relations(record)
    return record


def _evaluate_with_capability_routing(
    record: dict[str, Any],
    features: dict[str, Any],
    assets: list[dict[str, Any]],
    plan: RoutePlan,
    trace: dict[str, Any],
    providers: Mapping[str, DocumentProvider],
) -> tuple[Any, str | None]:
    """Evaluate first, then select only a fallback with matching capabilities."""
    preliminary = _evaluate_record(
        record, features, assets, plan, trace, fallback_available=False
    )
    required = required_capabilities_for_report(preliminary)
    candidate = (
        next_escalation_candidate(
            plan,
            trace["attempted_routes"],
            providers,
            required_capabilities=required,
        )
        if required
        else None
    )
    report = _evaluate_record(
        record, features, assets, plan, trace, fallback_available=candidate is not None
    )
    return report, candidate


def _evaluate_record(
    record: dict[str, Any],
    features: dict[str, Any],
    assets: list[dict[str, Any]],
    plan: RoutePlan,
    trace: dict[str, Any],
    *,
    fallback_available: bool,
) -> Any:
    attempted = len(trace.get("attempted_routes", []))
    return evaluate_page_quality(
        record,
        features,
        assets=assets,
        fallback_available=fallback_available,
        budget_remaining=max(0, plan.max_attempts - attempted),
    )


def _attach_quality(record: dict[str, Any], report: Any, trace: dict[str, Any]) -> dict[str, Any]:
    report_dict = report.to_dict()
    record["quality_report"] = report_dict
    trace["final_action"] = report.recommended_action
    trace["final_overall_status"] = report.overall_status
    trace["final_hard_failures"] = list(report.hard_failures)
    trace["final_warnings"] = list(report.warnings)
    trace["decision_reasons"] = list(dict.fromkeys([
        *(trace.get("decision_reasons") or []),
        *report.decision_reasons,
    ]))
    record["routing_trace"] = trace
    return record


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
        "failure_type": None if blocks else FAILURE_INVALID_RESULT,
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
                "failure_type": FAILURE_TRANSPORT,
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
                "failure_type": (
                    FAILURE_INVALID_RESULT
                    if result.status != "success" or not result.blocks
                    else None
                ),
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
                    failure_type=classify_provider_exception(exc.code, exc.retryable),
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
                    failure_type=FAILURE_INVALID_RESULT,
                )
            )
            logger.error("Provider adapter raised an unexpected error: provider=%s code=%s", provider_name, type(exc).__name__)
            return None
    return None


def _failed_attempt(
    provider: str,
    task_type: str,
    asset: PageAsset,
    started: str,
    wall_start: float,
    code: str,
    *,
    failure_type: str = FAILURE_TRANSPORT,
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
        "failure_type": failure_type,
        "input_sha256": asset.image_sha256,
        "response_sha256": None,
        "raw_payload_asset_id": raw_payload_asset_id,
        "raw_payload_sha256": raw_payload_sha256,
        "raw_payload_bytes": raw_payload_bytes,
    }

