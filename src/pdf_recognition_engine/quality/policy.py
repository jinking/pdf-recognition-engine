"""Versioned quality decision policy.

The policy maps independent dimension reports to a recommended action.  It
never combines dimensions into a single opaque score: a failure in one
dimension is never masked by passes in other dimensions.
"""

from __future__ import annotations

from collections.abc import Mapping

from .models import DIMENSIONS, DimensionReport

QUALITY_POLICY_VERSION = "1.0.0"

# Failure/warning codes that justify trying another engine when one is
# available and the page budget allows it.  Warnings are not failures; whether
# a warning escalates depends on this explicit list, the page type/candidates
# and the remaining budget.
ESCALATION_FAILURE_CODES = {
    "expected_text_missing",
    "no_content_blocks",
    "table_candidate_not_recovered",
    "table_empty_structure",
    "formula_candidates_not_recovered",
    "coordinate_out_of_bounds",
    "coordinate_non_finite",
    "coordinate_invalid_box",
    "region_coordinate_unverified",
    "block_region_relation_missing",
    "table_payload_missing",
    "table_invalid_structure",
    "formula_payload_missing",
    "reading_order_invalid",
    "reading_order_duplicate",
}

ESCALATION_WARNING_CODES = {
    "multi_column_reading_order_risk",
    "table_candidate_not_recovered",
    "region_coordinate_unverified",
}

FINDING_REQUIRED_CAPABILITIES = {
    "expected_text_missing": "text_ocr",
    "no_content_blocks": "text_ocr",
    "table_candidate_not_recovered": "tables",
    "table_empty_structure": "tables",
    "table_payload_missing": "tables",
    "table_invalid_structure": "tables",
    "formula_candidates_not_recovered": "formulas",
    "formula_payload_missing": "formulas",
    "coordinate_out_of_bounds": "coordinates",
    "coordinate_non_finite": "coordinates",
    "coordinate_invalid_box": "coordinates",
    "region_coordinate_unverified": "coordinates",
    "block_region_relation_missing": "coordinates",
    "multi_column_reading_order_risk": "reading_order",
    "reading_order_invalid": "reading_order",
    "reading_order_duplicate": "reading_order",
}

FINDING_DIMENSIONS = {
    "expected_text_missing": "text",
    "no_content_blocks": "structure",
    "table_candidate_not_recovered": "table",
    "table_empty_structure": "table",
    "table_payload_missing": "table",
    "table_invalid_structure": "table",
    "formula_candidates_not_recovered": "formula",
    "formula_payload_missing": "formula",
    "coordinate_out_of_bounds": "coordinate",
    "coordinate_non_finite": "coordinate",
    "coordinate_invalid_box": "coordinate",
    "region_coordinate_unverified": "coordinate",
    "block_region_relation_missing": "coordinate",
    "multi_column_reading_order_risk": "reading_order",
    "reading_order_invalid": "reading_order",
    "reading_order_duplicate": "reading_order",
}


def required_capabilities_for_report(report: object) -> frozenset[str]:
    """Return the complete capability set required by escalatable findings."""
    dimensions = getattr(report, "dimensions", {})
    codes = {
        finding.code
        for dimension in dimensions.values()
        for finding in getattr(dimension, "findings", [])
        if finding.code in ESCALATION_FAILURE_CODES | ESCALATION_WARNING_CODES
    }
    if not codes or not codes.issubset(FINDING_REQUIRED_CAPABILITIES):
        return frozenset()
    return frozenset(FINDING_REQUIRED_CAPABILITIES[code] for code in codes)


def decide_action(
    dimensions: Mapping[str, DimensionReport],
    *,
    page_status: str | None,
    fallback_available: bool,
    budget_remaining: int | None,
    native_text_preserved: bool = False,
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

    budget_ok = budget_remaining is None or budget_remaining > 0
    can_escalate = bool(fallback_available and budget_ok)

    if failures:
        escalatable = sorted(
            {f"{dimension}:{code}" for dimension, code in failures if code in ESCALATION_FAILURE_CODES}
        )
        if escalatable and can_escalate:
            reasons.append("hard_failure_escalation:" + ",".join(escalatable))
            return "escalate", reasons
        if not fallback_available:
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
                f"{dimension}:{code}"
                for dimension, code in warnings
                if code in ESCALATION_WARNING_CODES
            }
        )
        if escalatable_warnings and can_escalate and not native_text_preserved:
            reasons.append("warning_escalation:" + ",".join(escalatable_warnings))
            return "escalate", reasons
        if escalatable_warnings and native_text_preserved:
            # Passing native text must not be replaced by a lower-quality OCR
            # engine for a warning-only page; surface it for human review.
            reasons.append("native_text_preserved_warning_not_escalated")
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
