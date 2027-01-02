"""Versioned quality decision policy with capability-aware escalation.

The policy maps independent dimension reports to a recommended action.  It
never combines dimensions into a single opaque score: a failure in one
dimension is never masked by passes in other dimensions.

Escalation is driven by an explicit failure-type -> required-capability table.
A fallback provider is only eligible when its declared capabilities cover the
capability required to repair the failed dimension.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from .models import DIMENSIONS, DimensionReport

QUALITY_POLICY_VERSION = "1.1.0"

# Content failure taxonomy (V1.2.1).  Each content failure type requires one
# concrete provider capability before a fallback may be called.
FAILURE_TEXT_MISSING = "text_missing"
FAILURE_TABLE_STRUCTURE_MISSING = "table_structure_missing"
FAILURE_FORMULA_MISSING = "formula_missing"
FAILURE_READING_ORDER_ERROR = "reading_order_error"
FAILURE_COORDINATE_ANOMALY = "coordinate_anomaly"

FAILURE_TYPE_TO_CAPABILITY: dict[str, str] = {
    FAILURE_TEXT_MISSING: "text_recognition",
    FAILURE_TABLE_STRUCTURE_MISSING: "table_structure",
    FAILURE_FORMULA_MISSING: "formula_recognition",
    FAILURE_READING_ORDER_ERROR: "reading_order",
    FAILURE_COORDINATE_ANOMALY: "coordinate_extraction",
}

# Finding code -> content failure type.  Codes that are not listed here are
# ordinary warnings/failures and never trigger an automatic escalation.
CONTENT_FAILURE_CODES: dict[str, str] = {
    "expected_text_missing": FAILURE_TEXT_MISSING,
    "no_text_content": FAILURE_TEXT_MISSING,
    "empty_text_blocks": FAILURE_TEXT_MISSING,
    "possible_text_loss": FAILURE_TEXT_MISSING,
    "table_candidate_not_recovered": FAILURE_TABLE_STRUCTURE_MISSING,
    "table_empty_structure": FAILURE_TABLE_STRUCTURE_MISSING,
    "table_empty_cells": FAILURE_TABLE_STRUCTURE_MISSING,
    "table_empty_cells_present": FAILURE_TABLE_STRUCTURE_MISSING,
    "table_invalid_structure": FAILURE_TABLE_STRUCTURE_MISSING,
    "table_payload_missing": FAILURE_TABLE_STRUCTURE_MISSING,
    "formula_candidates_not_recovered": FAILURE_FORMULA_MISSING,
    "formula_unrecognized": FAILURE_FORMULA_MISSING,
    "multi_column_reading_order_risk": FAILURE_READING_ORDER_ERROR,
    "reading_order_invalid": FAILURE_READING_ORDER_ERROR,
    "reading_order_visual_risk": FAILURE_READING_ORDER_ERROR,
    "reading_order_duplicate": FAILURE_READING_ORDER_ERROR,
    "coordinate_out_of_bounds": FAILURE_COORDINATE_ANOMALY,
    "coordinate_non_finite": FAILURE_COORDINATE_ANOMALY,
    "coordinate_invalid_box": FAILURE_COORDINATE_ANOMALY,
    "region_coordinate_unverified": FAILURE_COORDINATE_ANOMALY,
    "block_bbox_missing": FAILURE_COORDINATE_ANOMALY,
}

# Warning codes that may justify escalation when no failure is present and the
# corresponding capability is available.
ESCALATION_WARNING_CODES: dict[str, str] = {
    "multi_column_reading_order_risk": FAILURE_READING_ORDER_ERROR,
    "table_candidate_not_recovered": FAILURE_TABLE_STRUCTURE_MISSING,
    "region_coordinate_unverified": FAILURE_COORDINATE_ANOMALY,
}

ESCALATION_FAILURE_CODES = set(CONTENT_FAILURE_CODES)


def escalation_requirements(
    dimensions: Mapping[str, DimensionReport],
) -> list[dict[str, str]]:
    """Return the ordered capabilities required to repair this page.

    Failures take precedence: when any failure exists only failure findings are
    considered; warnings are considered only on failure-free pages.  This
    mirrors ``decide_action`` so the report and the decision can never
    disagree about what capability would be needed.
    """

    failures: list[tuple[str, str, str]] = []
    warnings: list[tuple[str, str, str]] = []
    for name in DIMENSIONS:
        report = dimensions[name]
        for finding in report.findings:
            if finding.severity == "failure":
                failures.append((name, finding.code, "failure"))
            else:
                warnings.append((name, finding.code, "warning"))
    chosen: list[tuple[str, str, str]] = []
    if failures:
        for dimension, code, severity in failures:
            if code in CONTENT_FAILURE_CODES:
                chosen.append((dimension, code, severity))
    elif warnings:
        for dimension, code, severity in warnings:
            if code in ESCALATION_WARNING_CODES:
                chosen.append((dimension, code, severity))
    requirements: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for dimension, code, severity in chosen:
        if (dimension, code) in seen:
            continue
        seen.add((dimension, code))
        failure_type = (
            CONTENT_FAILURE_CODES.get(code)
            if severity == "failure"
            else ESCALATION_WARNING_CODES.get(code)
        ) or CONTENT_FAILURE_CODES.get(code)
        if not failure_type:
            continue
        requirements.append(
            {
                "dimension": dimension,
                "finding_code": code,
                "failure_type": failure_type,
                "required_capability": FAILURE_TYPE_TO_CAPABILITY[failure_type],
                "severity": severity,
            }
        )
    return requirements


def required_capabilities(dimensions: Mapping[str, DimensionReport]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            requirement["required_capability"]
            for requirement in escalation_requirements(dimensions)
        )
    )


def decide_action(
    dimensions: Mapping[str, DimensionReport],
    *,
    page_status: str | None,
    fallback_available: bool,
    budget_remaining: int | None,
    native_text_preserved: bool = False,
    capability_gap: bool = False,
    required: Sequence[str] | None = None,
) -> tuple[str, list[str]]:
    reasons: list[str] = []
    failures: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    for name in DIMENSIONS:
        report = dimensions[name]
        for finding in report.findings:
            if finding.severity == "failure":
                failures.append((name, finding.code))
            else:
                warnings.append((name, finding.code))
    requirements = escalation_requirements(dimensions)
    required_labels = sorted(required if required is not None else required_capabilities(dimensions))

    budget_ok = budget_remaining is None or budget_remaining > 0
    can_escalate = bool(fallback_available and budget_ok and not capability_gap)

    if failures:
        escalatable = sorted(
            {
                f"{item['dimension']}:{item['finding_code']}"
                for item in requirements
                if item["severity"] == "failure"
            }
        )
        if escalatable and can_escalate:
            reasons.append("hard_failure_escalation:" + ",".join(escalatable))
            return "escalate", reasons
        if requirements:
            if capability_gap:
                reasons.append("no_capable_fallback_for:" + ",".join(required_labels))
            elif not fallback_available:
                reasons.append("no_fallback_provider_configured_for_failure")
            elif not budget_ok:
                reasons.append("page_budget_exhausted_for_failure")
        if page_status == "partial" and any(
            "expected_text_missing" not in code for _, code in failures
        ):
            reasons.append("partial_page_retained_with_unresolved_failures")
            return "partial", reasons
        reasons.append("hard_failure_requires_human_review")
        return "review", reasons

    if warnings:
        escalatable_warnings = sorted(
            {
                f"{item['dimension']}:{item['finding_code']}"
                for item in requirements
                if item["severity"] == "warning"
            }
        )
        if escalatable_warnings and can_escalate and not native_text_preserved:
            reasons.append("warning_escalation:" + ",".join(escalatable_warnings))
            return "escalate", reasons
        if escalatable_warnings and native_text_preserved:
            # Passing native text must not be replaced by a lower-quality OCR
            # engine for a warning-only page; surface it for human review.
            reasons.append("native_text_preserved_warning_not_escalated")
        elif escalatable_warnings and capability_gap:
            reasons.append("no_capable_fallback_for:" + ",".join(required_labels))
        reasons.append("warning_recorded_requires_review")
        return "review", reasons

    if page_status == "completed":
        reasons.append("all_applicable_dimensions_passed")
        return "accept", reasons
    if page_status == "partial":
        reasons.append("page_partial_without_quality_failures")
        return "partial", reasons
    reasons.append(f"page_status_{page_status or 'unknown'}_without_content")
    return "review", reasons


def overall_status(dimensions: Mapping[str, DimensionReport]) -> str:
    statuses = [dimensions[name].status for name in DIMENSIONS]
    if "fail" in statuses:
        return "fail"
    if "warning" in statuses:
        return "warning"
    if statuses and all(status == "not_applicable" for status in statuses):
        return "not_applicable"
    return "pass"
