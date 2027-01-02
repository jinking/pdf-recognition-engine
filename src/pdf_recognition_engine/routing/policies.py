"""Capability-based routing policies and deterministic, calibrated page routing.

The routing rules stay deliberately explicit: thresholds were calibrated on the
V1.0 development set and are re-checked by the V1.2 benchmark.  Capability
fallbacks are ordered candidate lists, not fixed two-engine chains, so the
planner can skip providers that are unavailable without looping.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ROUTING_RULES_VERSION = "1.5.0"

# Engine attempts are provider-level calls per page.  Transport retries inside
# one provider call are counted separately by ``retry_policy``.
MAX_PROVIDER_ATTEMPTS_PER_PAGE = 2
MAX_ESCALATIONS_PER_PAGE = 1

# Capability based escalation table (first available candidate is used).
# These are capability routes, not calibrated accuracy claims.
ESCALATION_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "paddle_text_ocr": ("mineru_vlm",),
    "paddle_structure": ("mineru_vlm",),
    "native_pdf": ("mineru_vlm",),
    "pdfplumber": ("mineru_vlm",),
    "mineru_vlm": ("paddle_structure", "paddle_text_ocr"),
    "mixed": ("paddle_structure", "paddle_text_ocr"),
}

PROVIDER_TASK_TYPES: dict[str, str] = {
    "native_pdf": "native_text_and_structure",
    "pdfplumber": "native_text_and_structure",
    "paddle_text_ocr": "text_ocr",
    "paddle_structure": "document_structure",
    "mineru_vlm": "document_structure",
    "mixed": "document_structure",
}


@dataclass(frozen=True)
class RouteDecision:
    route: str
    task_type: str
    reason: str
    candidates: tuple[str, ...]
    score: int | None
    rule_version: str = ROUTING_RULES_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "task_type": self.task_type,
            "reason": self.reason,
            "candidates": list(self.candidates),
            "layout_complexity_score": self.score,
            "rules_version": self.rule_version,
        }


def route_page(features: dict[str, Any], source_type: str) -> RouteDecision:
    """Choose a primary provider from page features; never use extension as the route."""
    if source_type in {"image", "scanned_pdf"}:
        score = features.get("layout_complexity_score")
        tables = features.get("table_candidate_count")
        formula_visual_candidates = features.get("formula_visual_candidate_count") or 0
        if score is not None and score >= 30:
            reason = (
                "Raster page contains multiple fraction-like visual candidates"
                if formula_visual_candidates >= 3
                else "Raster page has strong image-side layout complexity"
            )
            return RouteDecision(
                "mineru_vlm",
                "document_structure",
                reason,
                ("mineru_vlm", "paddle_structure"),
                score,
            )
        if tables:
            return RouteDecision(
                "paddle_structure",
                "document_structure",
                "Table/form structure candidate",
                ("paddle_structure", "mineru_vlm"),
                score,
            )
        if score is not None and score >= 20:
            return RouteDecision(
                "paddle_structure",
                "document_structure",
                "Raster page has a moderate multi-column or layout signal",
                ("paddle_structure", "mineru_vlm"),
                score,
            )
        reason = (
            "Scanned PDF has no strong raster structure signal"
            if source_type == "scanned_pdf"
            else "Standalone image has no strong raster structure signal"
        )
        return RouteDecision(
            "paddle_text_ocr",
            "text_ocr",
            reason,
            ("paddle_text_ocr", "mineru_vlm"),
            score,
        )

    score = int(features.get("layout_complexity_score", 0) or 0)
    if source_type == "hybrid":
        return RouteDecision(
            "mineru_vlm",
            "document_structure",
            "Hybrid page contains native text and embedded visual content; page-level visual parsing is required because region-level OCR is not implemented",
            ("mineru_vlm", "native_pdf"),
            score,
        )
    if features.get("native_text_passes"):
        if score >= 60:
            return RouteDecision(
                "mineru_vlm",
                "document_structure",
                "Native text is usable, but page structure has a very strong complexity signal; preserve native text as fallback",
                ("mineru_vlm", "native_pdf"),
                score,
            )
        return RouteDecision(
            "native_pdf",
            "native_text_and_structure",
            "Native text layer passes the initial local quality heuristic",
            ("native_pdf", "pdfplumber"),
            score,
        )

    if score >= 40:
        return RouteDecision(
            "mineru_vlm",
            "document_structure",
            "Strong complex-layout signal",
            ("mineru_vlm", "paddle_structure"),
            score,
        )
    if features.get("table_candidate_count") or score >= 20:
        return RouteDecision(
            "paddle_structure",
            "document_structure",
            "Table/form or moderate structure signal",
            ("paddle_structure", "mineru_vlm"),
            score,
        )
    return RouteDecision(
        "paddle_text_ocr",
        "text_ocr",
        "Unreliable native text layer; ordinary OCR candidate",
        ("paddle_text_ocr", "mineru_vlm"),
        score,
    )


def escalation_candidates(route: str, features: dict[str, Any] | None = None) -> list[str]:
    """Return ordered capability fallbacks for a route without repeating it."""
    feature_map = features or {}
    candidates = [
        name
        for name in ESCALATION_CAPABILITIES.get(route, ())
        if name != route
    ]
    if route == "mineru_vlm":
        # Keep PP-Structure available when preflight indicates a structured task.
        tables = feature_map.get("table_candidate_count") or 0
        formulas = max(
            int(feature_map.get("formula_candidate_count") or 0),
            int(feature_map.get("formula_visual_candidate_count") or 0),
        )
        reading_order = bool(
            feature_map.get("reading_order_risk")
            or feature_map.get("column_count_candidate")
        )
        if not tables and formulas < 3 and not reading_order:
            candidates = [name for name in candidates if name != "paddle_structure"]
        elif not candidates:
            candidates = ["paddle_structure"]
    return candidates


def escalation_route(first_route: str, features: dict[str, Any] | None = None) -> str | None:
    """Return the first capability fallback for a failed page (compatibility API)."""
    candidates = escalation_candidates(first_route, features)
    return candidates[0] if candidates else None
