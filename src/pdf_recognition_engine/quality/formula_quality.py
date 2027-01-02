"""Formula quality dimension (engineering checks)."""

from __future__ import annotations

from typing import Any

from .models import DimensionReport


def evaluate_formula(page: dict[str, Any], features: dict[str, Any]) -> DimensionReport:
    report = DimensionReport("formula")
    if page.get("status") == "skipped":
        report.applicable = False
        return report
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    formulas = [block for block in blocks if block.get("type") == "formula"]
    text_candidates = int(features.get("formula_candidate_count") or 0)
    visual_candidates = int(features.get("formula_visual_candidate_count") or 0)
    candidates = max(text_candidates, visual_candidates)

    if not formulas and candidates < 3:
        report.applicable = False
        report.engineering_indicators = {
            "formula_candidate_count": text_candidates,
            "formula_visual_candidate_count": visual_candidates,
            "formula_block_count": 0,
        }
        return report

    if formulas:
        no_latex = 0
        no_payload = 0
        for block in formulas:
            formula = block.get("formula")
            if not isinstance(formula, dict):
                no_payload += 1
                report.failure(
                    "formula_payload_missing",
                    f"Formula block {block.get('block_id')!r} has no formula payload",
                )
                continue
            latex = formula.get("latex")
            raw_text = formula.get("raw_text") or block.get("text")
            if not (isinstance(latex, str) and latex.strip()):
                no_latex += 1
                if not (isinstance(raw_text, str) and raw_text.strip()):
                    report.warning(
                        "formula_unrecognized",
                        f"Formula block {block.get('block_id')!r} has neither LaTeX nor raw text",
                    )
    else:
        no_latex = 0
        no_payload = 0

    if candidates >= 3 and not formulas:
        report.failure(
            "formula_candidates_not_recovered",
            f"Preflight detected {candidates} formula candidate(s) but no formula block was recovered",
        )
    report.engineering_indicators = {
        "formula_candidate_count": text_candidates,
        "formula_visual_candidate_count": visual_candidates,
        "formula_block_count": len(formulas),
        "formula_without_latex_count": no_latex,
        "formula_missing_payload_count": no_payload,
    }
    return report
