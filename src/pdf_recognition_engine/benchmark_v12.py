"""V1.2 four-mode benchmark runner and report generation.

Modes compare the same input under identical evaluation rules:

* ``native_only``   – local native PDF extraction only
* ``paddle_only``   – PaddleOCR provider only (single engine, no fallback)
* ``mineru_only``   – MinerU provider only (single engine, no fallback)
* ``smart_routing`` – V1.2 quality-aware routing with bounded escalation

Samples without human-verifiable ground truth are retained in the report but
their metrics stay ``not_available``; they are never scored against OCR output.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .benchmark_gt import SampleGroundTruth, load_sample_ground_truth
from .benchmark_v12_scoring import METRIC_GROUPS, score_sample
from .config import Settings
from .engine import run_document
from .routing import ROUTING_RULES_VERSION
from .utils import atomic_write

BENCHMARK_VERSION = "1.2.1"
MODES = ("native_only", "paddle_only", "mineru_only", "smart_routing")
MODE_ROUTES: dict[str, str | None] = {
    "native_only": "native_pdf",
    "paddle_only": "paddle_text_ocr",
    "mineru_only": "mineru_vlm",
    "smart_routing": None,
}
NATIVE_PROVIDER_NAMES = {"pymupdf", "pdfplumber"}
METRIC_METHODS = {
    "text": "normalized (NFC, whitespace-collapsed) Levenshtein CER; WER on whitespace tokens; text completeness from matched reference characters",
    "numeric": "date/amount/identifier regex tokens extracted from reference text blocks and matched against predicted text tokens",
    "table": "reference HTML table grids (rowspan/colspan expanded) compared with predicted table grids; row/column counts, cell text, cell position, structural completeness",
    "formula": "reference LaTeX compared with predicted formula LaTeX on bbox-matched formula blocks; normalized whitespace and $ delimiters",
    "reading_order": "bbox-matched blocks: adjacent reference pairs preserved (standard) and all-pairs concordance (pairwise)",
    "coordinate": "type-agnostic greedy one-to-one bbox IoU >= 0.5 matching; out-of-bounds measured against page bounds",
    "performance": "wall clock seconds per document/page, provider (non-native) attempt calls, API cost when reported by providers, escalation count, cache hits",
}


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _write_json(path: Path, payload: Any) -> None:
    atomic_write(
        path,
        (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )


def load_benchmark_manifest(manifest_path: str | Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    manifest_file = Path(manifest_path).expanduser().resolve()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    samples = manifest.get("samples") if isinstance(manifest, dict) else manifest
    if not isinstance(samples, list) or not samples:
        raise ValueError("Benchmark manifest must contain a non-empty samples list")
    base = manifest_file.parent
    gt_root = manifest.get("ground_truth_root") if isinstance(manifest, dict) else None
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError("Each manifest sample must be an object")
        sample_id = str(sample.get("sample_id") or "")
        if not sample_id or sample_id in seen:
            raise ValueError("Each manifest sample needs a unique, non-empty sample_id")
        seen.add(sample_id)
        input_path = Path(sample["path"]).expanduser()
        if not input_path.is_absolute():
            input_path = base / input_path
        ground_truth_dir = _resolve_gt_dir(sample, base, gt_root)
        entries.append(
            {
                "sample_id": sample_id,
                "category": sample.get("category", "unspecified"),
                "input_path": input_path,
                "ground_truth_dir": ground_truth_dir,
                "source_note": sample.get("source_note"),
            }
        )
    return entries, manifest if isinstance(manifest, dict) else {}


def _resolve_gt_dir(
    sample: Mapping[str, Any], base: Path, gt_root: Any
) -> Path | None:
    direct = sample.get("ground_truth_dir")
    if isinstance(direct, str) and direct:
        candidate = Path(direct).expanduser()
        return candidate if candidate.is_absolute() else base / candidate
    key = sample.get("ground_truth")
    if isinstance(key, str) and key:
        if isinstance(gt_root, str) and gt_root:
            root = Path(gt_root).expanduser()
            root = root if root.is_absolute() else base / root
            return root / key
        candidate = Path(key).expanduser()
        return candidate if candidate.is_absolute() else base / candidate
    return None


def summarize_document(document: Mapping[str, Any]) -> dict[str, Any]:
    pages = [page for page in document.get("pages", []) if isinstance(page, Mapping)]
    attempts = [
        attempt
        for page in pages
        for attempt in page.get("processing_attempts", [])
        if isinstance(attempt, Mapping)
    ]
    provider_calls = sum(
        1 for attempt in attempts if attempt.get("provider") not in NATIVE_PROVIDER_NAMES
    )
    known_costs = [
        float(attempt["cost"])
        for attempt in attempts
        if isinstance(attempt.get("cost"), (int, float))
        and not isinstance(attempt.get("cost"), bool)
    ]
    unknown_cost_attempts = sum(
        1
        for attempt in attempts
        if attempt.get("provider") not in NATIVE_PROVIDER_NAMES
        and attempt.get("cost") is None
    )
    route_counts = Counter(str(page.get("route") or "unassigned") for page in pages)
    escalation_count = 0
    pages_needing_review = 0
    page_summaries: list[dict[str, Any]] = []
    for page in pages:
        trace = page.get("routing_trace") if isinstance(page.get("routing_trace"), Mapping) else {}
        escalations = trace.get("escalations") if isinstance(trace, Mapping) else []
        escalations = escalations if isinstance(escalations, list) else []
        escalation_count += len(escalations)
        quality = page.get("quality") if isinstance(page.get("quality"), Mapping) else {}
        report = (
            page.get("quality_report")
            if isinstance(page.get("quality_report"), Mapping)
            else {}
        )
        needs_review = bool(quality.get("needs_review")) or report.get(
            "recommended_action"
        ) not in {None, "accept"}
        if needs_review:
            pages_needing_review += 1
        page_summaries.append(
            {
                "page_number": page.get("page_number"),
                "route": page.get("route"),
                "status": page.get("status"),
                "quality_overall_status": report.get("overall_status"),
                "recommended_action": report.get("recommended_action"),
                "needs_review": needs_review,
                "hard_failures": list(report.get("hard_failures") or []),
                "warnings": list(report.get("warnings") or []),
                "escalation_count": len(escalations),
                "failure_types": dict(trace.get("failure_types") or {}),
                "provider_calls": sum(
                    1
                    for attempt in page.get("processing_attempts", [])
                    if isinstance(attempt, Mapping)
                    and attempt.get("provider") not in NATIVE_PROVIDER_NAMES
                ),
            }
        )
    return {
        "document_id": document.get("document", {}).get("document_id"),
        "document_status": document.get("document", {}).get("status"),
        "page_count": document.get("document", {}).get("page_count", len(pages)),
        "routes": dict(route_counts),
        "pages_completed": sum(page.get("status") == "completed" for page in pages),
        "pages_partial": sum(page.get("status") == "partial" for page in pages),
        "pages_failed": sum(page.get("status") == "failed" for page in pages),
        "provider_calls": provider_calls,
        "escalation_count": escalation_count,
        "pages_needing_review": pages_needing_review,
        "api_cost": sum(known_costs) if known_costs else None,
        "cost_known": unknown_cost_attempts == 0,
        "unknown_cost_attempts": unknown_cost_attempts,
        "pages": page_summaries,
    }


def _unavailable_score(ground_truth: SampleGroundTruth, reason: str) -> dict[str, Any]:
    return {
        "sample_id": ground_truth.sample_id,
        "ground_truth_status": ground_truth.status,
        "ground_truth_coverage": ground_truth.coverage,
        "ground_truth_unavailable_reason": ground_truth.unavailable_reason,
        "scoring_status": "not_available",
        "unavailable_reason": reason,
        "pages_scored": [],
        "pages_unavailable": sorted(ground_truth.pages),
        "metrics": {
            group: {"status": "not_available", "unavailable_reason": reason}
            for group in METRIC_GROUPS
        },
        "page_results": [],
    }


def run_benchmark(
    manifest_path: str | Path,
    result_dir: str | Path,
    *,
    modes: Sequence[str] = MODES,
    settings: Settings | None = None,
    providers: Mapping[str, Any] | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Run the selected modes on every sample and write V1.2 report artifacts."""

    unknown_modes = [mode for mode in modes if mode not in MODE_ROUTES]
    if unknown_modes:
        raise ValueError(f"Unsupported benchmark mode(s): {', '.join(unknown_modes)}")
    entries, manifest_meta = load_benchmark_manifest(manifest_path)
    config = settings or Settings.from_env()
    destination = Path(result_dir)
    runs_dir = destination / "runs"
    sample_results_dir = destination / "sample-results"
    provider_map = dict(providers) if providers is not None else None

    rows: list[dict[str, Any]] = []
    for entry in entries:
        gt_dir = entry["ground_truth_dir"]
        if gt_dir is not None and Path(gt_dir).is_dir():
            ground_truth = load_sample_ground_truth(gt_dir)
        else:
            ground_truth = SampleGroundTruth(
                sample_id=entry["sample_id"],
                status="not_provided",
                coverage=None,
                unavailable_reason="No readable ground-truth directory was provided for this sample",
            )
        for mode in modes:
            mode_route = MODE_ROUTES[mode]
            started = time.monotonic()
            engine_summary: dict[str, Any]
            score: dict[str, Any]
            error_type: str | None = None
            if not entry["input_path"].is_file():
                duration = 0.0
                error_type = "FileNotFoundError"
                engine_summary = {
                    "document_id": None,
                    "document_status": "failed",
                    "page_count": 0,
                    "error_type": error_type,
                    "provider_calls": 0,
                    "escalation_count": 0,
                    "pages_needing_review": 0,
                    "pages": [],
                }
                score = _unavailable_score(
                    ground_truth, "Input file is missing; sample was not processed"
                )
            else:
                try:
                    document = run_document(
                        entry["input_path"],
                        runs_dir / mode,
                        settings=config,
                        providers=provider_map,
                        resume=resume,
                        route_override=mode_route,
                    )
                    duration = time.monotonic() - started
                    engine_summary = summarize_document(document)
                    score = score_sample(
                        document,
                        ground_truth,
                        duration_seconds=duration,
                        pages_attempted=document.get("document", {}).get("page_count"),
                    )
                except Exception as exc:  # pragma: no cover - defensive path
                    duration = time.monotonic() - started
                    error_type = type(exc).__name__
                    engine_summary = {
                        "document_id": None,
                        "document_status": "failed",
                        "page_count": 0,
                        "error_type": error_type,
                        "provider_calls": 0,
                        "escalation_count": 0,
                        "pages_needing_review": 0,
                        "pages": [],
                    }
                    score = _unavailable_score(
                        ground_truth, f"Engine run failed with {error_type}"
                    )
            row = {
                "sample_id": entry["sample_id"],
                "category": entry["category"],
                "mode": mode,
                "duration_seconds": round(duration, 6),
                "error_type": error_type,
                "ground_truth_status": ground_truth.status,
                "engine": engine_summary,
                "scoring": score,
            }
            rows.append(row)
            _write_json(
                sample_results_dir / entry["sample_id"] / f"{mode}.json",
                row,
            )

    mode_summaries = {
        mode: aggregate_mode(mode, [row for row in rows if row["mode"] == mode])
        for mode in modes
    }
    report = build_report(
        manifest_path=manifest_path,
        entries=entries,
        modes=list(modes),
        mode_summaries=mode_summaries,
        rows=rows,
        manifest_meta=manifest_meta,
    )
    provider_comparison = build_provider_comparison(mode_summaries, modes)
    routing_analysis = build_routing_analysis(rows, mode_summaries, modes)
    report["provider_comparison"] = provider_comparison
    report["routing_analysis"] = routing_analysis
    _write_json(destination / "report.json", report)
    _write_json(destination / "provider-comparison.json", provider_comparison)
    _write_json(destination / "routing-analysis.json", routing_analysis)
    atomic_write(
        destination / "report.md",
        render_report_markdown(report).encode("utf-8"),
    )
    return report


def _measured_entries(
    rows: list[dict[str, Any]], group: str
) -> list[dict[str, Any]]:
    # ``partial`` entries carry honestly-scoped subsets (e.g. GT tables without
    # HTML); they are pooled with their own reduced status instead of being
    # dropped, so partial coverage is visible in the mode summary.
    return [
        row["scoring"]["metrics"][group]
        for row in rows
        if row["scoring"].get("metrics", {}).get(group, {}).get("status")
        in {"measured", "partial"}
    ]


def _weighted(values: list[tuple[float | None, float]]) -> float | None:
    usable = [(value, weight) for value, weight in values if value is not None and weight > 0]
    if not usable:
        return None
    total_weight = sum(weight for _, weight in usable)
    return sum(value * weight for value, weight in usable) / total_weight


def aggregate_mode(mode: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored_rows = [row for row in rows if row["scoring"].get("scoring_status") == "scored"]
    summary: dict[str, Any] = {
        "mode": mode,
        "samples_total": len(rows),
        "samples_scored": len(scored_rows),
        "samples_unavailable": len(rows) - len(scored_rows),
        "samples_ground_truth_statuses": dict(
            Counter(row["ground_truth_status"] for row in rows)
        ),
        "engine": {
            "documents_completed": sum(
                row["engine"].get("document_status") == "completed" for row in rows
            ),
            "documents_partial": sum(
                row["engine"].get("document_status") == "partial" for row in rows
            ),
            "documents_failed": sum(
                row["engine"].get("document_status") == "failed" for row in rows
            ),
            "pages_total": sum(int(row["engine"].get("page_count") or 0) for row in rows),
        },
        "metrics": {},
    }
    metrics = summary["metrics"]

    # Text
    text_entries = _measured_entries(rows, "text")
    char_errors = sum(int(entry.get("character_errors") or 0) for entry in text_entries)
    reference_chars = sum(int(entry.get("reference_characters") or 0) for entry in text_entries)
    matched_chars = sum(int(entry.get("matched_reference_chars") or 0) for entry in text_entries)
    word_errors = sum(int(entry.get("word_errors") or 0) for entry in text_entries)
    reference_words = sum(int(entry.get("reference_words") or 0) for entry in text_entries)
    metrics["text"] = {
        "status": "measured" if reference_chars else "not_available",
        "samples_measured": len(text_entries),
        "cer": char_errors / reference_chars if reference_chars else None,
        "character_errors": char_errors if reference_chars else None,
        "reference_characters": reference_chars if reference_chars else None,
        "text_completeness": matched_chars / reference_chars if reference_chars else None,
        "wer": word_errors / reference_words if reference_words else None,
        "word_errors": word_errors if reference_words else None,
        "reference_words": reference_words if reference_words else None,
        "method": METRIC_METHODS["text"],
        "unavailable_reason": None
        if reference_chars
        else "No sample in this mode has a scorable text reference",
    }

    # Numeric
    numeric_entries = _measured_entries(rows, "numeric")
    pooled: dict[str, dict[str, int]] = {
        category: {"gt_tokens": 0, "pred_tokens": 0, "matched_gt": 0, "matched_pred": 0}
        for category in ("date", "amount", "identifier")
    }
    for entry in numeric_entries:
        for category, counts in (entry.get("counts") or {}).items():
            if category not in pooled or not isinstance(counts, Mapping):
                continue
            for key in pooled[category]:
                pooled[category][key] += int(counts.get(key) or 0)
    total_gt = sum(item["gt_tokens"] for item in pooled.values())
    total_pred = sum(item["pred_tokens"] for item in pooled.values())
    total_matched_gt = sum(item["matched_gt"] for item in pooled.values())
    total_matched_pred = sum(item["matched_pred"] for item in pooled.values())
    numeric_recall = total_matched_gt / total_gt if total_gt else None
    numeric_precision = total_matched_pred / total_pred if total_pred else None
    numeric_metric: dict[str, Any] = {
        "status": "measured" if total_gt else "not_available",
        "samples_measured": len(numeric_entries),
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
        "counts": pooled if total_gt else {},
        "method": METRIC_METHODS["numeric"],
        "unavailable_reason": None
        if total_gt
        else "No numeric tokens were found in the available reference text",
    }
    for category, counts in pooled.items():
        category_recall = (
            counts["matched_gt"] / counts["gt_tokens"] if counts["gt_tokens"] else None
        )
        category_precision = (
            counts["matched_pred"] / counts["pred_tokens"] if counts["pred_tokens"] else None
        )
        numeric_metric[f"{category}_accuracy"] = category_recall
        numeric_metric[f"{category}_precision"] = category_precision
        numeric_metric[f"{category}_f1"] = (
            2 * category_precision * category_recall / (category_precision + category_recall)
            if category_precision is not None
            and category_recall is not None
            and category_precision + category_recall
            else None
        )
    metrics["numeric"] = numeric_metric

    # Tables
    table_entries = _measured_entries(rows, "table")
    tables_scored = sum(int(entry.get("tables_scored") or 0) for entry in table_entries)
    tables_expected = sum(int(entry.get("tables_expected") or 0) for entry in table_entries)
    tables_matched = sum(int(entry.get("tables_matched") or 0) for entry in table_entries)
    cells_expected = sum(int(entry.get("cells_expected") or 0) for entry in table_entries)
    table_statuses = {entry.get("status") for entry in table_entries}
    metrics["table"] = {
        "status": (
            "measured"
            if tables_scored and "partial" not in table_statuses
            else ("partial" if tables_scored else "not_available")
        ),
        "samples_measured": len(table_entries),
        "tables_expected": tables_expected,
        "tables_matched": tables_matched,
        "table_match_rate": tables_matched / tables_scored if tables_scored else None,
        "tables_scored": tables_scored,
        "row_count_accuracy": _weighted(
            [(entry.get("row_count_accuracy"), float(entry.get("tables_scored") or 0)) for entry in table_entries]
        ),
        "column_count_accuracy": _weighted(
            [(entry.get("column_count_accuracy"), float(entry.get("tables_scored") or 0)) for entry in table_entries]
        ),
        "cell_recognition_accuracy": (
            sum(int(entry.get("cells_recognized") or 0) for entry in table_entries) / cells_expected
            if cells_expected
            else None
        ),
        "cell_position_match_rate": (
            sum(int(entry.get("positions_correct") or 0) for entry in table_entries) / cells_expected
            if cells_expected
            else None
        ),
        "structure_complete_rate": _weighted(
            [(entry.get("structure_complete_rate"), float(entry.get("tables_scored") or 0)) for entry in table_entries]
        ),
        "method": METRIC_METHODS["table"],
        "unavailable_reason": None
        if tables_scored
        else "No sample in this mode has scorable ground-truth table structure (HTML)",
    }

    # Formulas
    formula_entries = _measured_entries(rows, "formula")
    latex_expected = sum(int(entry.get("formulas_with_latex") or 0) for entry in formula_entries)
    formulas_matched = sum(int(entry.get("formulas_matched") or 0) for entry in formula_entries)
    formulas_exact = sum(int(entry.get("formulas_exact") or 0) for entry in formula_entries)
    formulas_incorrect = sum(
        int(entry.get("formulas_incorrect") or 0) for entry in formula_entries
    )
    formula_statuses = {entry.get("status") for entry in formula_entries}
    if not formula_entries:
        formula_status = "not_available"
    elif latex_expected == 0:
        formula_status = "partial"
    else:
        formula_status = "partial" if "partial" in formula_statuses else "measured"
    metrics["formula"] = {
        "status": formula_status,
        "samples_measured": len(formula_entries),
        "formulas_expected": sum(
            int(entry.get("formulas_expected") or 0) for entry in formula_entries
        ),
        "formulas_with_latex": latex_expected if latex_expected else None,
        "formulas_matched": formulas_matched,
        "formulas_missing": sum(
            int(entry.get("formulas_missing") or 0) for entry in formula_entries
        ),
        "formulas_exact": formulas_exact,
        "formulas_incorrect": formulas_incorrect,
        "formulas_extra": sum(
            int(entry.get("formulas_extra") or 0) for entry in formula_entries
        ),
        "exact_match_rate": formulas_exact / latex_expected if latex_expected else None,
        "recall": formulas_matched / latex_expected if latex_expected else None,
        "precision": formulas_exact / formulas_matched if formulas_matched else None,
        "structure_error_rate": (
            formulas_incorrect / latex_expected if latex_expected else None
        ),
        "method": METRIC_METHODS["formula"],
        "unavailable_reason": None
        if latex_expected
        else "No sample in this mode has ground-truth formula LaTeX annotations",
    }

    # Reading order
    reading_entries = _measured_entries(rows, "reading_order")
    pairs_expected = sum(int(entry.get("pairs_expected") or 0) for entry in reading_entries)
    adjacent_expected = sum(int(entry.get("adjacent_expected") or 0) for entry in reading_entries)
    gt_regions_total = sum(int(entry.get("gt_regions_total") or 0) for entry in reading_entries)
    predicted_regions_total = sum(
        int(entry.get("predicted_regions_total") or 0) for entry in reading_entries
    )
    matched_regions = sum(int(entry.get("matched_regions") or 0) for entry in reading_entries)
    metrics["reading_order"] = {
        "status": "measured" if pairs_expected else "not_available",
        "samples_measured": len(reading_entries),
        "gt_regions_total": gt_regions_total,
        "predicted_regions_total": predicted_regions_total,
        "matched_regions": matched_regions,
        "region_match_recall": (
            matched_regions / gt_regions_total if gt_regions_total else None
        ),
        "region_match_precision": (
            matched_regions / predicted_regions_total if predicted_regions_total else None
        ),
        "standard_reading_order_match_rate": (
            sum(int(entry.get("adjacent_preserved") or 0) for entry in reading_entries)
            / adjacent_expected
            if adjacent_expected
            else None
        ),
        "adjacent_order_accuracy": (
            sum(int(entry.get("adjacent_preserved") or 0) for entry in reading_entries)
            / adjacent_expected
            if adjacent_expected
            else None
        ),
        "pairwise_order_accuracy": (
            sum(int(entry.get("pairs_concordant") or 0) for entry in reading_entries)
            / pairs_expected
            if pairs_expected
            else None
        ),
        "pairs_evaluated": pairs_expected if pairs_expected else None,
        "method": METRIC_METHODS["reading_order"],
        "unavailable_reason": None
        if pairs_expected
        else "No sample in this mode has enough bbox-matched reading-order blocks",
    }

    # Coordinates
    coordinate_entries = _measured_entries(rows, "coordinate")
    expected_regions = sum(int(entry.get("expected_regions") or 0) for entry in coordinate_entries)
    predicted_blocks = sum(int(entry.get("predicted_blocks") or 0) for entry in coordinate_entries)
    matched_regions = sum(int(entry.get("matched_regions") or 0) for entry in coordinate_entries)
    iou_sum = sum(float(entry.get("iou_sum") or 0.0) for entry in coordinate_entries)
    out_of_bounds_count = sum(int(entry.get("out_of_bounds_count") or 0) for entry in coordinate_entries)
    checked_boxes = sum(int(entry.get("checked_boxes") or 0) for entry in coordinate_entries)
    if expected_regions:
        precision = matched_regions / predicted_blocks if predicted_blocks else 0.0
        recall = matched_regions / expected_regions
        bbox_f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    else:
        precision = recall = bbox_f1 = None
    metrics["coordinate"] = {
        "status": "measured" if expected_regions else "not_available",
        "samples_measured": len(coordinate_entries),
        "bbox_mean_iou": iou_sum / matched_regions if matched_regions else None,
        "bbox_precision": precision,
        "bbox_recall": recall,
        "bbox_f1": bbox_f1,
        "out_of_bounds_rate": (
            out_of_bounds_count / checked_boxes if checked_boxes else 0.0
        ),
        "expected_regions": expected_regions if expected_regions else None,
        "predicted_blocks": predicted_blocks if expected_regions else None,
        "matched_regions": matched_regions if expected_regions else None,
        "method": METRIC_METHODS["coordinate"],
        "unavailable_reason": None
        if expected_regions
        else "No sample in this mode has ground-truth regions with bbox",
    }

    # Performance
    total_pages = sum(int(row["engine"].get("page_count") or 0) for row in rows)
    total_seconds = sum(float(row.get("duration_seconds") or 0.0) for row in rows)
    known_documents = [
        row
        for row in rows
        if row["engine"].get("document_status") != "failed"
    ]
    cost_known_all = all(bool(row["engine"].get("cost_known", True)) for row in known_documents)
    api_cost = (
        sum(float(row["engine"].get("api_cost") or 0.0) for row in known_documents)
        if cost_known_all
        else None
    )
    provider_calls = sum(int(row["engine"].get("provider_calls") or 0) for row in rows)
    escalation_count = sum(int(row["engine"].get("escalation_count") or 0) for row in rows)
    # Cache hits are exposed by per-sample score performance metrics.
    cache_hit_pages = 0
    for row in rows:
        performance = row["scoring"].get("metrics", {}).get("performance", {})
        cache_hit_pages += int(performance.get("cache_hits") or 0)
    metrics["performance"] = {
        "status": "measured",
        "samples_measured": len(rows),
        "documents": len(rows),
        "pages": total_pages,
        "total_document_seconds": total_seconds,
        "document_seconds": total_seconds / len(rows) if rows else None,
        "page_seconds": total_seconds / total_pages if total_pages else None,
        "provider_calls": provider_calls,
        "provider_calls_per_document": provider_calls / len(rows) if rows else None,
        "api_cost": api_cost,
        "cost_known": cost_known_all,
        "escalation_count": escalation_count,
        "escalations_per_document": escalation_count / len(rows) if rows else None,
        "cache_hits": cache_hit_pages,
        "cache_hit_rate": cache_hit_pages / total_pages if total_pages else 0.0,
        "method": METRIC_METHODS["performance"],
    }
    summary["pages_needing_review"] = sum(
        int(row["engine"].get("pages_needing_review") or 0) for row in rows
    )
    return summary


def _best_mode(
    mode_summaries: Mapping[str, Mapping[str, Any]],
    capability: str,
    metric: str,
    *,
    lower_is_better: bool = False,
) -> dict[str, Any]:
    values: dict[str, float | None] = {}
    for mode, summary in mode_summaries.items():
        value = summary.get("metrics", {}).get(capability, {}).get(metric)
        values[mode] = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    candidates = {mode: value for mode, value in values.items() if value is not None}
    best_mode = None
    tie = False
    if candidates:
        best_mode = (
            min(candidates, key=lambda mode: candidates[mode])
            if lower_is_better
            else max(candidates, key=lambda mode: candidates[mode])
        )
        best_value = candidates[best_mode]
        # An all-zero (or otherwise all-equal) metric cannot rank engines:
        # declaring any mode "best" at 0.0 would fabricate a capability
        # signal that no ground truth supports.
        tie = all(value == best_value for value in candidates.values())
        if tie:
            best_mode = None
    return {
        "capability": capability,
        "metric": metric,
        "preference": "lower_is_better" if lower_is_better else "higher_is_better",
        "values": values,
        "best_mode": best_mode,
        "best_value": candidates.get(best_mode) if best_mode else None,
        "tie": tie,
        "tie_note": (
            "All measured values are equal, so no best engine can be selected "
            "from this metric."
        )
        if tie
        else None,
    }


def build_provider_comparison(
    mode_summaries: Mapping[str, Mapping[str, Any]], modes: Sequence[str]
) -> dict[str, Any]:
    single_modes = [mode for mode in ("native_only", "paddle_only", "mineru_only") if mode in modes]
    subset = {mode: mode_summaries[mode] for mode in single_modes}
    comparisons = {
        "text": _best_mode(subset, "text", "cer", lower_is_better=True),
        "table": _best_mode(subset, "table", "cell_recognition_accuracy"),
        "formula": _best_mode(subset, "formula", "exact_match_rate"),
        "reading_order": _best_mode(subset, "reading_order", "pairwise_order_accuracy"),
        "coordinate": _best_mode(subset, "coordinate", "bbox_f1"),
        "performance": _best_mode(subset, "performance", "page_seconds", lower_is_better=True),
    }
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "generated_at": _now(),
        "modes_compared": single_modes,
        "comparisons": comparisons,
        "notes": [
            "Values are pooled only over samples with applicable ground truth in each mode.",
            "null means the metric could not be computed from the available annotations and is never replaced by provider confidence.",
        ],
    }


def build_routing_analysis(
    rows: list[dict[str, Any]],
    mode_summaries: Mapping[str, Mapping[str, Any]],
    modes: Sequence[str],
) -> dict[str, Any]:
    smart_rows = [row for row in rows if row["mode"] == "smart_routing"]
    smart_metrics = (
        mode_summaries.get("smart_routing", {}).get("metrics", {})
        if "smart_routing" in modes
        else {}
    )
    single_modes = [mode for mode in ("native_only", "paddle_only", "mineru_only") if mode in modes]
    improvements: dict[str, Any] = {}
    for capability, metric, lower in (
        ("text", "cer", True),
        ("table", "cell_recognition_accuracy", False),
        ("formula", "exact_match_rate", False),
        ("reading_order", "pairwise_order_accuracy", False),
        ("coordinate", "bbox_f1", False),
    ):
        smart_value = smart_metrics.get(capability, {}).get(metric)
        best_mode = None
        best_value = None
        for mode in single_modes:
            value = mode_summaries.get(mode, {}).get("metrics", {}).get(capability, {}).get(metric)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            if best_value is None or (value < best_value if lower else value > best_value):
                best_value = value
                best_mode = mode
        delta = None
        if isinstance(smart_value, (int, float)) and isinstance(best_value, (int, float)):
            delta = (smart_value - best_value) * (-1 if lower else 1)
        improvements[capability] = {
            "metric": metric,
            "smart_routing_value": smart_value,
            "best_single_engine_mode": best_mode,
            "best_single_engine_value": best_value,
            "smart_routing_advantage": delta,
            "improved_over_best_single_engine": (
                bool(delta > 0) if delta is not None else None
            ),
        }

    smart_perf = smart_metrics.get("performance", {})
    single_perf = {
        mode: mode_summaries.get(mode, {}).get("metrics", {}).get("performance", {})
        for mode in single_modes
    }
    pages_needing_review = [
        {
            "sample_id": row["sample_id"],
            "mode": row["mode"],
            "pages": [
                page
                for page in row["engine"].get("pages", [])
                if page.get("needs_review")
            ],
        }
        for row in smart_rows
        if any(page.get("needs_review") for page in row["engine"].get("pages", []))
    ]
    route_distribution: Counter[str] = Counter()
    failure_totals: Counter[str] = Counter()
    escalation_count = 0
    for row in smart_rows:
        for page in row["engine"].get("pages", []):
            route_distribution[str(page.get("route"))] += 1
            escalation_count += int(page.get("escalation_count") or 0)
            for failure_type, count in (page.get("failure_types") or {}).items():
                failure_totals[failure_type] += int(count)
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "routing_rules_version": ROUTING_RULES_VERSION,
        "generated_at": _now(),
        "smart_routing": {
            "samples": len(smart_rows),
            "route_distribution": dict(route_distribution),
            "escalation_count": escalation_count,
            "failure_type_totals": dict(failure_totals),
            "metrics": smart_metrics,
        },
        "single_engine_metrics": {
            mode: mode_summaries.get(mode, {}).get("metrics", {}) for mode in single_modes
        },
        "smart_routing_vs_best_single_engine": improvements,
        "cost_and_time": {
            "smart_routing": {
                "page_seconds": smart_perf.get("page_seconds"),
                "provider_calls": smart_perf.get("provider_calls"),
                "api_cost": smart_perf.get("api_cost"),
                "cost_known": smart_perf.get("cost_known"),
                "escalation_count": smart_perf.get("escalation_count"),
            },
            "single_engine": {
                mode: {
                    "page_seconds": performance.get("page_seconds"),
                    "provider_calls": performance.get("provider_calls"),
                    "api_cost": performance.get("api_cost"),
                    "cost_known": performance.get("cost_known"),
                }
                for mode, performance in single_perf.items()
            },
        },
        "pages_needing_review": pages_needing_review,
    }


def build_report(
    *,
    manifest_path: str | Path,
    entries: list[dict[str, Any]],
    modes: list[str],
    mode_summaries: Mapping[str, Mapping[str, Any]],
    rows: list[dict[str, Any]],
    manifest_meta: Mapping[str, Any],
) -> dict[str, Any]:
    comparison = build_provider_comparison(mode_summaries, modes)
    routing = build_routing_analysis(rows, mode_summaries, modes)
    comparison_caps = comparison["comparisons"]
    answers = {
        "q1_best_text_engine": comparison_caps["text"],
        "q2_best_table_engine": comparison_caps["table"],
        "q3_best_formula_engine": comparison_caps["formula"],
        "q4_best_reading_order_engine": comparison_caps["reading_order"],
        "q5_smart_routing_vs_single_engine": routing["smart_routing_vs_best_single_engine"],
        "q6_cost_savings": routing["cost_and_time"],
        "q7_pages_needing_human_review": routing["pages_needing_review"],
        "q8_ground_truth_limitations": [
            {
                "sample_id": entry["sample_id"],
                "ground_truth_status": row["ground_truth_status"],
                "scoring_status": row["scoring"].get("scoring_status"),
                "unavailable_reason": row["scoring"].get("unavailable_reason"),
            }
            for entry in entries
            for row in [
                next(
                    (
                        item
                        for item in rows
                        if item["sample_id"] == entry["sample_id"]
                        and item["mode"] == modes[0]
                    ),
                    None,
                )
            ]
            if row is not None and row["scoring"].get("scoring_status") != "scored"
        ],
    }
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "benchmark_policy_version": "1.0.0",
        "generated_at": _now(),
        "manifest": str(Path(manifest_path).expanduser().resolve()),
        "manifest_metadata": dict(manifest_meta),
        "sample_count": len(entries),
        "modes": modes,
        "ground_truth_provenance": {
            "samples": [
                {
                    "sample_id": entry["sample_id"],
                    "ground_truth_status": row["ground_truth_status"],
                    "ground_truth_coverage": row["scoring"].get("ground_truth_coverage"),
                    "ground_truth_unavailable_reason": row["scoring"].get(
                        "ground_truth_unavailable_reason"
                    ),
                }
                for entry in entries
                for row in [next(item for item in rows if item["sample_id"] == entry["sample_id"])]
            ],
            "rules": [
                "Ground truth is read from the supplied annotation directories only.",
                "OCR engine output is never used as ground truth.",
                "Missing annotations stay not_available and are excluded from denominators.",
            ],
        },
        "mode_summaries": {mode: mode_summaries[mode] for mode in modes},
        "answers": answers,
        "samples": [
            {
                "sample_id": row["sample_id"],
                "mode": row["mode"],
                "category": row["category"],
                "duration_seconds": row["duration_seconds"],
                "error_type": row["error_type"],
                "ground_truth_status": row["ground_truth_status"],
                "scoring_status": row["scoring"].get("scoring_status"),
                "scoring_unavailable_reason": row["scoring"].get("unavailable_reason"),
                "engine": row["engine"],
                "metrics": row["scoring"].get("metrics"),
            }
            for row in rows
        ],
    }


def _format_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_report_markdown(report: Mapping[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# PDF Recognition Engine V1.2 Benchmark Report")
    lines.append("")
    lines.append(f"- Benchmark version: `{report['benchmark_version']}`")
    lines.append(f"- Generated: `{report['generated_at']}`")
    lines.append(f"- Samples: {report['sample_count']}")
    lines.append(f"- Modes: {', '.join(report['modes'])}")
    lines.append("")
    lines.append("## Metric matrix (pooled over samples with applicable ground truth)")
    lines.append("")
    rows_spec = [
        ("Text CER", "text", "cer"),
        ("Text completeness", "text", "text_completeness"),
        ("WER", "text", "wer"),
        ("Numeric field accuracy", "numeric", "numeric_field_accuracy"),
        ("Table row accuracy", "table", "row_count_accuracy"),
        ("Table cell accuracy", "table", "cell_recognition_accuracy"),
        ("Table cell position", "table", "cell_position_match_rate"),
        ("Formula exact match", "formula", "exact_match_rate"),
        ("Formula structure error", "formula", "structure_error_rate"),
        ("Reading order pairwise", "reading_order", "pairwise_order_accuracy"),
        ("Reading order standard", "reading_order", "standard_reading_order_match_rate"),
        ("BBox F1", "coordinate", "bbox_f1"),
        ("BBox mean IoU", "coordinate", "bbox_mean_iou"),
        ("Out-of-bounds rate", "coordinate", "out_of_bounds_rate"),
        ("Page seconds", "performance", "page_seconds"),
        ("Provider calls", "performance", "provider_calls"),
        ("Escalations", "performance", "escalation_count"),
        ("API cost", "performance", "api_cost"),
    ]
    header = "| Metric | " + " | ".join(report["modes"]) + " |"
    lines.append(header)
    lines.append("| --- | " + " | ".join("---" for _ in report["modes"]) + " |")
    for label, group, metric in rows_spec:
        values = []
        for mode in report["modes"]:
            value = (
                report["mode_summaries"]
                .get(mode, {})
                .get("metrics", {})
                .get(group, {})
                .get(metric)
            )
            values.append(_format_value(value))
        lines.append(f"| {label} | " + " | ".join(values) + " |")
    lines.append("")
    lines.append("## Answers to benchmark questions")
    lines.append("")
    for label, key in (
        ("text", "q1_best_text_engine"),
        ("table", "q2_best_table_engine"),
        ("formula", "q3_best_formula_engine"),
        ("reading_order", "q4_best_reading_order_engine"),
    ):
        item = report["answers"][key]
        lines.append(
            f"- **Best {label} engine**: {item['best_mode']} "
            f"({item['metric']}={_format_value(item['best_value'])})"
        )
    lines.append("")
    lines.append("### Smart routing vs best single engine")
    lines.append("")
    for capability, item in report["answers"]["q5_smart_routing_vs_single_engine"].items():
        lines.append(
            f"- {capability}: smart={_format_value(item['smart_routing_value'])} "
            f"best single={item['best_single_engine_mode']} "
            f"({_format_value(item['best_single_engine_value'])}), "
            f"advantage={_format_value(item['smart_routing_advantage'])}"
        )
    lines.append("")
    lines.append("### Cost and time")
    lines.append("")
    lines.append("```json")
    lines.append(json.dumps(report["answers"]["q6_cost_savings"], ensure_ascii=False, indent=2))
    lines.append("```")
    lines.append("")
    lines.append("### Pages needing review")
    lines.append("")
    review = report["answers"]["q7_pages_needing_human_review"]
    if not review:
        lines.append("- None recorded by the quality evaluator.")
    else:
        for item in review:
            pages = ", ".join(str(page.get("page_number")) for page in item["pages"])
            lines.append(f"- {item['sample_id']} ({item['mode']}): pages {pages}")
    lines.append("")
    lines.append("### Ground truth limitations")
    lines.append("")
    limitations = report["answers"]["q8_ground_truth_limitations"]
    if not limitations:
        lines.append("- All samples in smart routing scored against available annotations.")
    else:
        for item in limitations:
            lines.append(
                f"- {item['sample_id']}: status={item['ground_truth_status']}, "
                f"scoring={item['scoring_status']} — {item['unavailable_reason']}"
            )
    lines.append("")
    lines.append("### Method notes")
    lines.append("")
    for name, method in METRIC_METHODS.items():
        lines.append(f"- **{name}**: {method}")
    lines.append("")
    lines.append(
        "Provider confidence values are never treated as recognition accuracy; every metric "
        "is computed against supplied annotations. Missing annotations are reported as not_available."
    )
    lines.append("")
    return "\n".join(lines)
