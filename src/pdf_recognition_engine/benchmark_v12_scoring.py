"""Score one V1.2 document against normalised ground truth annotations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .benchmark_gt import GroundTruthPage, SampleGroundTruth
from .benchmark_metrics import (
    BBOX_IOU_THRESHOLD,
    compare_tables,
    greedy_iou_matches,
    normalize_latex,
    numeric_metrics,
    pairwise_order_metrics,
    parse_html_table,
    predicted_table,
    text_metrics,
)

NATIVE_PROVIDER_NAMES = {"pymupdf", "pdfplumber"}
METRIC_GROUPS = (
    "text",
    "numeric",
    "table",
    "formula",
    "reading_order",
    "coordinate",
    "performance",
)
METRIC_METHOD_NOTES = {
    "text": "normalized Levenshtein CER/WER and matched-character completeness on NFC/whitespace-collapsed text",
    "numeric": "date/amount/identifier regex tokens matched one-to-one between reference and predicted text (Counter intersection); recall = matched GT tokens / GT tokens, precision = matched predicted tokens / predicted tokens",
    "table": "one-to-one GT-table to predicted-table matching (greedy bbox IoU >= threshold, bbox-less GT consumes unused predictions in order); grid comparison on rowspan/colspan-expanded HTML reference",
    "formula": "GT formulas with LaTeX are bbox-matched (IoU >= threshold, bbox-less GT consumes unused predictions in order) to predicted formula blocks; exact match on normalized LaTeX; unmatched GT formulas count as missing",
    "reading_order": "bbox-matched text regions ordered by GT reading_order vs predicted reading_order; pairwise concordance and adjacent preservation over matched regions",
    "coordinate": "type-agnostic greedy one-to-one bbox IoU >= threshold matching; out-of-bounds measured against page bounds",
    "performance": "wall clock seconds, provider (non-native) attempt calls, provider-reported API cost when present, escalation count, cache hits",
}


def _block_text(block: Mapping[str, Any]) -> str:
    value = block.get("final_text")
    if not isinstance(value, str) or not value:
        value = block.get("text")
    return value if isinstance(value, str) else ""


def _reading_key(block: Mapping[str, Any], fallback: int) -> tuple[float, int]:
    value = block.get("reading_order")
    if isinstance(value, int) and not isinstance(value, bool):
        return (float(value), fallback)
    return (float(fallback), fallback)


def _ordered_blocks(blocks: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        block
        for _, block in sorted(
            ((_reading_key(block, index), block) for index, block in enumerate(blocks)),
            key=lambda item: item[0],
        )
    ]


def _predicted_text_blocks(page: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    blocks = [
        block
        for block in page.get("blocks", [])
        if isinstance(block, Mapping) and block.get("type") not in {"table", "formula", "figure"}
    ]
    return _ordered_blocks(blocks)


def _predicted_text(page: Mapping[str, Any]) -> str:
    return "\n".join(
        text
        for block in _predicted_text_blocks(page)
        if (text := _block_text(block)).strip()
    )


def _reference_text(page: GroundTruthPage) -> str:
    blocks = [
        block
        for block in page.text_blocks
        if not block.ignore and isinstance(block.text, str) and block.text.strip()
    ]
    ordered = sorted(
        enumerate(blocks),
        key=lambda item: (
            float(item[1].reading_order)
            if item[1].reading_order is not None
            else float(item[0]),
            item[0],
        ),
    )
    return "\n".join(block.text or "" for _, block in ordered)


def _reference_boxes(page: GroundTruthPage) -> list[Any]:
    boxes: list[Any] = []
    for block in [*page.text_blocks, *page.tables, *page.formulas]:
        if block.ignore:
            continue
        if block.bbox_pt:
            boxes.append(block.bbox_pt)
    return boxes


def _predicted_boxes(page: Mapping[str, Any]) -> list[Any]:
    return [
        block.get("bbox")
        for block in page.get("blocks", [])
        if isinstance(block, Mapping) and isinstance(block.get("bbox"), list)
    ]


def _score_text(page: Mapping[str, Any], reference_page: GroundTruthPage) -> dict[str, Any]:
    reference_text = _reference_text(reference_page)
    if not reference_text.strip():
        return {
            "character_errors": 0,
            "reference_characters": 0,
            "matched_reference_chars": 0,
            "word_errors": 0,
            "reference_words": 0,
        }
    metrics = text_metrics(reference_text, _predicted_text(page))
    matched_chars = int(
        round((metrics["text_completeness"] or 0.0) * metrics["reference_characters"])
    )
    return {
        "character_errors": metrics["character_errors"],
        "reference_characters": metrics["reference_characters"],
        "matched_reference_chars": matched_chars,
        "word_errors": metrics["word_errors"],
        "reference_words": metrics["reference_words"],
    }


def _score_numeric(page: Mapping[str, Any], reference_page: GroundTruthPage) -> dict[str, Any]:
    reference_text = _reference_text(reference_page)
    if not reference_text.strip():
        return {}
    metrics = numeric_metrics(reference_text, _predicted_text(page))
    return metrics["counts"]


def _score_tables(page: Mapping[str, Any], reference_page: GroundTruthPage) -> dict[str, Any]:
    predicted_tables = [
        block
        for block in page.get("blocks", [])
        if isinstance(block, Mapping)
        and block.get("type") == "table"
        and isinstance(block.get("table"), dict)
    ]
    result = {
        "tables_expected": len(reference_page.tables),
        "tables_without_structure": 0,
        "tables_matched": 0,
        "scored_tables": 0,
        "row_correct": 0,
        "column_correct": 0,
        "cells_expected": 0,
        "cells_recognized": 0,
        "positions_correct": 0,
        "structure_complete": 0,
    }
    # One-to-one matching: each ground-truth table is paired with at most one
    # predicted table and vice versa.  Tables with a reference bbox are matched
    # greedily by IoU; bbox-less reference tables consume the remaining unused
    # predictions in document order.  A prediction is never reused.
    with_bbox = [
        (index, table)
        for index, table in enumerate(reference_page.tables)
        if table.bbox_pt
    ]
    matches = {
        ref_index: pred_index
        for ref_index, pred_index, _ in greedy_iou_matches(
            [table.bbox_pt for _, table in with_bbox],
            [block.get("bbox") for block in predicted_tables],
            BBOX_IOU_THRESHOLD,
        )
    }
    matched_predictions = set(matches.values())
    used_predictions: set[int] = set(matched_predictions)
    bbox_ref_indices = {index for index, _ in with_bbox}
    resolved: dict[int, int | None] = {
        ref_index: pred_index for ref_index, pred_index in matches.items()
    }
    unmatched_sequence = [
        index for index in range(len(predicted_tables)) if index not in used_predictions
    ]
    for index, table in enumerate(reference_page.tables):
        if index in bbox_ref_indices:
            continue
        resolved[index] = unmatched_sequence.pop(0) if unmatched_sequence else None
    empty_grid = {"row_count": 0, "column_count": 0, "cells": [], "grid": {}}
    for table_index, table in enumerate(reference_page.tables):
        if not (isinstance(table.html, str) and table.html.strip()):
            result["tables_without_structure"] += 1
            continue
        reference = parse_html_table(table.html or "")
        prediction_index = resolved.get(table_index)
        if prediction_index is None:
            comparison = compare_tables(reference, empty_grid)
        else:
            used_predictions.add(prediction_index)
            comparison = compare_tables(
                reference, predicted_table(predicted_tables[prediction_index].get("table"))
            )
        result["scored_tables"] += 1
        if prediction_index is not None:
            result["tables_matched"] += 1
        result["row_correct"] += int(comparison["row_count_correct"])
        result["column_correct"] += int(comparison["column_count_correct"])
        result["cells_expected"] += comparison["cells_expected"]
        result["cells_recognized"] += comparison["cells_recognized"]
        result["positions_correct"] += comparison["positions_correct"]
        result["structure_complete"] += int(comparison["structure_complete"])
    return result


def _score_formulas(page: Mapping[str, Any], reference_page: GroundTruthPage) -> dict[str, Any]:
    predictions = [
        block
        for block in page.get("blocks", [])
        if isinstance(block, Mapping) and block.get("type") == "formula"
    ]
    references = [formula for formula in reference_page.formulas if not formula.ignore]
    # Only GT formulas with LaTeX take part in exact matching; formulas whose
    # LaTeX reference is missing are recorded and excluded from the rate, never
    # silently dropped and never scored against fabricated references.
    latex_references = [
        formula for formula in references if normalize_latex(formula.latex)
    ]
    result = {
        "formulas_expected": len(references),
        "formulas_without_latex": len(references) - len(latex_references),
        "formulas_matched": 0,
        "formulas_missing": 0,
        "formulas_exact": 0,
        "formulas_incorrect": 0,
        "formulas_extra": 0,
    }
    predicted_boxes = [block.get("bbox") for block in predictions]
    matches = {
        ref_index: pred_index
        for ref_index, pred_index, _ in greedy_iou_matches(
            [formula.bbox_pt for formula in latex_references],
            predicted_boxes,
            BBOX_IOU_THRESHOLD,
        )
    }
    used_predictions = set(matches.values())
    sequential_predictions = [
        index for index in range(len(predictions)) if index not in used_predictions
    ]
    for index, formula in enumerate(latex_references):
        prediction_index = matches.get(index)
        if prediction_index is None and formula.bbox_pt is None and sequential_predictions:
            prediction_index = sequential_predictions.pop(0)
        if prediction_index is None:
            # An unmatched reference formula is a missing formula and counts
            # as an error; it is never skipped silently.
            result["formulas_missing"] += 1
            continue
        result["formulas_matched"] += 1
        used_predictions.add(prediction_index)
        formula_payload = predictions[prediction_index].get("formula")
        predicted_latex = (
            formula_payload.get("latex") if isinstance(formula_payload, Mapping) else None
        )
        if normalize_latex(predicted_latex) == normalize_latex(formula.latex):
            result["formulas_exact"] += 1
        else:
            result["formulas_incorrect"] += 1
    result["formulas_extra"] = len(predictions) - len(used_predictions)
    return result


def _score_reading_order(
    page: Mapping[str, Any], reference_page: GroundTruthPage
) -> dict[str, Any]:
    references = [
        block
        for block in reference_page.text_blocks
        if not block.ignore and block.bbox_pt and block.reading_order is not None
    ]
    predictions = [
        block
        for block in page.get("blocks", [])
        if isinstance(block, Mapping) and isinstance(block.get("bbox"), list)
    ]
    coverage = {
        "gt_regions_total": len(references),
        "predicted_regions_total": len(predictions),
        "matched_regions": 0,
    }
    if len(references) < 2 or not predictions:
        return {
            **coverage,
            "blocks_matched": 0,
            "pairs_expected": 0,
            "pairs_concordant": 0,
            "adjacent_expected": 0,
            "adjacent_preserved": 0,
        }
    matches = greedy_iou_matches(
        [block.bbox_pt for block in references],
        [block.get("bbox") for block in predictions],
        BBOX_IOU_THRESHOLD,
    )
    matched_reference_indices = {ref_index for ref_index, _, _ in matches}
    matched_prediction_indices = {pred_index for _, pred_index, _ in matches}
    coverage["matched_regions"] = len(matched_reference_indices)
    if len(matched_reference_indices) < 2:
        return {
            **coverage,
            "blocks_matched": len(matched_reference_indices),
            "pairs_expected": 0,
            "pairs_concordant": 0,
            "adjacent_expected": 0,
            "adjacent_preserved": 0,
        }
    reference_sequence = sorted(
        matched_reference_indices,
        key=lambda index: (references[index].reading_order or 0, index),
    )
    reference_ids = [f"r{index}" for index in reference_sequence]
    ordered_predictions = sorted(
        matched_prediction_indices,
        key=lambda index: _reading_key(predictions[index], index),
    )
    id_by_prediction = {
        pred_index: f"r{ref_index}"
        for ref_index, pred_index, _ in matches
        if ref_index in matched_reference_indices
    }
    predicted_ids = [
        id_by_prediction[pred_index]
        for pred_index in ordered_predictions
        if pred_index in id_by_prediction
    ]
    metrics = pairwise_order_metrics(reference_ids, predicted_ids)
    metrics["blocks_matched"] = len(matched_reference_indices)
    return {**coverage, **metrics}


def _score_coordinates(
    page: Mapping[str, Any], reference_page: GroundTruthPage
) -> dict[str, Any]:
    reference_boxes = _reference_boxes(reference_page)
    predicted_boxes = _predicted_boxes(page)
    matches = greedy_iou_matches(reference_boxes, predicted_boxes, BBOX_IOU_THRESHOLD)
    page_width = page.get("page_width")
    page_height = page.get("page_height")
    if reference_page.page_size_pt:
        page_width = reference_page.page_size_pt[0]
        page_height = reference_page.page_size_pt[1]
    out_of_bounds = 0
    checked = 0
    if isinstance(page_width, (int, float)) and isinstance(page_height, (int, float)):
        width = float(page_width)
        height = float(page_height)
        for box in predicted_boxes:
            try:
                x0, y0, x1, y1 = (float(value) for value in box[:4])
            except (TypeError, ValueError):
                continue
            checked += 1
            if x0 < -1.0 or y0 < -1.0 or x1 > width + 1.0 or y1 > height + 1.0:
                out_of_bounds += 1
    return {
        "expected_regions": len(reference_boxes),
        "predicted_blocks": len(predicted_boxes),
        "matched_regions": len(matches),
        "iou_sum": sum(score for _, _, score in matches),
        "out_of_bounds": out_of_bounds,
        "checked_boxes": checked,
    }


def _score_performance(page: Mapping[str, Any]) -> dict[str, Any]:
    attempts = [item for item in page.get("processing_attempts", []) if isinstance(item, Mapping)]
    provider_calls = sum(
        1 for attempt in attempts if attempt.get("provider") not in NATIVE_PROVIDER_NAMES
    )
    known_costs = [
        float(attempt["cost"])
        for attempt in attempts
        if isinstance(attempt.get("cost"), (int, float))
        and not isinstance(attempt.get("cost"), bool)
    ]
    unknown_costs = sum(
        1
        for attempt in attempts
        if attempt.get("provider") not in NATIVE_PROVIDER_NAMES
        and attempt.get("cost") is None
    )
    trace = page.get("routing_trace") if isinstance(page.get("routing_trace"), Mapping) else {}
    escalations = trace.get("escalations") if isinstance(trace, Mapping) else None
    esc_count = len(escalations) if isinstance(escalations, list) else 0
    route_decision = (
        page.get("route_decision") if isinstance(page.get("route_decision"), Mapping) else {}
    )
    cache_hit = "Reused completed page" in str(route_decision.get("reason") or "")
    return {
        "provider_calls": provider_calls,
        "escalation_count": esc_count,
        "api_cost": sum(known_costs) if known_costs else None,
        "cost_known": unknown_costs == 0,
        "unknown_cost_attempts": unknown_costs,
        "cache_hit": int(cache_hit),
        "pages": 1,
    }


def _empty_page_counters() -> dict[str, Any]:
    return {
        "text": {
            "character_errors": 0,
            "reference_characters": 0,
            "matched_reference_chars": 0,
            "word_errors": 0,
            "reference_words": 0,
        },
        "numeric": {},
        "table": {
            "tables_expected": 0,
            "tables_without_structure": 0,
            "tables_matched": 0,
            "scored_tables": 0,
            "row_correct": 0,
            "column_correct": 0,
            "cells_expected": 0,
            "cells_recognized": 0,
            "positions_correct": 0,
            "structure_complete": 0,
        },
        "formula": {
            "formulas_expected": 0,
            "formulas_without_latex": 0,
            "formulas_matched": 0,
            "formulas_missing": 0,
            "formulas_exact": 0,
            "formulas_incorrect": 0,
            "formulas_extra": 0,
        },
        "reading_order": {
            "gt_regions_total": 0,
            "predicted_regions_total": 0,
            "matched_regions": 0,
            "blocks_matched": 0,
            "pairs_expected": 0,
            "pairs_concordant": 0,
            "adjacent_expected": 0,
            "adjacent_preserved": 0,
        },
        "coordinate": {
            "expected_regions": 0,
            "predicted_blocks": 0,
            "matched_regions": 0,
            "iou_sum": 0.0,
            "out_of_bounds": 0,
            "checked_boxes": 0,
        },
        "performance": {
            "provider_calls": 0,
            "escalation_count": 0,
            "api_cost": 0.0,
            "cost_known": True,
            "unknown_cost_attempts": 0,
            "cache_hits": 0,
            "pages": 0,
        },
    }


def _add_counts(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, bool):
            target[key] = bool(target.get(key, True)) and value
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            target[key] = target.get(key, 0) + value
        elif isinstance(value, dict):
            nested = target.setdefault(key, {})
            _add_counts(nested, value)


def _score_page(page: Mapping[str, Any], reference_page: GroundTruthPage) -> dict[str, Any]:
    numeric = _score_numeric(page, reference_page)
    return {
        "page_number": reference_page.page_number,
        "text": _score_text(page, reference_page),
        "numeric": numeric,
        "table": _score_tables(page, reference_page),
        "formula": _score_formulas(page, reference_page),
        "reading_order": _score_reading_order(page, reference_page),
        "coordinate": _score_coordinates(page, reference_page),
        "performance": _score_performance(page),
    }


def _finalize_groups(
    counters: dict[str, Any],
    *,
    unavailable_reason: str | None,
    document_seconds: float | None,
    page_count: int,
    gt_source: str | None = None,
) -> dict[str, Any]:
    text = counters["text"]
    reference_chars = text["reference_characters"]
    if reference_chars:
        text_group = {
            "status": "measured",
            "cer": text["character_errors"] / reference_chars,
            "character_errors": text["character_errors"],
            "reference_characters": reference_chars,
            "text_completeness": text["matched_reference_chars"] / reference_chars,
            "wer": (
                text["word_errors"] / text["reference_words"]
                if text["reference_words"]
                else None
            ),
            "word_errors": text["word_errors"],
            "reference_words": text["reference_words"],
            "matched_reference_chars": text["matched_reference_chars"],
            "unavailable_reason": None,
        }
    else:
        text_group = {
            "status": "not_available",
            "gt_source": gt_source,
            "method": METRIC_METHOD_NOTES["text"],
            "cer": None,
            "character_errors": None,
            "reference_characters": None,
            "text_completeness": None,
            "wer": None,
            "word_errors": None,
            "reference_words": None,
            "unavailable_reason": unavailable_reason or "Ground truth text is unavailable",
        }
    text_group.setdefault("gt_source", gt_source)
    text_group.setdefault("method", METRIC_METHOD_NOTES["text"])

    numeric_counts = counters["numeric"]
    total_gt = sum(item.get("gt_tokens", 0) for item in numeric_counts.values())
    total_pred = sum(item.get("pred_tokens", 0) for item in numeric_counts.values())
    total_matched_gt = sum(item.get("matched_gt", 0) for item in numeric_counts.values())
    total_matched_pred = sum(item.get("matched_pred", 0) for item in numeric_counts.values())
    numeric_recall = total_matched_gt / total_gt if total_gt else None
    numeric_precision = total_matched_pred / total_pred if total_pred else None
    numeric_group: dict[str, Any] = {
        "status": "measured" if total_gt else "not_available",
        "gt_source": gt_source,
        "method": METRIC_METHOD_NOTES["numeric"],
        # ``numeric_field_accuracy`` is kept as a recall alias for V1.2
        # report compatibility; the honest name is ``numeric_recall``.
        "numeric_field_accuracy": numeric_recall,
        "numeric_recall": numeric_recall,
        "numeric_precision": numeric_precision,
        "numeric_f1": (
            2 * numeric_precision * numeric_recall / (numeric_precision + numeric_recall)
            if numeric_precision is not None
            and numeric_recall is not None
            and numeric_precision + numeric_recall
            else None
        ),
        "true_positive": total_matched_gt,
        "false_negative": total_gt - total_matched_gt,
        "false_positive": total_pred - total_matched_pred,
        "gt_tokens": total_gt,
        "pred_tokens": total_pred,
        "counts": numeric_counts,
        "unavailable_reason": (
            None
            if total_gt
            else (unavailable_reason or "No date/amount/identifier tokens in reference text")
        ),
    }
    for category in ("date", "amount", "identifier"):
        item = numeric_counts.get(category, {})
        gt_tokens = item.get("gt_tokens", 0)
        pred_tokens = item.get("pred_tokens", 0)
        category_recall = item.get("matched_gt", 0) / gt_tokens if gt_tokens else None
        category_precision = item.get("matched_pred", 0) / pred_tokens if pred_tokens else None
        numeric_group[f"{category}_accuracy"] = category_recall
        numeric_group[f"{category}_precision"] = category_precision
        numeric_group[f"{category}_f1"] = (
            2 * category_precision * category_recall / (category_precision + category_recall)
            if category_precision is not None
            and category_recall is not None
            and category_precision + category_recall
            else None
        )

    table = counters["table"]
    scored_tables = table["scored_tables"]
    table_common = {
        "gt_source": gt_source,
        "method": METRIC_METHOD_NOTES["table"],
        "tables_expected": table["tables_expected"],
        "tables_matched": table["tables_matched"],
        "tables_scored": scored_tables,
        "tables_without_structure": table["tables_without_structure"],
    }
    if table["tables_expected"] == 0:
        table_group = {
            **table_common,
            "tables_expected": 0,
            "status": "not_available",
            "table_match_rate": None,
            "row_count_accuracy": None,
            "column_count_accuracy": None,
            "cell_recognition_accuracy": None,
            "cell_position_match_rate": None,
            "structure_complete_rate": None,
            "unavailable_reason": unavailable_reason or "Ground truth has no table annotations",
        }
    elif scored_tables == 0:
        table_group = {
            **table_common,
            "status": "not_available",
            "table_match_rate": None,
            "row_count_accuracy": None,
            "column_count_accuracy": None,
            "cell_recognition_accuracy": None,
            "cell_position_match_rate": None,
            "structure_complete_rate": None,
            "unavailable_reason": "Ground truth table structure (HTML) is unavailable",
        }
    else:
        cells_expected = table["cells_expected"]
        # ``partial``: only part of the GT tables carry scorable HTML
        # structure, so the rates cover that subset and must not be presented
        # as if they described every annotated table.
        status = "partial" if table["tables_without_structure"] else "measured"
        table_group = {
            **table_common,
            "status": status,
            "table_match_rate": table["tables_matched"] / scored_tables,
            "row_count_accuracy": table["row_correct"] / scored_tables,
            "column_count_accuracy": table["column_correct"] / scored_tables,
            "cell_recognition_accuracy": (
                table["cells_recognized"] / cells_expected if cells_expected else None
            ),
            "cell_position_match_rate": (
                table["positions_correct"] / cells_expected if cells_expected else None
            ),
            "structure_complete_rate": table["structure_complete"] / scored_tables,
            "row_count_correct": table["row_correct"],
            "column_count_correct": table["column_correct"],
            "cells_expected": table["cells_expected"],
            "cells_recognized": table["cells_recognized"],
            "positions_correct": table["positions_correct"],
            "structure_complete_count": table["structure_complete"],
            "unavailable_reason": None,
        }

    formula = counters["formula"]
    formula_expected = formula["formulas_expected"]
    latex_expected = formula_expected - formula["formulas_without_latex"]
    matched = formula["formulas_matched"]
    exact = formula["formulas_exact"]
    incorrect = formula["formulas_incorrect"]
    formula_common = {
        "gt_source": gt_source,
        "method": METRIC_METHOD_NOTES["formula"],
        "formulas_expected": formula_expected,
        "formulas_without_latex": formula["formulas_without_latex"],
        "formulas_with_latex": latex_expected,
        "formulas_matched": matched,
        "formulas_missing": formula["formulas_missing"],
        "formulas_exact": exact,
        "formulas_incorrect": incorrect,
        "formulas_extra": formula["formulas_extra"],
    }
    if formula_expected == 0:
        formula_group = {
            **formula_common,
            "status": "not_available",
            "exact_match_rate": None,
            "recall": None,
            "precision": None,
            "unavailable_reason": (
                unavailable_reason or "Ground truth has no formula annotations"
            ),
        }
    elif latex_expected <= 0:
        # GT formulas exist but none carries LaTeX: exact matching cannot be
        # computed and a zero is never fabricated to rank engines.
        formula_group = {
            **formula_common,
            "status": "partial",
            "exact_match_rate": None,
            "recall": None,
            "precision": None,
            "unavailable_reason": (
                unavailable_reason or "Ground truth formulas have no LaTeX reference"
            ),
        }
    else:
        formula_precision = exact / matched if matched else None
        formula_group = {
            **formula_common,
            "status": "measured",
            "exact_match_rate": exact / latex_expected,
            "recall": matched / latex_expected,
            "precision": formula_precision,
            "structure_error_rate": incorrect / latex_expected,
            "unavailable_reason": None,
        }

    reading = counters["reading_order"]
    reading_common = {
        "gt_source": gt_source,
        "method": METRIC_METHOD_NOTES["reading_order"],
        "gt_regions_total": reading["gt_regions_total"],
        "predicted_regions_total": reading["predicted_regions_total"],
        "matched_regions": reading["matched_regions"],
    }
    if reading["gt_regions_total"] and reading["matched_regions"] == 0:
        # Reference regions exist but none matched a prediction: the order
        # cannot be evaluated and coverage recall is honestly zero, while the
        # order metrics themselves stay not_available.
        reading_group = {
            **reading_common,
            "status": "not_available",
            "region_match_recall": 0.0,
            "region_match_precision": None,
            "standard_reading_order_match_rate": None,
            "adjacent_order_accuracy": None,
            "pairwise_order_accuracy": None,
            "blocks_matched": reading["blocks_matched"],
            "pairs_expected": 0,
            "pairs_concordant": 0,
            "adjacent_expected": 0,
            "adjacent_preserved": 0,
            "unavailable_reason": (
                unavailable_reason
                or "No predicted region matched a ground-truth reading-order region"
            ),
        }
    elif reading["matched_regions"] < 2 or reading["pairs_expected"] == 0:
        reading_group = {
            **reading_common,
            "status": "not_available",
            "region_match_recall": (
                reading["matched_regions"] / reading["gt_regions_total"]
                if reading["gt_regions_total"]
                else None
            ),
            "region_match_precision": (
                reading["matched_regions"] / reading["predicted_regions_total"]
                if reading["predicted_regions_total"]
                else None
            ),
            "standard_reading_order_match_rate": None,
            "adjacent_order_accuracy": None,
            "pairwise_order_accuracy": None,
            "blocks_matched": reading["blocks_matched"],
            "pairs_expected": 0,
            "pairs_concordant": 0,
            "adjacent_expected": 0,
            "adjacent_preserved": 0,
            "unavailable_reason": (
                unavailable_reason
                or "Insufficient matched blocks to evaluate reading order"
            ),
        }
    else:
        adjacent_rate = (
            reading["adjacent_preserved"] / reading["adjacent_expected"]
            if reading["adjacent_expected"]
            else None
        )
        pairwise_rate = reading["pairs_concordant"] / reading["pairs_expected"]
        reading_group = {
            **reading_common,
            "status": "measured",
            "region_match_recall": (
                reading["matched_regions"] / reading["gt_regions_total"]
                if reading["gt_regions_total"]
                else None
            ),
            "region_match_precision": (
                reading["matched_regions"] / reading["predicted_regions_total"]
                if reading["predicted_regions_total"]
                else None
            ),
            "standard_reading_order_match_rate": adjacent_rate,
            "adjacent_order_accuracy": adjacent_rate,
            "pairwise_order_accuracy": pairwise_rate,
            "blocks_matched": reading["blocks_matched"],
            "pairs_expected": reading["pairs_expected"],
            "pairs_concordant": reading["pairs_concordant"],
            "adjacent_expected": reading["adjacent_expected"],
            "adjacent_preserved": reading["adjacent_preserved"],
            "unavailable_reason": None,
        }

    coordinate = counters["coordinate"]
    expected_regions = coordinate["expected_regions"]
    predicted_blocks = coordinate["predicted_blocks"]
    matched_regions = coordinate["matched_regions"]
    if expected_regions == 0:
        coordinate_group = {
            "status": "not_available",
            "gt_source": gt_source,
            "method": METRIC_METHOD_NOTES["coordinate"],
            "bbox_mean_iou": None,
            "bbox_precision": None,
            "bbox_recall": None,
            "bbox_f1": None,
            "out_of_bounds_rate": (
                coordinate["out_of_bounds"] / coordinate["checked_boxes"]
                if coordinate["checked_boxes"]
                else 0.0
            ),
            "expected_regions": 0,
            "predicted_blocks": predicted_blocks,
            "matched_regions": 0,
            "unavailable_reason": unavailable_reason or "Ground truth has no regions with bbox",
        }
    else:
        precision = matched_regions / predicted_blocks if predicted_blocks else 0.0
        recall = matched_regions / expected_regions
        coordinate_group = {
            "status": "measured",
            "gt_source": gt_source,
            "method": METRIC_METHOD_NOTES["coordinate"],
            "iou_threshold": BBOX_IOU_THRESHOLD,
            "bbox_mean_iou": (
                coordinate["iou_sum"] / matched_regions if matched_regions else None
            ),
            "bbox_precision": precision,
            "bbox_recall": recall,
            "bbox_f1": (
                2 * precision * recall / (precision + recall)
                if precision + recall
                else 0.0
            ),
            "out_of_bounds_rate": (
                coordinate["out_of_bounds"] / coordinate["checked_boxes"]
                if coordinate["checked_boxes"]
                else 0.0
            ),
            "expected_regions": expected_regions,
            "predicted_blocks": predicted_blocks,
            "matched_regions": matched_regions,
            "iou_sum": coordinate["iou_sum"],
            "out_of_bounds_count": coordinate["out_of_bounds"],
            "checked_boxes": coordinate["checked_boxes"],
            "unavailable_reason": None,
        }

    performance = counters["performance"]
    pages = performance["pages"] or page_count or 0
    performance_group = {
        "status": "measured",
        "method": METRIC_METHOD_NOTES["performance"],
        "document_seconds": document_seconds,
        "page_seconds": (document_seconds / pages) if document_seconds is not None and pages else None,
        "provider_calls": performance["provider_calls"],
        "escalation_count": performance["escalation_count"],
        "api_cost": performance["api_cost"] if performance["cost_known"] else None,
        "cost_known": performance["cost_known"],
        "unknown_cost_attempts": performance["unknown_cost_attempts"],
        "cache_hits": performance["cache_hits"],
        "cache_hit_rate": performance["cache_hits"] / pages if pages else 0.0,
        "pages": pages,
    }
    return {
        "text": text_group,
        "numeric": numeric_group,
        "table": table_group,
        "formula": formula_group,
        "reading_order": reading_group,
        "coordinate": coordinate_group,
        "performance": performance_group,
    }


def score_sample(
    document: Mapping[str, Any],
    ground_truth: SampleGroundTruth,
    *,
    duration_seconds: float | None = None,
    pages_attempted: int | None = None,
) -> dict[str, Any]:
    """Score one document against its sample ground truth."""

    base: dict[str, Any] = {
        "sample_id": ground_truth.sample_id,
        "ground_truth_status": ground_truth.status,
        "ground_truth_coverage": ground_truth.coverage,
        "ground_truth_unavailable_reason": ground_truth.unavailable_reason,
    }
    if not ground_truth.available:
        unavailable_metrics = {
            group: {
                "status": "not_available",
                "unavailable_reason": ground_truth.unavailable_reason
                or "Ground truth annotations are unavailable",
            }
            for group in METRIC_GROUPS
        }
        return {
            **base,
            "scoring_status": "not_available",
            "unavailable_reason": ground_truth.unavailable_reason
            or "Ground truth annotations are unavailable",
            "pages_scored": [],
            "pages_unavailable": sorted(ground_truth.pages),
            "metrics": unavailable_metrics,
        }

    predicted_pages = {
        int(page["page_number"]): page
        for page in document.get("pages", [])
        if isinstance(page, Mapping)
        and isinstance(page.get("page_number"), int)
        and not isinstance(page.get("page_number"), bool)
    }
    counters = _empty_page_counters()
    pages_scored: list[int] = []
    pages_unavailable: list[int] = []
    page_results: list[dict[str, Any]] = []
    unavailable_reason: str | None = None
    for page_number, reference_page in sorted(ground_truth.pages.items()):
        if not reference_page.usable:
            pages_unavailable.append(page_number)
            continue
        predicted_page = predicted_pages.get(page_number)
        if predicted_page is None:
            unavailable_reason = f"Predicted document is missing page {page_number}"
            pages_unavailable.append(page_number)
            continue
        page_result = _score_page(predicted_page, reference_page)
        page_results.append({"page_number": page_number, **page_result})
        _add_counts(counters, page_result)
        pages_scored.append(page_number)
    # Performance is tracked for every predicted page, not only GT pages.
    scored_set = set(pages_scored)
    for page_number, predicted_page in sorted(predicted_pages.items()):
        if page_number in scored_set:
            continue
        performance = _score_performance(predicted_page)
        _add_counts(
            counters["performance"],
            {**performance, "cache_hits": performance["cache_hit"]},
        )

    metrics = _finalize_groups(
        counters,
        unavailable_reason=unavailable_reason,
        document_seconds=duration_seconds,
        page_count=pages_attempted or len(predicted_pages),
        gt_source=ground_truth.gt_source,
    )
    has_scored = bool(pages_scored)
    return {
        **base,
        "scoring_status": "scored" if has_scored else "not_available",
        "unavailable_reason": None if has_scored else unavailable_reason,
        "pages_scored": pages_scored,
        "pages_unavailable": pages_unavailable,
        "metrics": metrics,
        "page_results": page_results,
        "reference_flags": {
            "has_text_reference": ground_truth.has_text_reference,
            "has_table_reference": ground_truth.has_table_reference,
            "has_table_structure_reference": ground_truth.has_table_structure_reference,
            "has_formula_reference": ground_truth.has_formula_reference,
            "has_formula_latex_reference": ground_truth.has_formula_latex_reference,
            "has_reading_order_reference": ground_truth.has_reading_order_reference,
        },
    }
