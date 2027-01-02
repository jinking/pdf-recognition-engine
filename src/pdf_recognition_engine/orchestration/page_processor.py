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
from ..quality import escalation_requirements, evaluate_page_quality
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
    provider_capabilities,
    record_escalation,
    result_failure_type,
    select_capable_candidate,
)
from ..utils import stable_hash
from .result_arbitrator import arbitrate_page, deficient_dimensions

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
    provider_route: str | None = None
    task_type = decision.task_type
    primary_record: tuple[dict[str, Any], Any, str] | None = None

    def evaluate(record: dict[str, Any]) -> Any:
        attempted = set(trace.get("attempted_routes", []))
        planned = [
            name
            for name in plan.fallbacks
            if name in providers and name not in attempted
        ]
        budget = max(0, plan.max_attempts - len(trace.get("attempted_routes", [])))
        return evaluate_page_quality(
            record,
            features,
            assets=base_asset_list + collected_assets,
            fallback_available=bool(planned),
            budget_remaining=budget,
            planned_fallbacks=planned,
            provider_capabilities={name: provider_capabilities(name) for name in planned},
        )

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
        record["task_type"] = "native_text_and_structure"
        report = evaluate(record)
        record["quality_report"] = report.to_dict()
        if report.recommended_action == "escalate":
            candidate, checks, check_reason = select_capable_candidate(
                plan,
                trace["attempted_routes"],
                providers,
                report.required_capabilities,
            )
            if candidate:
                _record_quality_escalation(
                    trace,
                    source="native_pdf",
                    target=candidate,
                    report=report,
                    checks=checks,
                    decision="escalate",
                    decision_reason="capability_match",
                )
                count_failure(trace, _quality_failure_class(report))
                primary_record = (record, report, "native_pdf")
                provider_route = candidate
                task_type = escalation_task_type(candidate)
            else:
                _record_capability_gap(
                    trace,
                    source="native_pdf",
                    report=report,
                    checks=checks,
                    decision_reason=_capability_gap_reason(check_reason, checks),
                )
                return _attach_quality(record, report, trace)
        else:
            if report.required_capabilities and report.recommended_action in {"review", "partial"}:
                _, checks, gap_reason = _inspect_capability_gap(
                    plan, trace, providers, report.required_capabilities
                )
                _record_capability_gap(
                    trace,
                    source="native_pdf",
                    report=report,
                    checks=checks,
                    decision_reason=_capability_gap_reason(gap_reason, checks),
                )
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
                if native_fallback and native_fallback[0] and primary_record is None:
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
                record["task_type"] = task_type
                report = evaluate(record)
                record["quality_report"] = report.to_dict()
                success_attempt = attempts[-1]
                success_attempt["quality_action"] = report.recommended_action
                success_attempt["quality_overall_status"] = report.overall_status
                if report.overall_status in {"fail", "warning"}:
                    success_attempt["failure_type"] = FAILURE_QUALITY
                    count_failure(trace, FAILURE_QUALITY)
                if primary_record is None:
                    if report.recommended_action == "escalate":
                        candidate, checks, check_reason = select_capable_candidate(
                            plan,
                            trace["attempted_routes"],
                            providers,
                            report.required_capabilities,
                        )
                        if candidate:
                            _record_quality_escalation(
                                trace,
                                source=provider_route,
                                target=candidate,
                                report=report,
                                checks=checks,
                                decision="escalate",
                                decision_reason="capability_match",
                            )
                            primary_record = (record, report, provider_route)
                            task_type = escalation_task_type(candidate)
                            provider_route = candidate
                            continue
                        _record_capability_gap(
                            trace,
                            source=provider_route,
                            report=report,
                            checks=checks,
                            decision_reason=_capability_gap_reason(check_reason, checks),
                        )
                        return _attach_quality(record, report, trace)
                    if (
                        report.required_capabilities
                        and report.recommended_action in {"review", "partial"}
                    ):
                        _, checks, gap_reason = _inspect_capability_gap(
                            plan, trace, providers, report.required_capabilities
                        )
                        _record_capability_gap(
                            trace,
                            source=provider_route,
                            report=report,
                            checks=checks,
                            decision_reason=_capability_gap_reason(gap_reason, checks),
                        )
                    return _attach_quality(record, report, trace)
                # A usable primary result already exists: arbitrate the
                # fallback result per dimension instead of replacing the page.
                return _arbitrate_and_finish(
                    asset=asset,
                    primary=primary_record,
                    candidate=(record, report, provider_route),
                    warnings=warnings,
                    attempts=attempts,
                    collected_assets=collected_assets,
                    page_render_asset_id=page_render_asset_id,
                    trace=trace,
                    evaluate=evaluate,
                )
            warnings.append("Provider returned no usable blocks")
        candidate, checks, check_reason = select_capable_candidate(
            plan,
            trace["attempted_routes"],
            providers,
            ("text_recognition",),
        )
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
                required_capability="text_recognition",
                target_capability=True,
                decision="escalate",
                decision_reason="page_content_not_usable_require_text_recognition",
                content_failure_type=None,
            )
            task_type = escalation_task_type(candidate)
            provider_route = candidate
            continue
        if check_reason == "no_capable_fallback":
            record_escalation(
                trace,
                source=provider_route,
                target=None,
                failure_type=FAILURE_TRANSPORT,
                required_capability="text_recognition",
                target_capability=False,
                decision="review",
                decision_reason=_capability_gap_reason(check_reason, checks),
            )
        break

    if primary_record is not None:
        # The primary result stayed usable while the attempted fallback failed
        # or returned no usable blocks: keep the primary result and mark the
        # targeted dimensions unresolved for human review.
        record, _primary_report, _primary_route = primary_record
        targets = deficient_dimensions(record)
        outcome = arbitrate_page(
            record,
            None,
            target_dimensions=targets,
            target_capability={dimension: False for dimension in targets},
            page_width=asset.page_width,
            page_height=asset.page_height,
            no_candidate_reason="fallback_provider_failed_or_no_usable_result",
        )
        record["candidate_results"] = outcome["candidate_results"]
        record["arbitration_decisions"] = outcome["arbitration_decisions"]
        record["preserved_dimensions"] = outcome["preserved_dimensions"]
        record["replaced_dimensions"] = outcome["replaced_dimensions"]
        record["unresolved_dimensions"] = outcome["unresolved_dimensions"]
        record["selected_result"] = outcome["selected_result"]
        trace["arbitration_outcome"] = {
            "primary": _primary_route,
            "fallback": None,
            "replaced_dimensions": [],
            "preserved_dimensions": list(outcome["preserved_dimensions"]),
            "unresolved_dimensions": list(outcome["unresolved_dimensions"]),
        }
        report = evaluate(record)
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
        report = evaluate(record)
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
    report = evaluate(record)
    return _attach_quality(record, report, trace)


def _quality_failure_class(report: Any) -> str:
    return FAILURE_QUALITY if report.overall_status in {"fail", "warning"} else FAILURE_INVALID_RESULT


def _requirement_summary(report: Any) -> tuple[str | None, str | None]:
    requirements = escalation_requirements(report.dimensions)
    if not requirements:
        return None, None
    content_failure_type = requirements[0]["failure_type"]
    required = ",".join(sorted(set(report.required_capabilities)))
    return content_failure_type, required


def _record_quality_escalation(
    trace: dict[str, Any],
    *,
    source: str,
    target: str,
    report: Any,
    checks: list[dict[str, Any]],
    decision: str,
    decision_reason: str,
) -> None:
    content_failure_type, required = _requirement_summary(report)
    record_escalation(
        trace,
        source=source,
        target=target,
        failure_type=FAILURE_QUALITY,
        reasons=report.decision_reasons,
        hard_failures=report.hard_failures,
        warnings=report.warnings,
        required_capability=required,
        target_capability=True,
        decision=decision,
        decision_reason=decision_reason,
        content_failure_type=content_failure_type,
        dimension=_first_defective_dimension(report),
    )


def _first_defective_dimension(report: Any) -> str | None:
    requirements = escalation_requirements(report.dimensions)
    return requirements[0]["dimension"] if requirements else None


def _inspect_capability_gap(
    plan: RoutePlan,
    trace: dict[str, Any],
    providers: Mapping[str, DocumentProvider],
    required: tuple[str, ...],
) -> tuple[None, list[dict[str, Any]], str]:
    return select_capable_candidate(plan, trace["attempted_routes"], providers, required)


def _capability_gap_reason(check_reason: str, checks: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for check in checks:
        if check.get("eligible"):
            continue
        missing = ",".join(check.get("missing_capabilities") or []) or "unconfigured"
        parts.append(f"{check['route']}:{check['check_reason']}({missing})")
    suffix = ";".join(parts)
    return f"{check_reason}:{suffix}" if suffix else check_reason


def _record_capability_gap(
    trace: dict[str, Any],
    *,
    source: str,
    report: Any,
    checks: list[dict[str, Any]],
    decision_reason: str,
) -> None:
    content_failure_type, required = _requirement_summary(report)
    record_escalation(
        trace,
        source=source,
        target=None,
        failure_type=FAILURE_QUALITY,
        reasons=report.decision_reasons,
        hard_failures=report.hard_failures,
        warnings=report.warnings,
        required_capability=required,
        target_capability=False,
        decision="review",
        decision_reason=decision_reason,
        content_failure_type=content_failure_type,
        dimension=_first_defective_dimension(report),
    )


def _arbitrate_and_finish(
    *,
    asset: PageAsset,
    primary: tuple[dict[str, Any], Any, str],
    candidate: tuple[dict[str, Any], Any, str],
    warnings: list[str],
    attempts: list[dict[str, Any]],
    collected_assets: list[dict[str, Any]],
    page_render_asset_id: str | None,
    trace: dict[str, Any],
    evaluate: Any,
) -> dict[str, Any]:
    primary_record, primary_report, primary_route = primary
    candidate_record, candidate_report, candidate_route = candidate
    targets = deficient_dimensions(primary_record)
    capability_map = {
        dimension: _reported_required_capability(primary_report, dimension) in set(
            provider_capabilities(candidate_route)
        )
        for dimension in targets
    }
    outcome = arbitrate_page(
        primary_record,
        candidate_record,
        target_dimensions=targets,
        target_capability=capability_map,
        page_width=asset.page_width,
        page_height=asset.page_height,
    )
    merged_route = primary_route
    if primary_route == "native_pdf" and outcome["replaced_dimensions"]:
        merged_route = "mixed"
    merged_warnings = list(dict.fromkeys([*warnings, *candidate_record.get("warnings", [])]))
    if outcome["replaced_dimensions"]:
        merged_warnings.append(
            "Result arbitration replaced dimension(s) "
            + ",".join(outcome["replaced_dimensions"])
            + f" from {candidate_route}; primary result retained otherwise"
        )
    merged = _build_draft_record(
        asset,
        merged_route,
        primary_record.get("status", "completed"),
        outcome["blocks"],
        outcome["regions"],
        merged_warnings,
        attempts,
        collected_assets,
        page_render_asset_id,
    )
    merged["task_type"] = primary_record.get("task_type")
    merged["candidate_results"] = outcome["candidate_results"]
    merged["arbitration_decisions"] = outcome["arbitration_decisions"]
    merged["preserved_dimensions"] = outcome["preserved_dimensions"]
    merged["replaced_dimensions"] = outcome["replaced_dimensions"]
    merged["unresolved_dimensions"] = outcome["unresolved_dimensions"]
    selected = dict(outcome["selected_result"])
    selected["route"] = merged_route
    selected["provider"] = primary_route
    selected["fallback_provider"] = (
        candidate_route if outcome["replaced_dimensions"] else None
    )
    selected["candidate_quality_status"] = candidate_report.overall_status
    merged["selected_result"] = selected
    trace["arbitration_outcome"] = {
        "primary": primary_route,
        "fallback": candidate_route,
        "replaced_dimensions": list(outcome["replaced_dimensions"]),
        "preserved_dimensions": list(outcome["preserved_dimensions"]),
        "unresolved_dimensions": list(outcome["unresolved_dimensions"]),
    }
    report = evaluate(merged)
    return _attach_quality(merged, report, trace)


def _reported_required_capability(report: Any, dimension: str) -> str:
    for requirement in escalation_requirements(report.dimensions):
        if requirement["dimension"] == dimension:
            return requirement["required_capability"]
    return ""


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
    record.setdefault("candidate_results", [])
    record.setdefault("arbitration_decisions", [])
    record.setdefault("preserved_dimensions", [])
    record.setdefault("replaced_dimensions", [])
    record.setdefault("unresolved_dimensions", [])
    record.setdefault(
        "selected_result",
        {
            "provider": record.get("route"),
            "route": record.get("route"),
            "task_type": record.get("task_type"),
            "fallback_provider": None,
            "preserved_dimensions": [],
            "replaced_dimensions": [],
            "unresolved_dimensions": [],
        },
    )
    trace["final_action"] = report.recommended_action
    trace["final_overall_status"] = report.overall_status
    trace["final_hard_failures"] = list(report.hard_failures)
    trace["final_warnings"] = list(report.warnings)
    trace["decision_reasons"] = list(report.decision_reasons)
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

