"""V1.2 benchmark: metric primitives, ground truth handling, four-mode report."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.benchmark_gt import (
    GroundTruthBlock,
    GroundTruthPage,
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
from pdf_recognition_engine.benchmark_v12_scoring import (
    _score_formulas,
    _score_reading_order,
    _score_tables,
    score_sample,
)
from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.providers.base import ProviderCapabilities, ProviderResult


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
        return ProviderCapabilities(
            provider_name=self.provider_name,
            input_formats=("pdf", "png"),
            task_types=("text_ocr", "document_structure"),
            supports_tables=True,
            supports_formulas=True,
            returns_coordinates=True,
            returns_confidence=True,
            supports_reading_order=True,
            returns_regions=True,
        )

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
        return ProviderCapabilities(
            provider_name=self.provider_name,
            input_formats=("pdf", "png"),
            task_types=("document_structure",),
            supports_tables=True,
            supports_formulas=True,
            returns_coordinates=True,
            returns_confidence=False,
            supports_reading_order=True,
            returns_regions=True,
        )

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
    assert metrics["numeric_field_recall"] == 0.5
    assert metrics["numeric_field_precision"] == 2 / 3
    assert abs(metrics["numeric_field_f1"] - 4 / 7) < 1e-12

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
    assert metrics["numeric"]["numeric_field_recall"] == 1.0
    assert metrics["numeric"]["numeric_field_precision"] == 1.0
    assert metrics["numeric"]["numeric_field_f1"] == 1.0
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
    # Smart routing starts with a configured provider for this short native page
    # and escalates on the quality failure, so both provider calls are billed.
    smart_performance = report["mode_summaries"]["smart_routing"]["metrics"]["performance"]
    assert smart_performance["api_cost"] == 0.006
    assert smart_performance["escalation_count"] == 2
    assert report["mode_summaries"]["native_only"]["metrics"]["performance"]["api_cost"] == 0.0

    comparison = json.loads((result_dir / "provider-comparison.json").read_text(encoding="utf-8"))
    assert comparison["modes_compared"] == ["native_only", "paddle_only", "mineru_only"]
    assert comparison["comparisons"]["text"]["comparison_status"] == "tied"
    assert comparison["comparisons"]["text"]["best_mode"] is None
    assert comparison["comparisons"]["text"]["best_modes"] == ["native_only", "paddle_only"]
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
    assert "PDF Recognition Engine V1.2.1 Benchmark Report" in markdown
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



def test_formula_missing_is_counted_as_structure_error() -> None:
    reference = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        formulas=[
            GroundTruthBlock(
                block_type="equation",
                bbox_pt=[10, 10, 100, 40],
                latex="x^2 + 1",
            )
        ],
    )
    scored = _score_formulas({"blocks": []}, reference)
    assert scored["formulas_expected"] == 1
    assert scored["formulas_missing"] == 1
    assert scored["formulas_matched"] == 0
    assert scored["formulas_structure_error"] == 1


def test_reading_order_accuracy_penalizes_unmatched_reference_blocks() -> None:
    reference = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        text_blocks=[
            GroundTruthBlock("text", "A", [0, 0, 20, 10], 1),
            GroundTruthBlock("text", "B", [0, 20, 20, 30], 2),
            GroundTruthBlock("text", "C", [0, 40, 20, 50], 3),
        ],
    )
    predicted = {
        "blocks": [
            {"type": "paragraph", "text": "A", "bbox": [0, 0, 20, 10], "reading_order": 1},
            {"type": "paragraph", "text": "B", "bbox": [0, 20, 20, 30], "reading_order": 2},
        ]
    }
    scored = _score_reading_order(predicted, reference)
    assert scored["blocks_expected"] == 3
    assert scored["blocks_matched"] == 2
    assert scored["block_match_coverage"] == 2 / 3
    assert scored["pairs_expected"] == 3
    assert scored["pairs_concordant"] == 1


def test_table_matching_is_one_to_one() -> None:
    table_html = "<table><tr><td>A</td></tr></table>"
    reference = GroundTruthPage(
        page_number=1,
        annotation_status="source_verified",
        tables=[
            GroundTruthBlock("table", bbox_pt=[0, 0, 100, 50], html=table_html),
            GroundTruthBlock("table", bbox_pt=[0, 0, 100, 50], html=table_html),
        ],
    )
    predicted = {
        "blocks": [
            {
                "type": "table",
                "bbox": [0, 0, 100, 50],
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
            }
        ]
    }
    scored = _score_tables(predicted, reference)
    assert scored["tables_expected"] == 2
    assert scored["scored_tables"] == 2
    assert scored["cells_expected"] == 2
    assert scored["cells_recognized"] == 1



def test_equal_formula_scores_do_not_name_a_best_engine() -> None:
    from pdf_recognition_engine.benchmark_v12 import _best_mode

    summaries = {
        mode: {"metrics": {"formula": {"exact_match_rate": 0.0}}}
        for mode in ("native_only", "paddle_only", "mineru_only")
    }
    result = _best_mode(summaries, "formula", "exact_match_rate")

    assert result["comparison_status"] == "tied"
    assert result["best_mode"] is None
    assert result["best_modes"] == ["mineru_only", "native_only", "paddle_only"]
    assert result["best_value"] == 0.0


def test_routing_comparison_marks_equal_formula_scores_as_tied() -> None:
    from pdf_recognition_engine.benchmark_v12 import MODES, build_routing_analysis

    summaries = {
        mode: {"metrics": {"formula": {"exact_match_rate": 0.0}}}
        for mode in MODES
    }
    result = build_routing_analysis([], summaries, MODES)
    formula = result["smart_routing_vs_best_single_engine"]["formula"]

    assert formula["comparison_status"] == "tied"
    assert formula["best_single_engine_mode"] is None
    assert formula["best_single_engine_modes"] == [
        "mineru_only", "native_only", "paddle_only"
    ]
    assert formula["improved_over_best_single_engine"] is False
