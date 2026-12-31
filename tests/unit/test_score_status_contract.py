"""The score_status contract is the same for every provider.

One rule decides the value:

* both scores present -> "available";
* exactly one score present -> "partially_available";
* no score at all -> "not_provided".

A provider internal score is never an OCR confidence, and a missing score is
never written as 0.  These tests drive the real adapter parse path so the
contract is checked against the values that actually reach document.json.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.regions import PageContext, TextRegion, derive_score_status


def make_context() -> PageContext:
    return PageContext(
        page_number=1,
        page_width_pt=100.0,
        page_height_pt=200.0,
        pixel_width=200,
        pixel_height=400,
        render_dpi=144.0,
        rotation=0,
        provider_payload_asset_id="provider/paddleocr/page-0001.jsonl",
    )


def ocrv6_payload() -> bytes:
    payload = {
        "errorCode": 0,
        "result": {
            "dataInfo": {"width": 200, "height": 400, "type": "image"},
            "ocrResults": [
                {
                    "prunedResult": {
                        "rec_texts": ["Body line"],
                        "rec_scores": [0.91],
                        "rec_polys": [[[10, 20], [110, 20], [110, 60], [10, 60]]],
                    }
                }
            ],
        },
    }
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def structure_payload() -> bytes:
    payload = {
        "errorCode": 0,
        "result": {
            "dataInfo": {"width": 200, "height": 400, "type": "image"},
            "layoutParsingResults": [
                {
                    "markdown": {"text": "Body line"},
                    "prunedResult": {
                        "width": 200,
                        "height": 400,
                        "parsing_res_list": [
                            {
                                "block_label": "text",
                                "block_content": "Body line",
                                "block_bbox": [10, 20, 110, 60],
                                "block_id": 0,
                                "block_order": 1,
                            }
                        ],
                        "overall_ocr_res": {
                            "rec_texts": ["Body line"],
                            "rec_scores": [0.9],
                            "rec_polys": [[[10, 20], [110, 20], [110, 60], [10, 60]]],
                        },
                        "layout_det_res": {
                            "boxes": [
                                {
                                    "cls_id": 2,
                                    "label": "text",
                                    "score": 0.97,
                                    "coordinate": [10.0, 20.0, 110.0, 60.0],
                                }
                            ]
                        },
                    },
                }
            ],
        },
    }
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def mineru_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "doc_content_list_v2.json",
            json.dumps(
                [
                    [
                        {
                            "type": "paragraph",
                            "content": {"paragraph_content": [{"type": "text", "content": "Body"}]},
                            "bbox": [10, 20, 110, 60],
                        }
                    ]
                ],
                ensure_ascii=False,
            ),
        )
        archive.writestr(
            "layout.json",
            json.dumps({"_version_name": "3.4.4", "pdf_info": [{"page_size": [100.0, 200.0]}]}),
        )
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("recognition", "detection", "expected"),
    [
        (0.9, 0.8, "available"),
        (0.9, None, "partially_available"),
        (None, 0.8, "partially_available"),
        (None, None, "not_provided"),
    ],
)
def test_score_status_derivation_matrix(
    recognition: float | None, detection: float | None, expected: str
) -> None:
    assert derive_score_status(recognition, detection) == expected


def test_region_rejects_an_unknown_score_status() -> None:
    with pytest.raises(ValueError):
        TextRegion(
            region_id="r1",
            page_number=1,
            provider="paddleocr",
            provider_stage="raw_ocr",
            granularity="line",
            text="x",
            score_status="unknown",
        )


def test_paddle_text_line_is_partially_available() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(ocrv6_payload(), make_context())

    assert result.regions
    region = result.regions[0]
    assert region.score_status == "partially_available"
    assert region.recognition_score == pytest.approx(0.91)
    assert region.detection_score is None


def test_paddle_structure_block_is_not_provided() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(structure_payload(), make_context())

    blocks = [
        region for region in result.regions if region.granularity == "block"
    ]
    assert blocks
    for region in blocks:
        assert region.score_status == "not_provided"
        assert region.recognition_score is None
        assert region.detection_score is None


def test_paddle_layout_classification_score_stays_a_provider_internal_score() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(structure_payload(), make_context())

    internal = result.provider_internal_scores or {}
    assert internal, "the layout classification score must be preserved as evidence"
    for region in result.regions:
        assert region.recognition_score in (None, pytest.approx(0.9))
        assert region.detection_score is None


def test_mineru_block_is_not_provided() -> None:
    result = MinerUCloudV4Adapter().parse(mineru_zip(), make_context())

    assert result.regions
    for region in result.regions:
        assert region.score_status == "not_provided"
        assert region.recognition_score is None
        assert region.detection_score is None