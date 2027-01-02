"""V1.2 benchmark: metric primitives, ground truth handling, four-mode report."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.benchmark_gt import (
    GroundTruthBlock,
    GroundTruthPage,
    SampleGroundTruth,
    load_sample_ground_truth,
)
from pdf_recognition_engine.benchmark_metrics import (
    bbox_iou,
    compare_tables,
    levenshtein_distance,
    normalize_latex,
    numeric_metrics,
    pairwise_order_metrics,
    parse_html_table,
    predicted_table,
    text_metrics,
)
from pdf_recognition_engine.benchmark_v12 import (
    MODES,
    render_report_markdown,
    run_benchmark,
)
from pdf_recognition_engine.benchmark_v12_scoring import score_sample
from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.providers.base import ProviderResult


def _write_gt(root: Path, status: str, pages: list[dict], *, coverage: str = "synthetic") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "annotation_status.json").write_text(
        json.dumps(
            {
                "sample_id": root.name,
                "ground_truth_status": status,
                "ground_truth_source": "unit-test synthetic reference",
                "coverage": coverage,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if pages is not None:
        (root / "text.json").write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
    return root


def _native_pdf(path: Path, text: str = "Hello 2024-01-15") -> None:
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_text((45, 75), text, fontsize=12)
    document.save(path)
    document.close()


class FakePaddle:
    provider_name = "paddleocr"

    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        self.calls += 1
        return ProviderResult(
            provider="paddleocr",
            model_sku="PP-OCRv6",
            api_version="api/v2",
            blocks=[
                {
                    "block_id": "p1_b1",
                    "type": "paragraph",
                    "text": self.text,
                    "bbox": [40, 60, 300, 90],
                    "reading_order": 1,
                    "provider": "paddleocr",
                    "warnings": [],
                }
            ],
            cost=0.001,
            status="success",
        )


class FakeMinerU:
    provider_name = "mineru"

    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        self.calls += 1
        return ProviderResult(
            provider="mineru",
            model_sku="vlm",
            api_version="api/v4",
            blocks=[
                {
                    "block_id": "p1_b1",
                    "type": "paragraph",
                    "text": self.text,
                    "bbox": [40, 60, 300, 90],
                    "reading_order": 1,
                    "provider": "mineru",
                    "warnings": [],
                }
            ],
            cost=0.002,
            status="success",
        )


def test_text_metric_primitives_are_exact_and_traceable() -> None:
    assert levenshtein_distance("kitten", "sitting") == 3
    assert levenshtein_distance("", "abc") == 3
    assert levenshtein_distance("abc", "") == 3
    assert levenshtein_distance("same", "same") == 0
    assert levenshtein_distance("中文识别", "中文识別") == 1

    metrics = text_metrics("abcd", "abxd")
    assert metrics["character_errors"] == 1
    assert metrics["reference_characters"] == 4
    assert metrics["cer"] == 0.25
    assert metrics["text_completeness"] == 0.75
    assert metrics["reference_words"] == 1
    assert metrics["wer"] == 1.0

    identical = text_metrics("The quick brown fox", "The quick brown fox")
    assert identical["cer"] == 0.0
    assert identical["text_completeness"] == 1.0
    assert identical["wer"] == 0.0


def test_numeric_metric_extracts_dates_amounts_and_identifiers() -> None:
    reference = "日期 2024-01-15 金额 ¥1,000 编号 AB-123 代码 X9Z"
    hypothesis = "日期 2024-01-16 金额 ¥1,000 编号 AB-123"
    metrics = numeric_metrics(reference, hypothesis)
    assert metrics["counts"]["date"]["gt_tokens"] == 1
    assert metrics["counts"]["date"]["matched_gt"] == 0
    assert metrics["date_accuracy"] == 0.0
    assert metrics["amount_accuracy"] == 1.0
    assert metrics["counts"]["identifier"]["gt_tokens"] == 2
    assert metrics["counts"]["identifier"]["matched_gt"] == 1
    assert metrics["identifier_accuracy"] == 0.5
    assert metrics["gt_tokens"] == 4
    assert metrics["numeric_field_accuracy"] == 0.5

    empty = numeric_metrics("no numbers here", "still none")
    assert empty["numeric_field_accuracy"] is None
    assert empty["date_accuracy"] is None


def test_table_html_parsing_handles_spans_and_compares_cells() -> None:
    reference = parse_html_table(
        '<table><tr><th rowspan="2">A</th><th colspan="2">B</th></tr>'
        "<tr><td>C</td><td>D</td></tr></table>"
    )
    assert reference["row_count"] == 2
    assert reference["column_count"] == 3
    assert reference["grid"][(0, 0)] == "A"
    assert reference["grid"][(1, 0)] == "A"
    assert reference["grid"][(0, 1)] == "B"
    assert reference["grid"][(0, 2)] == "B"
    assert reference["grid"][(1, 1)] == "C"
    assert reference["grid"][(1, 2)] == "D"

    exact = predicted_table(
        {
            "row_count": 2,
            "column_count": 3,
            "cells": [
                {"row_index": 0, "column_index": 0, "row_span": 2, "column_span": 1, "text": "A"},
                {"row_index": 0, "column_index": 1, "row_span": 1, "column_span": 2, "text": "B"},
                {"row_index": 1, "column_index": 1, "row_span": 1, "column_span": 1, "text": "C"},
                {"row_index": 1, "column_index": 2, "row_span": 1, "column_span": 1, "text": "D"},
            ],
        }
    )
    comparison = compare_tables(reference, exact)
    assert comparison == {
        "row_count_correct": True,
        "column_count_correct": True,
        "cells_expected": 6,
        "cells_recognized": 6,
        "positions_correct": 6,
        "structure_complete": True,
    }

    wrong = predicted_table(
        {
            "row_count": 1,
            "column_count": 2,
            "cells": [
                {"row_index": 0, "column_index": 0, "row_span": 1, "column_span": 1, "text": "A"},
                {"row_index": 0, "column_index": 1, "row_span": 1, "column_span": 1, "text": "B"},
            ],
        }
    )
    comparison = compare_tables(reference, wrong)
    assert comparison["row_count_correct"] is False
    assert comparison["column_count_correct"] is False
    assert comparison["cells_recognized"] == 2
    assert comparison["structure_complete"] is False


def test_formula_normalization_order_and_iou_metrics() -> None:
    assert normalize_latex(" $$\n E = mc^2 \n$$ ") == "E = mc^2"
    assert normalize_latex(None) == ""

    order = pairwise_order_metrics([1, 2, 3], [1, 3, 2])
    assert order["pairs_expected"] == 3
    assert order["pairs_concordant"] == 2
    assert order["adjacent_expected"] == 2
    assert order["adjacent_preserved"] == 1

    assert bbox_iou([0, 0, 10, 10], [0, 0, 10, 10]) == 1.0
    assert bbox_iou([0, 0, 10, 10], [0, 0, 10, 5]) == 0.5
    assert bbox_iou([0, 0, 10, 10], [20, 20, 30, 30]) == 0.0


def test_ground_truth_loader_marks_unavailable_and_missing_references(tmp_path: Path) -> None:
    unavailable_dir = _write_gt(
        tmp_path / "gt_unavailable", "unavailable", [{"page_number": 1, "text_blocks": []}],
        coverage="text annotations missing; must be transcribed by a human",
    )
    unavailable = load_sample_ground_truth(unavailable_dir)
    assert unavailable.status == "unavailable"
    assert not unavailable.available
    assert unavailable.unavailable_reason
    assert unavailable.has_text_reference is False

    missing_text_dir = tmp_path / "gt_missing_text"
    missing_text_dir.mkdir()
    (missing_text_dir / "annotation_status.json").write_text(
        json.dumps({"sample_id": "m", "ground_truth_status": "source_verified", "coverage": "c"}),
        encoding="utf-8",
    )
    missing = load_sample_ground_truth(missing_text_dir)
    assert missing.status == "source_verified"
    assert missing.available is False
    assert "No page-level reference data" in (missing.unavailable_reason or "")

    page_dir = _write_gt(
        tmp_path / "gt_page",
        "source_verified",
        {
            "sample_id": "s",
            "page_number": 1,
            "coordinate_space": {"page_pt": [420.0, 600.0]},
            "text_blocks": [
                {
                    "block_type": "text_block",
                    "text": "Hello 2024-01-15",
                    "bbox_pt": [40, 60, 300, 90],
                    "reading_order": 1,
                }
            ],
            "tables": [
                {
                    "block_type": "table",
                    "bbox_pt": [40, 120, 300, 200],
                    "html": "<table><tr><td>A</td></tr></table>",
                }
            ],
            "formulas": [
                {"block_type": "equation", "bbox_pt": [40, 220, 120, 250], "latex": "E = mc^2"}
            ],
        },
    )
    reference = load_sample_ground_truth(page_dir)
    assert reference.available
    assert reference.has_text_reference is True
    assert reference.has_table_structure_reference is True
    assert reference.has_formula_latex_reference is True
    assert reference.has_reading_order_reference is True
    assert reference.pages[1].page_size_pt == [420.0, 600.0]


def test_ground_truth_loader_accepts_single_page_dict_without_page_number(tmp_path: Path) -> None:
    # OmniDocBench-derived samples (OCR-005/006/009) store one page object
    # with text_blocks/tables/formulas but no page_number key.
    page_dir = _write_gt(
        tmp_path / "gt_single_page",
        "source_verified",
        {
            "sample_id": "OCR-006",
            "annotation_status": "source_verified",
            "coordinate_space": {"page_pt": [595.0, 842.0]},
            "text_blocks": [
                {
                    "block_type": "text",
                    "text": "低分辨率教材",
                    "bbox_pt": [10, 20, 200, 50],
                    "reading_order": 1,
                }
            ],
            "tables": [],
            "formulas": [],
        },
    )
    reference = load_sample_ground_truth(page_dir)
    assert reference.available
    assert list(reference.pages) == [1]
    assert reference.pages[1].usable
    assert reference.has_text_reference is True
    assert reference.has_reading_order_reference is True
    assert reference.pages[1].page_size_pt == [595.0, 842.0]


def _predicted_document() -> dict:
    return {
        "document": {"page_count": 1, "status": "completed"},
        "pages": [
            {
                "page_number": 1,
                "page_width": 420.0,
                "page_height": 600.0,
                "status": "completed",
                "route": "native_pdf",
                "processing_attempts": [],
                "blocks": [
                    {
                        "block_id": "b1",
                        "type": "paragraph",
                        "text": "Hello 2024-01-15",
                        "bbox": [40, 60, 300, 90],
                        "reading_order": 1,
                        "provider": "pymupdf",
                    },
                    {
                        "block_id": "b2",
                        "type": "table",
                        "text": "",
                        "bbox": [40, 120, 300, 200],
                        "reading_order": 2,
                        "provider": "pymupdf",
                        "table": {
                            "row_count": 1,
                            "column_count": 1,
                            "cells": [
                                {
                                    "row_index": 0,
                                    "column_index": 0,
                                    "row_span": 1,
                                    "column_span": 1,
                                    "text": "A",
                                }
                            ],
                        },
                    },
                    {
                        "block_id": "b3",
                        "type": "formula",
                        "text": "E = mc^2",
                        "bbox": [40, 220, 120, 250],
                        "reading_order": 3,
                        "provider": "pymupdf",
                        "formula": {"latex": "E = mc^2"},
                    },
                ],
            }
        ],
    }


def test_score_sample_computes_all_metric_groups_from_ground_truth(tmp_path: Path) -> None:
    page_dir = _write_gt(
        tmp_path / "gt_full",
        "source_verified",
        [
            {
                "sample_id": "full",
                "page_number": 1,
                "coordinate_space": {"page_pt": [420.0, 600.0]},
                "text_blocks": [
                    {
                        "block_type": "text_block",
                        "text": "Hello 2024-01-15",
                        "bbox_pt": [40, 60, 300, 90],
                        "reading_order": 1,
                    }
                ],
                "tables": [
                    {
                        "block_type": "table",
                        "bbox_pt": [40, 120, 300, 200],
                        "html": "<table><tr><td>A</td></tr></table>",
                    }
                ],
                "formulas": [
                    {"block_type": "equation", "bbox_pt": [40, 220, 120, 250], "latex": "E = mc^2"}
                ],
            }
        ],
    )
    reference = load_sample_ground_truth(page_dir)
    result = score_sample(_predicted_document(), reference, duration_seconds=0.5, pages_attempted=1)
    assert result["scoring_status"] == "scored"
    metrics = result["metrics"]
    assert metrics["text"]["cer"] == 0.0
    assert metrics["text"]["text_completeness"] == 1.0
    assert metrics["numeric"]["numeric_field_accuracy"] == 1.0
    assert metrics["table"]["cell_recognition_accuracy"] == 1.0
    assert metrics["table"]["structure_complete_rate"] == 1.0
    assert metrics["formula"]["exact_match_rate"] == 1.0
    assert metrics["formula"]["structure_error_rate"] == 0.0
    assert metrics["coordinate"]["bbox_f1"] == 1.0
    assert metrics["coordinate"]["out_of_bounds_rate"] == 0.0
    assert metrics["performance"]["document_seconds"] == 0.5
    assert metrics["performance"]["page_seconds"] == 0.5
    assert metrics["performance"]["cost_known"] is True

    # A wrong formula and reversed reading order produce exact, non-masked errors.
    broken = _predicted_document()
    page = broken["pages"][0]
    page["blocks"][2]["formula"] = {"latex": "E = mc^3"}
    page["blocks"][0]["reading_order"] = 3
    page["blocks"][1]["reading_order"] = 2
    page["blocks"][2]["reading_order"] = 1
    page["blocks"][1]["table"]["cells"][0]["text"] = "X"
    broken_result = score_sample(broken, reference)
    assert broken_result["metrics"]["formula"]["exact_match_rate"] == 0.0
    assert broken_result["metrics"]["formula"]["structure_error_rate"] == 1.0
    assert broken_result["metrics"]["table"]["cell_recognition_accuracy"] == 0.0
    assert broken_result["metrics"]["table"]["cell_position_match_rate"] == 0.0


def test_score_sample_never_scores_unavailable_ground_truth(tmp_path: Path) -> None:
    gt_dir = _write_gt(tmp_path / "gt_unavailable", "unavailable", [])
    reference = load_sample_ground_truth(gt_dir)
    result = score_sample(_predicted_document(), reference)
    assert result["scoring_status"] == "not_available"
    assert result["metrics"]["text"]["status"] == "not_available"
    assert result["metrics"]["text"].get("cer") is None
    assert result["unavailable_reason"]


def test_four_mode_benchmark_produces_reports_and_handles_missing_ground_truth(
    tmp_path: Path,
) -> None:
    source = tmp_path / "sample.pdf"
    _native_pdf(source)
    _write_gt(
        tmp_path / "gt" / "01",
        "source_verified",
        [
            {
                "sample_id": "S1",
                "page_number": 1,
                "coordinate_space": {"page_pt": [420.0, 600.0]},
                "text_blocks": [
                    {
                        "block_type": "text_block",
                        "text": "Hello 2024-01-15",
                        "bbox_pt": [40, 60, 300, 90],
                        "reading_order": 1,
                    }
                ],
                "tables": [],
                "formulas": [],
            }
        ],
    )
    _write_gt(
        tmp_path / "gt" / "02",
        "unavailable",
        [{"page_number": 1, "text_blocks": [], "tables": [], "formulas": []}],
        coverage="no annotations available",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "benchmark": "OCR_Test_Set_V1-synthetic",
                "ground_truth_root": "gt",
                "samples": [
                    {"sample_id": "S1", "path": "sample.pdf", "ground_truth": "01", "category": "native_text"},
                    {"sample_id": "S2", "path": "sample.pdf", "ground_truth": "02", "category": "missing_gt"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    providers = {
        "paddle_text_ocr": FakePaddle("Hello 2024-01-15"),
        "mineru_vlm": FakeMinerU("WRONG"),
    }
    config = Settings(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        min_request_interval_seconds=0,
        retry_backoff_seconds=0.001,
    )
    result_dir = tmp_path / "benchmark-results"
    report = run_benchmark(
        manifest,
        result_dir,
        modes=MODES,
        settings=config,
        providers=providers,
    )

    for artifact in (
        "report.json",
        "report.md",
        "provider-comparison.json",
        "routing-analysis.json",
    ):
        assert (result_dir / artifact).is_file(), artifact
    for sample_id in ("S1", "S2"):
        for mode in MODES:
            assert (result_dir / "sample-results" / sample_id / f"{mode}.json").is_file()

    assert report["benchmark_version"] == "1.2.1"
    assert report["modes"] == list(MODES)
    assert report["sample_count"] == 2
    for mode in MODES:
        summary = report["mode_summaries"][mode]
        assert summary["samples_total"] == 2
        assert summary["samples_scored"] == 1
        assert summary["samples_unavailable"] == 1
        assert summary["metrics"]["text"]["status"] == "measured"
        assert summary["metrics"]["performance"]["status"] == "measured"

    paddle_text = report["mode_summaries"]["paddle_only"]["metrics"]["text"]
    mineru_text = report["mode_summaries"]["mineru_only"]["metrics"]["text"]
    assert paddle_text["cer"] == 0.0
    assert mineru_text["cer"] > 0.5
    # Each of the two samples calls the provider once in the single-engine modes.
    assert report["mode_summaries"]["paddle_only"]["metrics"]["performance"]["api_cost"] == 0.002
    assert report["mode_summaries"]["mineru_only"]["metrics"]["performance"]["api_cost"] == 0.004
    # Capability-aware routing: the synthetic asset hard failure maps to no
    # recovery capability, so no fallback provider is called, nothing is
    # escalated, and only the primary provider call is billed per sample.
    smart_performance = report["mode_summaries"]["smart_routing"]["metrics"]["performance"]
    assert smart_performance["api_cost"] == 0.002
    assert smart_performance["escalation_count"] == 0
    assert report["mode_summaries"]["native_only"]["metrics"]["performance"]["api_cost"] == 0.0

    comparison = json.loads((result_dir / "provider-comparison.json").read_text(encoding="utf-8"))
    assert comparison["modes_compared"] == ["native_only", "paddle_only", "mineru_only"]
    assert comparison["comparisons"]["text"]["best_mode"] in {"native_only", "paddle_only"}
    assert comparison["comparisons"]["text"]["values"]["mineru_only"] > 0.5

    routing = json.loads((result_dir / "routing-analysis.json").read_text(encoding="utf-8"))
    assert routing["smart_routing"]["samples"] == 2
    assert routing["smart_routing"]["route_distribution"]
    assert "q5" not in routing  # routing analysis holds data, answers live in report

    answers = report["answers"]
    assert "q1_best_text_engine" in answers
    assert "q7_pages_needing_human_review" in answers
    limitations = answers["q8_ground_truth_limitations"]
    assert [item["sample_id"] for item in limitations] == ["S2"]
    assert limitations[0]["scoring_status"] == "not_available"

    markdown = (result_dir / "report.md").read_text(encoding="utf-8")
    assert markdown == render_report_markdown(report)
    assert "PDF Recognition Engine V1.2 Benchmark Report" in markdown
    assert "Best text engine" in markdown
    assert "Ground truth limitations" in markdown
    json.loads((result_dir / "report.json").read_text(encoding="utf-8"))


def test_v12_cli_runs_selected_modes_and_rejects_unknown_modes(tmp_path: Path, capsys) -> None:
    from pdf_recognition_engine import benchmark

    pdf_path = tmp_path / "native.pdf"
    _native_pdf(pdf_path)
    gt_dir = _write_gt(
        tmp_path / "gt",
        "unavailable",
        [],
        coverage="no human-verified annotations in this CLI test",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "samples": [
                    {
                        "sample_id": "CLI-1",
                        "path": str(pdf_path),
                        "category": "native_text",
                        "ground_truth_dir": str(gt_dir),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result_dir = tmp_path / "out"
    code = benchmark.main(
        ["--v12", "--modes", "native_only", "--result-dir", str(result_dir), str(manifest)]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["benchmark_version"] == "1.2.1"
    assert payload["modes"] == ["native_only"]
    assert payload["sample_count"] == 1
    assert (result_dir / "report.md").is_file()
    assert (result_dir / "sample-results" / "CLI-1" / "native_only.json").is_file()

    bad_code = benchmark.main(
        ["--v12", "--modes", "native_only,bogus", "--result-dir", str(result_dir), str(manifest)]
    )
    assert bad_code == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"


# ---------------------------------------------------------------------------
# V1.2.1 metric corrections: precision/recall, missing formulas, one-to-one
# table matching, reading-order coverage and availability statuses.
# ---------------------------------------------------------------------------

def _sample_gt(pages: list[GroundTruthPage]) -> SampleGroundTruth:
    return SampleGroundTruth(
        sample_id="SYN",
        status="source_verified",
        coverage="unit test",
        unavailable_reason=None,
        pages={page.page_number: page for page in pages},
        raw_status={"ground_truth_source": "unit-test synthetic reference"},
    )


def _doc_page(page_number: int, blocks: list[dict]) -> dict:
    return {
        "page_number": page_number,
        "status": "completed",
        "blocks": blocks,
        "processing_attempts": [],
    }


def _text_block(block_id, text, bbox, order=1):
    return {
        "block_id": block_id,
        "type": "paragraph",
        "text": text,
        "bbox": bbox,
        "reading_order": order,
        "provider": "test",
        "warnings": [],
    }


def test_numeric_metrics_report_precision_recall_f1_and_error_counts() -> None:
    reference = "日期 2024-01-15 金额 ¥1,000 编号 AB-123 代码 X9Z"
    # Prediction: one wrong date (FP+FN), correct amount, extra identifier.
    hypothesis = "日期 2024-01-16 金额 ¥1,000 编号 AB-123 编号 ZZ-999"
    metrics = numeric_metrics(reference, hypothesis)
    assert metrics["true_positive"] == 2
    assert metrics["false_negative"] == 2
    assert metrics["false_positive"] == 2
    assert metrics["numeric_recall"] == 0.5
    assert metrics["numeric_precision"] == 0.5
    assert metrics["numeric_f1"] == 0.5
    # Legacy alias still present for V1.2 report compatibility.
    assert metrics["numeric_field_accuracy"] == metrics["numeric_recall"]
    date = metrics["counts"]["date"]
    assert date["gt_tokens"] == 1 and date["pred_tokens"] == 1
    assert date["matched_gt"] == 0 and date["matched_pred"] == 0
    identifier = metrics["counts"]["identifier"]
    assert identifier["gt_tokens"] == 2 and identifier["matched_gt"] == 1
    assert identifier["pred_tokens"] == 2 and identifier["matched_pred"] == 1
    assert metrics["identifier_precision"] == 0.5
    assert metrics["identifier_recall"] == 0.5
    assert metrics["amount_f1"] == 1.0
    # Raw match quantities stay traceable per category.
    assert set(metrics["counts"]) == {"date", "amount", "identifier"}


def test_formula_missing_and_extra_formulas_are_counted_as_errors() -> None:
    gt_page = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        formulas=[
            GroundTruthBlock("formula", latex="a^2 + b^2 = c^2", bbox_pt=[10, 10, 100, 30]),
            GroundTruthBlock("formula", latex="E = mc^2", bbox_pt=[10, 40, 100, 60]),
            GroundTruthBlock("formula"),  # no LaTeX: excluded from exact matching
            GroundTruthBlock("formula", latex="x = 1", bbox_pt=[10, 200, 100, 220], ignore=True),
        ],
    )
    document = {
        "pages": [
            _doc_page(
                1,
                [
                    {
                        "block_id": "f1",
                        "type": "formula",
                        "text": "a^2 + b^2 = c^2",
                        "bbox": [10, 10, 100, 30],
                        "formula": {"latex": "a^2 + b^2 = c^2"},
                    },
                    {
                        "block_id": "f2",
                        "type": "formula",
                        "text": "E = mc^3",
                        "bbox": [10, 40, 100, 60],
                        "formula": {"latex": "E = mc^3"},
                    },
                    {
                        "block_id": "f3",
                        "type": "formula",
                        "text": "w + x + y + z",
                        "bbox": [300, 300, 400, 320],
                        "formula": {"latex": "w + x + y + z"},
                    },
                ],
            )
        ]
    }
    scored = score_sample(
        {"pages": document["pages"]}, _sample_gt([gt_page]), duration_seconds=1.0
    )
    group = scored["metrics"]["formula"]
    assert scored["scoring_status"] == "scored"
    # 4 GT formulas, one ignored, one without LaTeX -> 2 scorable.
    assert group["formulas_expected"] == 3
    assert group["formulas_without_latex"] == 1
    assert group["formulas_with_latex"] == 2
    assert group["formulas_matched"] == 2
    assert group["formulas_exact"] == 1
    assert group["formulas_incorrect"] == 1
    assert group["formulas_missing"] == 0
    assert group["formulas_extra"] == 1
    assert group["exact_match_rate"] == 0.5
    assert group["recall"] == 1.0
    assert group["precision"] == 0.5
    assert group["status"] == "measured"

    # Now the second GT formula has no prediction at all: missing counts.
    gt_missing = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        formulas=[
            GroundTruthBlock("formula", latex="a^2 + b^2 = c^2", bbox_pt=[10, 10, 100, 30]),
            GroundTruthBlock("formula", latex="E = mc^2", bbox_pt=[10, 40, 100, 60]),
        ],
    )
    scored_missing = score_sample(
        {"pages": [_doc_page(1, [document["pages"][0]["blocks"][0]])]},
        _sample_gt([gt_missing]),
    )
    group_missing = scored_missing["metrics"]["formula"]
    assert group_missing["formulas_missing"] == 1
    assert group_missing["recall"] == 0.5
    assert group_missing["exact_match_rate"] == 0.5

    # GT formulas exist but none has LaTeX: partial, never a fabricated zero.
    gt_no_latex = GroundTruthPage(
        page_number=1,
        annotation_status="partial",
        formulas=[GroundTruthBlock("formula"), GroundTruthBlock("formula")],
    )
    scored_partial = score_sample(
        {"pages": [_doc_page(1, [document["pages"][0]["blocks"][0]])]},
        _sample_gt([gt_no_latex]),
    )
    group_partial = scored_partial["metrics"]["formula"]
    assert group_partial["status"] == "partial"
    assert group_partial["exact_match_rate"] is None
    assert group_partial["recall"] is None
    assert group_partial["formulas_without_latex"] == 2


def test_table_matching_is_one_to_one_between_gt_and_predictions() -> None:
    gt_page = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        tables=[
            GroundTruthBlock(
                "table",
                html="<table><tr><td>A</td></tr></table>",
                bbox_pt=[0, 0, 100, 50],
            ),
            GroundTruthBlock(
                "table",
                html="<table><tr><td>B</td></tr></table>",
                bbox_pt=[0, 100, 100, 150],
            ),
        ],
    )
    overlapping = {
        "block_id": "t1",
        "type": "table",
        "text": "",
        "bbox": [0, 0, 100, 50],  # exactly matches GT table 1
        "table": {
            "table_id": "t1",
            "row_count": 1,
            "column_count": 1,
            "cells": [{"row_index": 0, "column_index": 0, "text": "A"}],
        },
    }
    duplicate = {
        **overlapping,
        "block_id": "t2",
        "bbox": [1, 1, 99, 49],  # also overlaps GT table 1 (IoU ~0.92)
    }
    scored = score_sample(
        {"pages": [_doc_page(1, [overlapping, duplicate])]}, _sample_gt([gt_page])
    )
    group = scored["metrics"]["table"]
    # Both predictions point at GT table 1, but a GT table matches at most one
    # prediction; the duplicate stays unmatched and GT table 2 is scored
    # against an empty grid.
    assert group["tables_expected"] == 2
    assert group["tables_matched"] == 1
    assert group["tables_scored"] == 2
    assert group["table_match_rate"] == 0.5
    assert group["status"] == "measured"
    page_result = scored["page_results"][0]["table"]
    assert page_result["tables_matched"] == 1

    # Two GT tables without bbox consume the two predictions in order.
    gt_no_bbox = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        tables=[
            GroundTruthBlock("table", html="<table><tr><td>A</td></tr></table>"),
            GroundTruthBlock("table", html="<table><tr><td>B</td></tr></table>"),
        ],
    )
    pred_a = dict(overlapping, block_id="a", bbox=[0, 0, 50, 50])
    pred_b = dict(overlapping, block_id="b", bbox=[200, 200, 250, 250])
    scored_two = score_sample(
        {"pages": [_doc_page(1, [pred_a, pred_b])]}, _sample_gt([gt_no_bbox])
    )
    group_two = scored_two["metrics"]["table"]
    assert group_two["tables_matched"] == 2
    assert group_two["table_match_rate"] == 1.0

    # GT tables without HTML stay visible and demote the status to partial.
    gt_partial = GroundTruthPage(
        page_number=1,
        annotation_status="partial",
        tables=[
            GroundTruthBlock("table", html="<table><tr><td>A</td></tr></table>"),
            GroundTruthBlock("table"),  # no HTML structure
        ],
    )
    scored_partial = score_sample(
        {"pages": [_doc_page(1, [pred_a])]}, _sample_gt([gt_partial])
    )
    group_partial = scored_partial["metrics"]["table"]
    assert group_partial["status"] == "partial"
    assert group_partial["tables_without_structure"] == 1
    assert group_partial["tables_scored"] == 1


def test_reading_order_reports_match_coverage_not_only_matched_pairs() -> None:
    gt_blocks = [
        GroundTruthBlock("text_block", text="A", bbox_pt=[10, 10, 100, 40], reading_order=1),
        GroundTruthBlock("text_block", text="B", bbox_pt=[10, 100, 100, 130], reading_order=2),
        GroundTruthBlock("text_block", text="C", bbox_pt=[10, 200, 100, 230], reading_order=3),
    ]
    gt_page = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        text_blocks=gt_blocks,
    )
    good_prediction = [
        _text_block("p1", "A", [10, 10, 100, 40], order=1),
        _text_block("p2", "B", [10, 100, 100, 130], order=2),
        _text_block("p3", "C", [10, 200, 100, 230], order=3),
        _text_block("p4", "extra", [300, 10, 380, 40], order=4),
    ]
    scored = score_sample(
        {"pages": [_doc_page(1, good_prediction)]}, _sample_gt([gt_page])
    )
    group = scored["metrics"]["reading_order"]
    assert group["gt_regions_total"] == 3
    assert group["predicted_regions_total"] == 4
    assert group["matched_regions"] == 3
    assert group["region_match_recall"] == 1.0
    assert group["region_match_precision"] == 0.75
    assert group["pairwise_order_accuracy"] == 1.0
    assert group["adjacent_order_accuracy"] == 1.0
    assert group["status"] == "measured"

    # Only one of three GT regions matched: order metrics are not available,
    # but the coverage recall of 1/3 is honestly reported.
    sparse_prediction = [_text_block("p1", "A", [10, 10, 100, 40], order=1)]
    scored_sparse = score_sample(
        {"pages": [_doc_page(1, sparse_prediction)]}, _sample_gt([gt_page])
    )
    group_sparse = scored_sparse["metrics"]["reading_order"]
    assert group_sparse["matched_regions"] == 1
    assert group_sparse["region_match_recall"] == 1 / 3
    assert group_sparse["pairwise_order_accuracy"] is None
    assert group_sparse["status"] == "not_available"


def test_every_metric_group_records_gt_source_and_availability() -> None:
    gt_page = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        text_blocks=[
            GroundTruthBlock("text_block", text="Hello", bbox_pt=[10, 10, 100, 40], reading_order=1)
        ],
    )
    scored = score_sample(
        {"pages": [_doc_page(1, [_text_block("p1", "Hello", [10, 10, 100, 40])])]},
        _sample_gt([gt_page]),
    )
    for group_name, metrics in scored["metrics"].items():
        assert metrics.get("status") in {"measured", "partial", "not_available"}, group_name
        if group_name == "performance":
            continue  # engine-side measurements have no GT provenance
        assert metrics.get("gt_source") == "unit-test synthetic reference", group_name
        assert metrics.get("method"), group_name


def test_provider_comparison_does_not_pick_a_best_engine_on_all_zero_ties() -> None:
    from pdf_recognition_engine.benchmark_v12 import _best_mode

    summaries = {
        mode: {"metrics": {"formula": {"exact_match_rate": 0.0}}}
        for mode in ("native_only", "paddle_only", "mineru_only")
    }
    result = _best_mode(summaries, "formula", "exact_match_rate")
    assert result["best_mode"] is None
    assert result["tie"] is True
    assert result["tie_note"]
    assert result["values"] == {
        "native_only": 0.0,
        "paddle_only": 0.0,
        "mineru_only": 0.0,
    }

    # A real difference still selects a best engine.
    summaries["mineru_only"]["metrics"]["formula"]["exact_match_rate"] = 0.5
    result = _best_mode(summaries, "formula", "exact_match_rate")
    assert result["best_mode"] == "mineru_only"
    assert result["tie"] is False
