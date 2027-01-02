"""Quality evaluator: independent per-dimension page assessment (no provider calls)."""

from __future__ import annotations

from typing import Any

from .asset_quality import evaluate_asset
from .coordinate_quality import evaluate_coordinate
from .formula_quality import evaluate_formula
from .models import (
    DIMENSIONS,
    DimensionReport,
    QualityReport,
)
from .policy import (
    QUALITY_POLICY_VERSION,
    decide_action,
    overall_status,
)
from .reading_order import evaluate_reading_order
from .structure_quality import evaluate_structure
from .table_quality import evaluate_table
from .text_quality import evaluate_text


def _native_text_preserved(page: dict[str, Any]) -> bool:
    if page.get("route") != "native_pdf":
        return False
    return any(
        isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and block["text"].strip()
        for block in page.get("blocks", [])
    )


def evaluate_page_quality(
    page: dict[str, Any],
    features: dict[str, Any] | None = None,
    *,
    assets: list[dict[str, Any]] | None = None,
    fallback_available: bool = False,
    budget_remaining: int | None = None,
) -> QualityReport:
    """Evaluate one page independently across all seven quality dimensions."""

    feature_map = dict(features or {})
    dimensions: dict[str, DimensionReport] = {
        "text": evaluate_text(page, feature_map),
        "structure": evaluate_structure(page, feature_map),
        "table": evaluate_table(page, feature_map),
        "formula": evaluate_formula(page, feature_map),
        "reading_order": evaluate_reading_order(page, feature_map),
        "coordinate": evaluate_coordinate(page),
        "asset": evaluate_asset(page, assets),
    }
    status = overall_status(dimensions)
    hard_failures: list[str] = []
    warnings: list[str] = []
    for name in DIMENSIONS:
        dimension = dimensions[name]
        hard_failures.extend(f"{name}: {message}" for message in dimension.failures)
        warnings.extend(f"{name}: {message}" for message in dimension.warnings)
    action, reasons = decide_action(
        dimensions,
        page_status=page.get("status"),
        fallback_available=fallback_available,
        budget_remaining=budget_remaining,
        native_text_preserved=_native_text_preserved(page),
    )
    page_number = page.get("page_number")
    if not isinstance(page_number, int) or isinstance(page_number, bool) or page_number < 1:
        page_number = 1
    return QualityReport(
        page_number=page_number,
        dimensions=dimensions,
        overall_status=status,
        hard_failures=hard_failures,
        warnings=warnings,
        recommended_action=action,
        quality_policy_version=QUALITY_POLICY_VERSION,
        decision_reasons=reasons,
    )
