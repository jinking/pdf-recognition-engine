"""Deterministic routing policies, route plans and bounded execution helpers."""

from .executor import (
    FAILURE_INVALID_RESULT,
    FAILURE_QUALITY,
    FAILURE_TRANSPORT,
    FAILURE_TYPES,
    classify_provider_exception,
    count_failure,
    escalation_task_type,
    new_routing_trace,
    next_escalation_candidate,
    record_escalation,
    result_failure_type,
)
from .planner import RoutePlan, build_forced_route_plan, build_route_plan, plan_route
from .policies import (
    ESCALATION_CAPABILITIES,
    MAX_ESCALATIONS_PER_PAGE,
    MAX_PROVIDER_ATTEMPTS_PER_PAGE,
    PROVIDER_TASK_TYPES,
    ROUTING_RULES_VERSION,
    RouteDecision,
    escalation_candidates,
    escalation_route,
    route_page,
)

__all__ = [
    "ESCALATION_CAPABILITIES",
    "FAILURE_INVALID_RESULT",
    "FAILURE_QUALITY",
    "FAILURE_TRANSPORT",
    "FAILURE_TYPES",
    "MAX_ESCALATIONS_PER_PAGE",
    "MAX_PROVIDER_ATTEMPTS_PER_PAGE",
    "PROVIDER_TASK_TYPES",
    "ROUTING_RULES_VERSION",
    "RouteDecision",
    "RoutePlan",
    "build_forced_route_plan",
    "build_route_plan",
    "classify_provider_exception",
    "count_failure",
    "escalation_candidates",
    "escalation_route",
    "escalation_task_type",
    "new_routing_trace",
    "next_escalation_candidate",
    "plan_route",
    "record_escalation",
    "result_failure_type",
    "route_page",
]
