from __future__ import annotations

import json

import pytest

from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.providers.base import PageInput, ProviderError
from pdf_recognition_engine.providers.paddle import normalize_paddle_jsonl
from pdf_recognition_engine.regions import PageContext


def make_context(**overrides) -> PageContext:
    values = {
        "page_number": 1,
        "page_width_pt": 100.0,
        "page_height_pt": 200.0,
        "pixel_width": 200,
        "pixel_height": 400,
        "render_dpi": 144.0,
        "rotation": 0,
        "provider_payload_asset_id": "provider/paddleocr/page-0001.jsonl",
    }
    values.update(overrides)
    return PageContext(**values)


def encode(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def ocrv6_payload(**pruned_overrides) -> dict:
    pruned = {
        "rec_texts": ["Page text"],
        "rec_scores": [0.91],
        "rec_polys": [[[10, 20], [110, 20], [110, 60], [10, 60]]],
        "rec_boxes": [[10, 20, 110, 60]],
        "dt_polys": [[[10, 20], [110, 20], [110, 60], [10, 60]]],
        "text_rec_score_thresh": 0.0,
        "text_det_params": {"box_thresh": 0.6, "thresh": 0.3, "limit_side_len": 960},
        "model_settings": {"use_doc_preprocessor": False},
    }
    pruned.update(pruned_overrides)
    return {
        "errorCode": 0,
        "result": {
            "dataInfo": {"width": 200, "height": 400, "type": "image"},
            "ocrResults": [{"prunedResult": pruned}],
        },
    }


def structure_payload() -> dict:
    return {
        "errorCode": 0,
        "result": {
            "dataInfo": {"width": 200, "height": 400, "type": "image"},
            "ocrResults": [
                {
                    "prunedResult": {
                        "rec_texts": ["Heading", "Body line"],
                        "rec_scores": [0.98, 0.9],
                        "rec_polys": [
                            [[10, 20], [110, 20], [110, 40], [10, 40]],
                            [[10, 50], [110, 50], [110, 70], [10, 70]],
                        ],
                    }
                }
            ],
            "layoutParsingResults": [
                {
                    "markdown": {"text": "# Heading\n\nBody line"},
                    "prunedResult": {
                        "width": 200,
                        "height": 400,
                        "model_settings": {"use_table_recognition": True},
                        "parsing_res_list": [
                            {
                                "block_label": "doc_title",
                                "block_content": "Heading",
                                "block_bbox": [10, 20, 110, 40],
                                "block_id": 0,
                                "block_order": 1,
                            },
                            {
                                "block_label": "text",
                                "block_content": "Body line",
                                "block_bbox": [10, 50, 110, 70],
                                "block_id": 1,
                                "block_order": 2,
                            },
                            {
                                "block_label": "image",
                                "block_content": "",
                                "block_bbox": [20, 100, 100, 160],
                                "block_id": 2,
                                "block_order": 3,
                            },
                        ],
                        "overall_ocr_res": {
                            "rec_texts": ["Heading", "Body line"],
                            "rec_scores": [0.98, 0.9],
                            "rec_polys": [
                                [[10, 20], [110, 20], [110, 40], [10, 40]],
                                [[10, 50], [110, 50], [110, 70], [10, 70]],
                            ],
                            "dt_polys": [
                                [[10, 20], [110, 20], [110, 40], [10, 40]],
                                [[10, 50], [110, 50], [110, 70], [10, 70]],
                            ],
                        },
                        "formula_res_list": [
                            {
                                "rec_formula": "x^{2}+1",
                                "formula_region_id": 1,
                                "dt_polys": [20.5, 180.0, 60.5, 195.0],
                            }
                        ],
                        "layout_det_res": {
                            "boxes": [
                                {
                                    "cls_id": 2,
                                    "label": "text",
                                    "score": 0.97,
                                    "coordinate": [10.0, 20.0, 110.0, 40.0],
                                }
                            ]
                        },
                    },
                }
            ],
        },
    }


def test_ocrv6_line_region_keeps_scores_and_raw_bbox_separate() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(encode(ocrv6_payload()), make_context())

    assert not result.warnings
    assert result.provider_stage == "raw_ocr"
    assert len(result.regions) == 1
    region = result.regions[0]
    assert region.granularity == "line"
    assert region.provider_stage == "raw_ocr"
    assert region.recognition_score == 0.91
    assert region.detection_score is None
    assert region.score_status == "partially_available"
    assert region.alignment_status == "verified"
    assert region.provider_payload_asset_id == "provider/paddleocr/page-0001.jsonl"
    assert region.bbox == {
        "format": "polygon",
        "coordinates": [[10.0, 20.0], [110.0, 20.0], [110.0, 60.0], [10.0, 60.0]],
        "coordinate_system": "pixel_top_left",
        "coordinate_frame": "ocr_input_image",
        "image_width": 200,
        "image_height": 400,
    }
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinates"] == [[10, 20], [110, 20], [110, 60], [10, 60]]
    assert region.provider_bbox["source_field"] == "result.ocrResults[0].prunedResult.rec_polys[0]"
    assert region.source_fields["recognition"] == "result.ocrResults[0].prunedResult.rec_scores[0]"
    assert "detection" not in region.source_fields
    assert result.provider_config["text_rec_score_thresh"] == 0.0
    assert result.provider_config["text_det_params"]["box_thresh"] == 0.6
    assert result.extra["detection_boxes"]["count"] == 1
    # V1.0 block view still maps pixels to page points.
    assert result.blocks[0]["bbox"] == [5.0, 10.0, 55.0, 30.0]
    assert result.blocks[0]["confidence"] == 0.91
    assert result.blocks[0]["recognition"]["raw_text"] == "Page text"
    assert result.blocks[0]["provider_bbox"]["source_field"].endswith("rec_polys[0]")


def test_ocrv6_mismatched_score_array_is_marked_unverified() -> None:
    payload = ocrv6_payload(
        rec_texts=["A", "B"],
        rec_scores=[0.91],
        rec_polys=[
            [[10, 20], [110, 20], [110, 40], [10, 40]],
            [[10, 50], [110, 50], [110, 70], [10, 70]],
        ],
        rec_boxes=[[10, 20, 110, 40], [10, 50, 110, 70]],
    )
    result = PaddleAIStudioJobsV2Adapter().parse(encode(payload), make_context())

    assert any("mismatched lengths" in warning for warning in result.warnings)
    assert len(result.regions) == 2
    for region in result.regions:
        assert region.alignment_status == "unverified"
        assert region.recognition_score is None
        assert region.score_status == "not_provided"
    assert all(block["confidence"] is None for block in result.blocks)


def test_ocrv6_missing_dt_scores_never_fabricates_detection_score() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(encode(ocrv6_payload()), make_context())

    region = result.regions[0]
    assert region.detection_score is None
    assert region.score_status == "partially_available"
    assert "detection" not in region.source_fields


def test_ocrv6_invalid_bbox_keeps_raw_values_but_no_internal_bbox() -> None:
    payload = ocrv6_payload(rec_polys=[[[10, 20], [10, 20], [10, 20], [10, 20]]], rec_boxes=[[10, 20, 10, 20]])
    result = PaddleAIStudioJobsV2Adapter().parse(encode(payload), make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert result.blocks[0]["bbox"] is None
    assert any("coordinate_unverified" in warning for warning in result.blocks[0]["warnings"])


def test_structure_parsing_blocks_are_canonical_and_markdown_is_not_duplicated() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(encode(structure_payload()), make_context())

    assert not result.warnings
    assert result.provider_stage == "postprocessed_parser_output"
    assert [block["type"] for block in result.blocks] == ["heading", "paragraph", "figure"]
    assert result.blocks[0]["heading_level"] == 1
    assert all(block["bbox"] is not None for block in result.blocks)
    # 2 OCR lines + 3 parsing blocks + 1 formula region.
    granularities = [region.granularity for region in result.regions]
    assert granularities == ["line", "line", "block", "block", "block", "block"]
    parsing_region = result.regions[2]
    assert parsing_region.provider_stage == "postprocessed_parser_output"
    assert parsing_region.score_status == "not_provided"
    assert parsing_region.recognition_score is None
    assert parsing_region.detection_score is None
    assert parsing_region.bbox["format"] == "xyxy"
    assert parsing_region.provider_bbox["source_field"].endswith("parsing_res_list[0].block_bbox")


def test_structure_ocr_results_do_not_duplicate_overall_ocr_lines() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(encode(structure_payload()), make_context())

    line_regions = [region for region in result.regions if region.granularity == "line"]
    assert len(line_regions) == 2
    assert all(
        region.source_fields["text"].startswith(
            "result.layoutParsingResults[0].prunedResult.overall_ocr_res"
        )
        for region in line_regions
    )


def test_structure_layout_scores_are_never_used_as_ocr_scores() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(encode(structure_payload()), make_context())

    internal = result.provider_internal_scores["layout_classification_score"]
    assert internal["status"] == "not_verified_as_ocr_score"
    assert internal["box_count"] == 1
    assert internal["boxes"][0]["score"] == 0.97
    assert all(region.detection_score is None for region in result.regions)
    assert all(block["confidence"] in (None, 0.98, 0.9) for block in result.blocks)


def test_structure_formula_region_is_registered_without_becoming_a_block() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(encode(structure_payload()), make_context())

    formula_regions = [region for region in result.regions if "formula" in region.region_id]
    assert len(formula_regions) == 1
    formula = formula_regions[0]
    assert formula.text == "x^{2}+1"
    assert formula.bbox["format"] == "xyxy"
    assert formula.bbox["coordinates"] == [20.5, 180.0, 60.5, 195.0]
    assert formula.score_status == "not_provided"
    assert not any(block["type"] == "formula" for block in result.blocks)
    assert result.extra["formula_region_count"] == 1


def test_structure_table_res_list_is_never_reported_as_supported() -> None:
    payload = structure_payload()
    pruned = payload["result"]["layoutParsingResults"][0]["prunedResult"]
    pruned["table_res_list"] = [{"cell_box_list": [[0, 0, 10, 10]], "table_ocr_pred": {}}]
    pruned["parsing_res_list"].append(
        {
            "block_label": "table",
            "block_content": "<table></table>",
            "block_bbox": [100, 200, 190, 300],
            "block_order": 4,
        }
    )
    result = PaddleAIStudioJobsV2Adapter().parse(encode(payload), make_context())

    assert result.extra["table_res_list_present"] is True
    assert result.extra["table_cells_status"] == "not_verified"
    assert any("NOT_VERIFIED" in warning for warning in result.warnings)
    table_blocks = [block for block in result.blocks if block["type"] == "table"]
    assert len(table_blocks) == 1
    assert table_blocks[0]["table"]["cells"] == []
    assert any("NOT_VERIFIED" in warning for warning in table_blocks[0]["warnings"])


def test_structure_without_pruned_result_falls_back_to_markdown() -> None:
    payload = {
        "errorCode": 0,
        "result": {"layoutParsingResults": [{"markdown": {"text": "# Title\n\nBody"}}]},
    }
    result = PaddleAIStudioJobsV2Adapter().parse(encode(payload), make_context())

    assert [block["type"] for block in result.blocks] == ["heading", "paragraph"]
    assert all(region.alignment_status == "unverified" for region in result.regions)
    assert all(region.bbox is None for region in result.regions)


def test_ocr_input_size_mismatch_maps_block_bbox_through_known_scale_transform() -> None:
    payload = ocrv6_payload()
    payload["result"]["dataInfo"] = {"width": 400, "height": 800, "type": "image"}
    result = PaddleAIStudioJobsV2Adapter().parse(encode(payload), make_context())

    assert any("differs from the rendered source page" in warning for warning in result.warnings)
    region = result.regions[0]
    assert region.bbox is not None
    assert region.bbox["coordinate_frame"] == "ocr_input_image"
    assert region.bbox["image_width"] == 400
    assert region.alignment_status == "verified"
    # 100x200 pt page, OCR input 400x800 px: the known 0.25/0.25 scale maps
    # [10,20,110,60] px to exact page points.
    assert result.blocks[0]["bbox"] == [2.5, 5.0, 27.5, 15.0]
    assert region.provider_bbox["source_transform_id"] == "paddle-ocr-input-to-source-page"
    transform = result.extra["coordinate_transform"]
    assert transform["from_frame"] == "ocr_input_image"
    assert transform["to_frame"] == "source_page"
    assert transform["ocr_input_size"] == [400, 800]
    assert transform["scale_pt_per_px"] == [0.25, 0.25]


def test_invalid_jsonl_raises_provider_error() -> None:
    with pytest.raises(ProviderError) as error:
        PaddleAIStudioJobsV2Adapter().parse(b"not-json", make_context())
    assert error.value.code == "invalid_result_jsonl"


def test_normalize_wrapper_returns_adapter_blocks_and_warnings(tmp_path) -> None:
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"x")
    page = PageInput(
        page_number=1,
        image_path=image_path,
        input_sha256="a" * 64,
        page_width=100.0,
        page_height=200.0,
        pixel_width=200,
        pixel_height=400,
        source_type="scanned_pdf",
        render_dpi=144.0,
    )
    blocks, warnings = normalize_paddle_jsonl(encode(ocrv6_payload()), page)

    assert not warnings
    assert blocks[0]["bbox"] == [5.0, 10.0, 55.0, 30.0]
    assert blocks[0]["confidence"] == 0.91
