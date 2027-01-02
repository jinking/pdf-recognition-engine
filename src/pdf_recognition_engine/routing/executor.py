"""Routing execution primitives: failure classification and bounded escalation."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from .capabilities import provider_capabilities
from .planner import RoutePlan
from .policies import PROVIDER_TASK_TYPES, ROUTING_RULES_VERSION

FAILURE_TRANSPORT = "transport_or_service"
FAILURE_INVALID_RESULT = "invalid_result"
FAILURE_QUALITY = "quality_below_bar"
FAILURE_TYPES = (FAILURE_TRANSPORT, FAILURE_INVALID_RESULT, FAILURE_QUALITY)

# Provider error codes that mean "the provider answered but the answer is not
# a usable recognition result".  They are quality/result failures rather than
# network or service failures.
INVALID_RESULT_CODE_PREFIXES = (
    "invalid_result",
    "invalid_response",
    "empty_result",
    "adapter_",
    "unsupported_",
)


def classify_provider_exception(code: str | None, retryable: bool) -> str:
    """Classify a raised provider failure into the V1.2 failure taxonomy."""

    normalized = str(code or "")
    if normalized in {"provider_partial_result"} or normalized.startswith(
        INVALID_RESULT_CODE_PREFIXES
    ):
        return FAILURE_INVALID_RESULT
    if retryable:
        return FAILURE_TRANSPORT
    # Non-retryable transport/service failures (HTTP 4xx, auth, configuration
    # blocks) are service-side failures: never retried and never looped.
    return FAILURE_TRANSPORT


def result_failure_type(result: Any) -> str | None:
    """Return the failure class of a provider result, or None if it is usable."""

    status = getattr(result, "status", None)
    blocks = getattr(result, "blocks", None) or []
    if status != "success" or not blocks:
        return FAILURE_INVALID_RESULT
    return None


def next_escalation_candidate(
    plan: RoutePlan,
    attempted_routes: Collection[str],
    providers: Mapping[str, Any],
) -> str | None:
    """Return the next configured, not-yet-attempted fallback within budget."""

    if len(attempted_routes) >= plan.max_attempts:
        return None
    for candidate in plan.fallbacks:
        if candidate in attempted_routes:
            continue
        if candidate not in providers:
            continue
        return candidate
    return None


def select_capable_candidate(
    plan: RoutePlan,
    attempted_routes: Collection[str],
    providers: Mapping[str, Any],
    required_capabilities: Collection[str],
) -> tuple[str | None, list[dict[str, Any]], str]:
    """Select the first fallback whose declared capabilities cover the need.

    Returns ``(candidate, checks, reason)``.  A fallback without the required
    capability is never selected and the check list records why, so the
    decision is explainable in the routing trace.  Budget limits
    (``plan.max_attempts``) still apply and providers are never cycled.
    """

    required = sorted(set(required_capabilities))
    checks: list[dict[str, Any]] = []
    if len(attempted_routes) >= plan.max_attempts:
        return None, checks, "page_budget_exhausted"
    if not required:
        return None, checks, "no_required_capability_mapped"
    for candidate in plan.fallbacks:
        if candidate in attempted_routes:
            continue
        if candidate not in providers:
            checks.append(
                {
                    "route": candidate,
                    "configured": False,
                    "required_capabilities": required,
                    "target_capabilities": sorted(provider_capabilities(candidate)),
                    "missing_capabilities": required,
                    "eligible": False,
                    "check_reason": "fallback_not_configured",
                }
            )
            continue
        target = set(provider_capabilities(candidate))
        missing = sorted(set(required) - target)
        eligible = not missing
        checks.append(
            {
                "route": candidate,
                "configured": True,
                "required_capabilities": required,
                "target_capabilities": sorted(target),
                "missing_capabilities": missing,
                "eligible": eligible,
                "check_reason": "capability_match" if eligible else "capability_mismatch",
            }
        )
        if eligible:
            return candidate, checks, "capability_match"
    return None, checks, "no_capable_fallback"


def escalation_task_type(provider_name: str) -> str:
    return PROVIDER_TASK_TYPES.get(provider_name, "document_structure")


def new_routing_trace(plan: RoutePlan, *, primary: str | None = None) -> dict[str, Any]:
    return {
        "rules_version": plan.rules_version or ROUTING_RULES_VERSION,
        "primary": primary or plan.primary,
        "planned_fallbacks": list(plan.fallbacks),
        "max_attempts": plan.max_attempts,
        "attempted_routes": [],
        "escalations": [],
        "escalation_decisions": [],
        "transport_retry_count": 0,
        "failure_types": {
            FAILURE_TRANSPORT: 0,
            FAILURE_INVALID_RESULT: 0,
            FAILURE_QUALITY: 0,
        },
        "final_action": None,
        "decision_reasons": [],
    }


def record_escalation(
    trace: dict[str, Any],
    *,
    source: str,
    target: str | None,
    failure_type: str,
    reasons: list[str] | None = None,
    hard_failures: list[str] | None = None,
    warnings: list[str] | None = None,
    required_capability: str | None = None,
    target_capability: bool | None = None,
    decision: str = "escalate",
    decision_reason: str | None = None,
    content_failure_type: str | None = None,
    dimension: str | None = None,
) -> dict[str, Any]:
    """Record one capability-aware escalation decision.

    Every decision (``escalate`` or ``review``) is appended to
    ``escalation_decisions``.  Only a decision that actually switches provider
    is appended to ``escalations`` so provider-call and escalation counts stay
    exact.
    """

    if decision_reason is None:
        decision_reason = "; ".join(reasons or []) or decision
    entry: dict[str, Any] = {
        "from": source,
        "to": target,
        "source_provider": source,
        "target_provider": target,
        "failure_type": failure_type,
        "content_failure_type": content_failure_type,
        "dimension": dimension,
        "required_capability": required_capability,
        "target_capability": target_capability,
        "decision": decision,
        "decision_reason": decision_reason,
        "quality_action": decision,
        "decision_reasons": list(reasons or []),
        "hard_failures": list(hard_failures or []),
        "warnings": list(warnings or []),
    }
    trace.setdefault("escalation_decisions", []).append(entry)
    if decision == "escalate" and target is not None:
        trace.setdefault("escalations", []).append(entry)
    return entry


def count_failure(trace: dict[str, Any], failure_type: str | None) -> None:
    if not failure_type:
        return
    buckets = trace.setdefault(
        "failure_types",
        {
            FAILURE_TRANSPORT: 0,
            FAILURE_INVALID_RESULT: 0,
            FAILURE_QUALITY: 0,
        },
    )
    buckets[failure_type] = int(buckets.get(failure_type, 0)) + 1
