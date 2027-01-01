"""Deterministic page-level routing rules with local V1.0 threshold calibration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ROUTING_RULES_VERSION = "1.3.0"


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
    """Choose a provider from page features; never use extension as the route."""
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
            return RouteDecision("mineru_vlm", "document_structure", reason, ("mineru_vlm", "paddle_structure"), score)
        if tables:
            return RouteDecision("paddle_structure", "document_structure", "Table/form structure candidate", ("paddle_structure", "mineru_vlm"), score)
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
        return RouteDecision("paddle_text_ocr", "text_ocr", reason, ("paddle_text_ocr", "mineru_vlm"), score)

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
        return RouteDecision("mineru_vlm", "document_structure", "Strong complex-layout signal", ("mineru_vlm", "paddle_structure"), score)
    if features.get("table_candidate_count") or score >= 20:
        return RouteDecision("paddle_structure", "document_structure", "Table/form or moderate structure signal", ("paddle_structure", "mineru_vlm"), score)
    return RouteDecision("paddle_text_ocr", "text_ocr", "Unreliable native text layer; ordinary OCR candidate", ("paddle_text_ocr", "mineru_vlm"), score)


def escalation_route(first_route: str) -> str | None:
    """Return the single allowed engine escalation for a failed page."""
    if first_route in {"paddle_text_ocr", "paddle_structure", "native_pdf"}:
        return "mineru_vlm"
    return None
