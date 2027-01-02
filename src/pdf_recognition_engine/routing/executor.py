"""Routing execution primitives: failure classification and bounded escalation."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from .capabilities import provider_supports_capabilities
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
    *,
    required_capabilities: Collection[str] | None = None,
) -> str | None:
    """Return the next configured fallback that can resolve the current issue."""
    if len(attempted_routes) >= plan.max_attempts:
        return None
    required = frozenset(required_capabilities or ())
    for candidate in plan.fallbacks:
        if candidate in attempted_routes or candidate not in providers:
            continue
        if required and not provider_supports_capabilities(
            candidate, providers[candidate], required
        ):
            continue
        return candidate
    return None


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
    target: str,
    failure_type: str,
    reasons: list[str] | None = None,
    hard_failures: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    entry = {
        "from": source,
        "to": target,
        "failure_type": failure_type,
        "quality_action": "escalate",
        "decision_reasons": list(reasons or []),
        "hard_failures": list(hard_failures or []),
        "warnings": list(warnings or []),
    }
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
