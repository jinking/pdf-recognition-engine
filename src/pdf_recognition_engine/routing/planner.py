"""Executable route plans: primary provider, bounded fallbacks and budgets."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..quality.policy import ESCALATION_FAILURE_CODES, ESCALATION_WARNING_CODES
from .policies import (
    MAX_ESCALATIONS_PER_PAGE,
    MAX_PROVIDER_ATTEMPTS_PER_PAGE,
    ROUTING_RULES_VERSION,
    RouteDecision,
    escalation_candidates,
    route_candidates,
    route_page,
)


@dataclass(frozen=True)
class RoutePlan:
    primary: str
    fallbacks: tuple[str, ...]
    task_type: str
    max_attempts: int
    retry_policy: dict[str, Any]
    escalation_conditions: tuple[str, ...]
    budget_policy: dict[str, Any]
    reason: str
    rules_version: str = ROUTING_RULES_VERSION
    decision: RouteDecision | None = field(default=None, compare=False, repr=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "primary": self.primary,
            "fallbacks": list(self.fallbacks),
            "task_type": self.task_type,
            "max_attempts": self.max_attempts,
            "retry_policy": dict(self.retry_policy),
            "escalation_conditions": list(self.escalation_conditions),
            "budget_policy": dict(self.budget_policy),
            "reason": self.reason,
            "rules_version": self.rules_version,
        }


def build_route_plan(
    decision: RouteDecision, features: dict[str, Any] | None = None
) -> RoutePlan:
    """Turn a deterministic route decision into a bounded executable plan."""

    # Single source of truth: the plan consumes the same ordered candidate
    # list that route_candidates() produces for RouteDecision.  If a caller
    # constructed a RouteDecision with explicit candidates, they are used
    # as-is so the decision and the plan cannot drift apart.
    candidates = decision.candidates or route_candidates(decision.route, features or {})
    fallbacks = tuple(
        name for name in candidates if name != decision.route
    )
    if not fallbacks:
        fallbacks = tuple(
            name
            for name in escalation_candidates(decision.route, features or {})
            if name != decision.route
        )
    # Primary attempt plus at most one escalation attempt, bounded regardless
    # of how many fallbacks are planned.
    max_attempts = min(
        1 + min(len(fallbacks), MAX_ESCALATIONS_PER_PAGE),
        MAX_PROVIDER_ATTEMPTS_PER_PAGE,
    )
    retry_policy = {
        "transport_retries_setting": "max_provider_retries",
        "transport_retries_counted_separately_from_escalation": True,
        "backoff": "exponential",
        "retry_same_provider_only": True,
        "forbid_provider_cycles": True,
    }
    budget_policy = {
        "max_provider_attempts": max_attempts,
        "max_escalations": max(0, max_attempts - 1),
        "per_page": True,
        "allow_repeat_provider": False,
        "allow_native_text_merge": True,
    }
    return RoutePlan(
        primary=decision.route,
        fallbacks=fallbacks,
        task_type=decision.task_type,
        max_attempts=max_attempts,
        retry_policy=retry_policy,
        escalation_conditions=tuple(
            sorted(set(ESCALATION_FAILURE_CODES) | set(ESCALATION_WARNING_CODES))
        ),
        budget_policy=budget_policy,
        reason=decision.reason,
        rules_version=ROUTING_RULES_VERSION,
        decision=decision,
    )


def build_forced_route_plan(
    route: str, task_type: str, *, reason: str | None = None
) -> RoutePlan:
    """Single-engine plan used by benchmark forced modes (no fallbacks)."""

    return RoutePlan(
        primary=route,
        fallbacks=(),
        task_type=task_type,
        max_attempts=1,
        retry_policy={
            "transport_retries_setting": "max_provider_retries",
            "transport_retries_counted_separately_from_escalation": True,
            "backoff": "exponential",
            "retry_same_provider_only": True,
            "forbid_provider_cycles": True,
        },
        escalation_conditions=(),
        budget_policy={
            "max_provider_attempts": 1,
            "max_escalations": 0,
            "per_page": True,
            "allow_repeat_provider": False,
            "allow_native_text_merge": False,
        },
        reason=reason or f"Forced single-engine route {route}",
        rules_version=ROUTING_RULES_VERSION,
    )


def plan_route(
    features: dict[str, Any], source_type: str
) -> tuple[RouteDecision, RoutePlan]:
    """Plan a page route from preflight features and the page source type."""

    decision = route_page(features, source_type)
    return decision, build_route_plan(decision, features)
