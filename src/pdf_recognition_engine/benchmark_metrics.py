"""Reference metric implementations for the V1.2 benchmark.

All metrics are deterministic functions of reference annotations and engine
output.  Provider confidence values are never used.  Where a reference is
missing the corresponding metric stays ``None`` with an explicit reason by the
caller instead of being filled with a fabricated value.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any

BBOX_IOU_THRESHOLD = 0.5

DATE_PATTERN = re.compile(r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?")
AMOUNT_PATTERN = re.compile(
    r"(?:[¥$￥€£]\s*\d+(?:[,，]\d{3})*(?:\.\d+)?"
    r"|\d+(?:[,，]\d{3})*(?:\.\d+)?\s*(?:万元|亿元|元|美元|USD|CNY|RMB))"
)
IDENTIFIER_PATTERN = re.compile(
    r"(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]{2,}"
)


def normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value or "")
    return " ".join(normalized.split())


def levenshtein_distance(reference: str, hypothesis: str) -> int:
    """Exact edit distance using Myers' bit-vector algorithm."""

    if reference == hypothesis:
        return 0
    if not reference:
        return len(hypothesis)
    if not hypothesis:
        return len(reference)
    pattern_length = len(reference)
    peq: dict[str, int] = {}
    for index, char in enumerate(reference):
        peq[char] = peq.get(char, 0) | (1 << index)
    mask = (1 << pattern_length) - 1
    pv = mask
    mv = 0
    score = pattern_length
    last = 1 << (pattern_length - 1)
    for char in hypothesis:
        eq = peq.get(char, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph = mv | (~(xh | pv) & mask)
        mh = pv & xh
        if ph & last:
            score += 1
        elif mh & last:
            score -= 1
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        pv = mh | (~(xv | ph) & mask)
        mv = ph & xv
    return score


def text_metrics(reference_text: str, hypothesis_text: str) -> dict[str, Any]:
    reference = normalize_text(reference_text)
    hypothesis = normalize_text(hypothesis_text)
    reference_chars = len(reference)
    char_errors = levenshtein_distance(reference, hypothesis)
    matcher = SequenceMatcher(None, reference, hypothesis, autojunk=False)
    matched_reference_chars = sum(block.size for block in matcher.get_matching_blocks())
    completeness = (
        matched_reference_chars / reference_chars if reference_chars else None
    )
    reference_words = reference.split()
    hypothesis_words = hypothesis.split()
    # Word error rate needs token-level edits; compute on token lists directly.
    word_edits = _token_edit_distance(reference_words, hypothesis_words)
    return {
        "character_errors": char_errors,
        "reference_characters": reference_chars,
        "cer": char_errors / reference_chars if reference_chars else None,
        "text_completeness": completeness,
        "reference_words": len(reference_words),
        "word_errors": word_edits,
        "wer": word_edits / len(reference_words) if reference_words else None,
    }


def _token_edit_distance(reference: list[str], hypothesis: list[str]) -> int:
    if not reference:
        return len(hypothesis)
    previous = list(range(len(hypothesis) + 1))
    for i, ref_token in enumerate(reference, start=1):
        current = [i]
        for j, hyp_token in enumerate(hypothesis, start=1):
            cost = 0 if ref_token == hyp_token else 1
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            )
        previous = current
    return previous[-1]


def _extract_tokens(text: str, pattern: re.Pattern[str]) -> list[str]:
    return [match.group(0) for match in pattern.finditer(text)]


def _normalize_numeric_token(token: str) -> str:
    return "".join(token.split()).replace("，", ",")


def numeric_metrics(reference_text: str, hypothesis_text: str) -> dict[str, Any]:
    """Date/amount/identifier token accuracy derived from ground-truth text."""

    reference = normalize_text(reference_text)
    hypothesis = normalize_text(hypothesis_text)
    counts: dict[str, dict[str, int]] = {}
    for category, pattern in (
        ("date", DATE_PATTERN),
        ("amount", AMOUNT_PATTERN),
    ):
        gt_tokens = [ _normalize_numeric_token(t) for t in _extract_tokens(reference, pattern) ]
        hyp_tokens = [ _normalize_numeric_token(t) for t in _extract_tokens(hypothesis, pattern) ]
        counts[category] = _token_counts(gt_tokens, hyp_tokens)
    masked_reference = AMOUNT_PATTERN.sub(" ", DATE_PATTERN.sub(" ", reference))
    masked_hypothesis = AMOUNT_PATTERN.sub(" ", DATE_PATTERN.sub(" ", hypothesis))
    gt_ids = [_normalize_numeric_token(t) for t in _extract_tokens(masked_reference, IDENTIFIER_PATTERN)]
    hyp_ids = [_normalize_numeric_token(t) for t in _extract_tokens(masked_hypothesis, IDENTIFIER_PATTERN)]
    counts["identifier"] = _token_counts(gt_ids, hyp_ids)

    total_gt = sum(item["gt_tokens"] for item in counts.values())
    total_pred = sum(item["pred_tokens"] for item in counts.values())
    total_matched_gt = sum(item["matched_gt"] for item in counts.values())
    total_matched_pred = sum(item["matched_pred"] for item in counts.values())
    recall = total_matched_gt / total_gt if total_gt else None
    precision = total_matched_pred / total_pred if total_pred else None
    result: dict[str, Any] = {
        "counts": counts,
        "gt_tokens": total_gt,
        "pred_tokens": total_pred,
        "matched_gt": total_matched_gt,
        "matched_pred": total_matched_pred,
        "true_positive": total_matched_gt,
        "false_negative": total_gt - total_matched_gt,
        "false_positive": total_pred - total_matched_pred,
        # ``numeric_field_accuracy`` is kept as a recall alias for V1.2
        # compatibility; the honest name is ``numeric_recall`` below.
        "numeric_field_accuracy": recall,
        "numeric_recall": recall,
        "numeric_precision": precision,
        "numeric_f1": (
            2 * precision * recall / (precision + recall)
            if precision is not None and recall is not None and precision + recall
            else None
        ),
        "method": "token match on date/amount/identifier regex extractions from normalized ground-truth text",
    }
    for category, item in counts.items():
        category_recall = (
            item["matched_gt"] / item["gt_tokens"] if item["gt_tokens"] else None
        )
        category_precision = (
            item["matched_pred"] / item["pred_tokens"] if item["pred_tokens"] else None
        )
        result[f"{category}_accuracy"] = category_recall
        result[f"{category}_recall"] = category_recall
        result[f"{category}_precision"] = category_precision
        result[f"{category}_f1"] = (
            2 * category_precision * category_recall / (category_precision + category_recall)
            if category_precision is not None
            and category_recall is not None
            and category_precision + category_recall
            else None
        )
    return result


def _token_counts(gt_tokens: list[str], hyp_tokens: list[str]) -> dict[str, int]:
    gt_counter = Counter(gt_tokens)
    hyp_counter = Counter(hyp_tokens)
    matched_gt = sum(min(count, hyp_counter.get(token, 0)) for token, count in gt_counter.items())
    matched_pred = sum(min(count, gt_counter.get(token, 0)) for token, count in hyp_counter.items())
    return {
        "gt_tokens": len(gt_tokens),
        "pred_tokens": len(hyp_tokens),
        "matched_gt": matched_gt,
        "matched_pred": matched_pred,
    }


class _TableGridParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[tuple[str, int, int]]] = []
        self._current_row: list[tuple[str, int, int]] | None = None
        self._current_cell: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name.lower(): value for name, value in attrs}
        if tag == "tr":
            self._current_row = []
        elif tag in {"td", "th"} and self._current_row is not None:
            self._current_cell = {
                "rowspan": _span(attributes.get("rowspan")),
                "colspan": _span(attributes.get("colspan")),
                "text": [],
            }

    def handle_data(self, data: str) -> None:
        if self._current_cell is not None:
            self._current_cell["text"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._current_cell is not None and self._current_row is not None:
            self._current_row.append(
                (
                    normalize_text("".join(self._current_cell["text"])),
                    self._current_cell["rowspan"],
                    self._current_cell["colspan"],
                )
            )
            self._current_cell = None
        elif tag == "tr" and self._current_row is not None:
            self.rows.append(self._current_row)
            self._current_row = None


def _span(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 1
    return parsed if parsed > 0 else 1


def _expand_rows(rows: list[list[tuple[str, int, int]]]) -> dict[str, Any]:
    grid: dict[tuple[int, int], str] = {}
    occupied: set[tuple[int, int]] = set()
    max_row = 0
    max_col = 0
    start_cells: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows):
        col = 0
        for text, row_span, col_span in row:
            while (row_index, col) in occupied:
                col += 1
            for dr in range(row_span):
                for dc in range(col_span):
                    grid[(row_index + dr, col + dc)] = text
                    occupied.add((row_index + dr, col + dc))
            start_cells.append(
                {
                    "row_index": row_index,
                    "column_index": col,
                    "row_span": row_span,
                    "column_span": col_span,
                    "text": text,
                }
            )
            max_row = max(max_row, row_index + row_span)
            max_col = max(max_col, col + col_span)
            col += col_span
    return {
        "row_count": max_row,
        "column_count": max_col,
        "cells": start_cells,
        "grid": grid,
    }


def parse_html_table(html: str) -> dict[str, Any]:
    parser = _TableGridParser()
    parser.feed(html or "")
    parser.close()
    return _expand_rows(parser.rows)


def predicted_table(table: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(table, dict):
        return {"row_count": 0, "column_count": 0, "cells": [], "grid": {}}
    cells = table.get("cells") if isinstance(table.get("cells"), list) else []
    rows: list[list[tuple[str, int, int]]] = []
    row_count = table.get("row_count") if isinstance(table.get("row_count"), int) else 0
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        row_index = cell.get("row_index")
        if isinstance(row_index, bool) or not isinstance(row_index, int) or row_index < 0:
            continue
        while len(rows) <= row_index:
            rows.append([])
        rows[row_index].append(
            (
                normalize_text(str(cell.get("text") or "")),
                _span(cell.get("row_span") or 0),
                _span(cell.get("column_span") or 0),
            )
        )
    expanded = _expand_rows(rows)
    expanded["row_count"] = max(expanded["row_count"], row_count)
    return expanded


def compare_tables(reference: dict[str, Any], hypothesis: dict[str, Any]) -> dict[str, Any]:
    ref_grid = reference["grid"]
    hyp_grid = hypothesis["grid"]
    ref_nonempty = [
        (key, value) for key, value in ref_grid.items() if value.strip()
    ]
    hyp_values = Counter(value for value in hyp_grid.values() if value.strip())
    matched_text = 0
    for _, text in ref_nonempty:
        if hyp_values[text] > 0:
            matched_text += 1
            hyp_values[text] -= 1
    position_matches = sum(
        1
        for (row, col), text in ref_nonempty
        if normalize_text(hyp_grid.get((row, col), "")) == text
    )
    structure_complete = (
        reference["row_count"] == hypothesis["row_count"]
        and reference["column_count"] == hypothesis["column_count"]
        and position_matches == len(ref_nonempty)
    )
    expected = len(ref_nonempty)
    return {
        "row_count_correct": reference["row_count"] == hypothesis["row_count"],
        "column_count_correct": reference["column_count"] == hypothesis["column_count"],
        "cells_expected": expected,
        "cells_recognized": matched_text,
        "positions_correct": position_matches,
        "structure_complete": structure_complete,
    }


def normalize_latex(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFC", value)
    text = text.replace("\r", " ").replace("\n", " ")
    text = text.strip()
    while text.startswith("$"):
        text = text[1:]
    while text.endswith("$"):
        text = text[:-1]
    return " ".join(text.split())


def bbox_iou(left: Any, right: Any) -> float:
    left_box = _box(left)
    right_box = _box(right)
    if left_box is None or right_box is None:
        return 0.0
    inter_width = max(0.0, min(left_box[2], right_box[2]) - max(left_box[0], right_box[0]))
    inter_height = max(0.0, min(left_box[3], right_box[3]) - max(left_box[1], right_box[1]))
    intersection = inter_width * inter_height
    if intersection <= 0:
        return 0.0
    left_area = (left_box[2] - left_box[0]) * (left_box[3] - left_box[1])
    right_area = (right_box[2] - right_box[0]) * (right_box[3] - right_box[1])
    union = left_area + right_area - intersection
    return intersection / union if union > 0 else 0.0


def _box(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    try:
        numbers = [float(item) for item in value[:4]]
    except (TypeError, ValueError):
        return None
    if numbers[2] <= numbers[0] or numbers[3] <= numbers[1]:
        return None
    return numbers


def greedy_iou_matches(
    reference_boxes: list[Any],
    predicted_boxes: list[Any],
    threshold: float = BBOX_IOU_THRESHOLD,
) -> list[tuple[int, int, float]]:
    pairs: list[tuple[float, int, int]] = []
    for ref_index, ref_box in enumerate(reference_boxes):
        for pred_index, pred_box in enumerate(predicted_boxes):
            score = bbox_iou(ref_box, pred_box)
            if score >= threshold:
                pairs.append((score, ref_index, pred_index))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_ref: set[int] = set()
    used_pred: set[int] = set()
    matches: list[tuple[int, int, float]] = []
    for score, ref_index, pred_index in pairs:
        if ref_index in used_ref or pred_index in used_pred:
            continue
        used_ref.add(ref_index)
        used_pred.add(pred_index)
        matches.append((ref_index, pred_index, score))
    matches.sort(key=lambda item: item[0])
    return matches


def pairwise_order_metrics(
    reference_order: list[int], predicted_order: list[int]
) -> dict[str, int]:
    """Compare two orders of the same matched block ids.

    ``reference_order`` and ``predicted_order`` contain block ids in sequence.
    Returns concordant pair count, total pair count, adjacent preserved count
    and adjacent expected count.
    """

    if len(reference_order) < 2:
        return {
            "pairs_expected": 0,
            "pairs_concordant": 0,
            "adjacent_expected": 0,
            "adjacent_preserved": 0,
        }
    predicted_position = {block_id: index for index, block_id in enumerate(predicted_order)}
    pairs_total = 0
    concordant = 0
    for first_index in range(len(reference_order)):
        for second_index in range(first_index + 1, len(reference_order)):
            pairs_total += 1
            first = predicted_position.get(reference_order[first_index])
            second = predicted_position.get(reference_order[second_index])
            if first is not None and second is not None and first < second:
                concordant += 1
    adjacent_total = len(reference_order) - 1
    adjacent_preserved = sum(
        1
        for index in range(adjacent_total)
        if predicted_position.get(reference_order[index], 1e9)
        < predicted_position.get(reference_order[index + 1], -1)
    )
    return {
        "pairs_expected": pairs_total,
        "pairs_concordant": concordant,
        "adjacent_expected": adjacent_total,
        "adjacent_preserved": adjacent_preserved,
    }
