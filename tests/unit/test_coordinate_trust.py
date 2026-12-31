"""P1.6 coordinate trust tests.

Every case drives the real adapter parse path: a Paddle jobs api/v2 JSONL
payload or a MinerU cloud api/v4 result archive.  The contract is that an
illegal provider coordinate never becomes a verified internal coordinate and
is never silently clipped into the page.
"""

from __future__ import annotations

import io
import json
import math
import zipfile

import pytest

from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.regions import CoordinateError, PageContext, ensure_same_frame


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


def paddle_payload(*, rec_polys=None, rec_boxes=None) -> bytes:
    pruned: dict = {
        "rec_texts": ["Page text"],
        "rec_scores": [0.91],
    }
    if rec_polys is not None:
        pruned["rec_polys"] = rec_polys
    elif rec_boxes is None:
        pruned["rec_polys"] = [[[10, 20], [110, 20], [110, 60], [10, 60]]]
    if rec_boxes is not None:
        pruned["rec_boxes"] = rec_boxes
    payload = {
        "errorCode": 0,
        "result": {
            "dataInfo": {"width": 200, "height": 400, "type": "image"},
            "ocrResults": [{"prunedResult": pruned}],
        },
    }
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def mineru_zip(items: list[dict], *, page_size: list[float] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "doc_content_list_v2.json",
            json.dumps([items], ensure_ascii=False),
        )
        archive.writestr(
            "layout.json",
            json.dumps(
                {
                    "_version_name": "3.4.4",
                    "pdf_info": [{"page_size": page_size or [100.0, 200.0]}],
                },
                ensure_ascii=False,
            ),
        )
    return buffer.getvalue()


def mineru_item(bbox: list) -> dict:
    return {
        "type": "paragraph",
        "content": {"paragraph_content": [{"type": "text", "content": "Body"}]},
        "bbox": bbox,
    }


# --------------------------------------------------------------------- Paddle
def test_paddle_normal_coordinates_are_verified() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(paddle_payload(), make_context())

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.provider_bbox is not None
    assert result.blocks[0]["bbox"] == [5.0, 10.0, 55.0, 30.0]


def test_paddle_negative_coordinate_is_unverified() -> None:
    payload = paddle_payload(rec_polys=[[[-5, 20], [110, 20], [110, 60], [-5, 60]]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinates"] == [[-5, 20], [110, 20], [110, 60], [-5, 60]]
    assert any("coordinate_out_of_bounds" in warning for warning in result.warnings)
    assert result.blocks[0]["bbox"] is None


def test_paddle_coordinate_beyond_image_width_is_unverified() -> None:
    payload = paddle_payload(rec_polys=[[[10, 20], [250, 20], [250, 60], [10, 60]]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert any("coordinate_out_of_bounds" in warning for warning in result.warnings)


def test_paddle_coordinate_beyond_image_height_is_unverified() -> None:
    payload = paddle_payload(rec_polys=[[[10, 20], [110, 20], [110, 450], [10, 450]]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert any("coordinate_out_of_bounds" in warning for warning in result.warnings)


def test_paddle_non_finite_coordinate_is_unverified() -> None:
    payload = paddle_payload(rec_polys=[[[10, 20], [math.inf, 20], [math.inf, 60], [10, 60]]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert any("coordinate_invalid" in warning for warning in result.warnings)


def test_paddle_nan_coordinate_is_unverified() -> None:
    payload = paddle_payload(rec_polys=[[[10, 20], [math.nan, 20], [math.nan, 60], [10, 60]]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    assert result.regions[0].bbox is None
    assert result.regions[0].alignment_status == "unverified"


def test_paddle_reversed_box_is_unverified() -> None:
    payload = paddle_payload(rec_boxes=[[110, 60, 10, 20]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinates"] == [110, 60, 10, 20]


def test_paddle_zero_area_box_is_unverified() -> None:
    payload = paddle_payload(rec_boxes=[[10, 20, 10, 60]])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert any("coordinate_invalid" in warning for warning in result.warnings)


# --------------------------------------------------------------------- MinerU
def test_mineru_normal_coordinates_are_verified() -> None:
    result = MinerUCloudV4Adapter().parse(mineru_zip([mineru_item([100, 100, 500, 150])]), make_context())

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [20.0, 40.0, 100.0, 60.0]
    assert region.provider_bbox["coordinate_system"] == "normalized_0_1000"


def test_mineru_negative_coordinate_is_unverified() -> None:
    result = MinerUCloudV4Adapter().parse(mineru_zip([mineru_item([-10, 100, 500, 150])]), make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinates"] == [-10, 100, 500, 150]
    assert any("coordinate_out_of_bounds" in warning for warning in result.warnings)


def test_mineru_coordinate_beyond_1000_is_unverified() -> None:
    result = MinerUCloudV4Adapter().parse(mineru_zip([mineru_item([100, 100, 1200, 150])]), make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert any("coordinate_out_of_bounds" in warning for warning in result.warnings)


def test_mineru_non_finite_coordinate_is_unverified() -> None:
    result = MinerUCloudV4Adapter().parse(
        mineru_zip([mineru_item([100, 100, math.inf, 150])]), make_context()
    )

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert any("coordinate_invalid" in warning for warning in result.warnings)


def test_mineru_reversed_box_is_unverified() -> None:
    result = MinerUCloudV4Adapter().parse(mineru_zip([mineru_item([500, 150, 100, 100])]), make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert any("coordinate_invalid" in warning for warning in result.warnings)


def test_mineru_zero_area_box_is_unverified() -> None:
    result = MinerUCloudV4Adapter().parse(mineru_zip([mineru_item([100, 100, 100, 150])]), make_context())

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"


def test_mineru_page_width_mismatch_downgrades_the_region() -> None:
    result = MinerUCloudV4Adapter().parse(
        mineru_zip([mineru_item([100, 100, 500, 150])], page_size=[120.0, 200.0]),
        make_context(),
    )

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert region.provider_bbox is not None
    assert any("page_size differs" in warning for warning in result.warnings)


def test_mineru_page_height_mismatch_downgrades_the_region() -> None:
    result = MinerUCloudV4Adapter().parse(
        mineru_zip([mineru_item([100, 100, 500, 150])], page_size=[100.0, 240.0]),
        make_context(),
    )

    region = result.regions[0]
    assert region.bbox is None
    assert region.alignment_status == "unverified"
    assert any("page_size differs" in warning for warning in result.warnings)


def test_rotated_page_is_converted_without_clipping() -> None:
    context = make_context(rotation=90, page_width_pt=100.0, page_height_pt=200.0)
    result = MinerUCloudV4Adapter().parse(mineru_zip([mineru_item([100, 100, 500, 150])]), context)

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [20.0, 40.0, 100.0, 60.0]
    block_bbox = result.blocks[0]["bbox"]
    assert block_bbox is not None
    assert min(block_bbox) >= 0.0
    assert max(block_bbox) <= 200.0


def test_bboxes_in_different_coordinate_frames_cannot_be_merged() -> None:
    first = {
        "coordinate_system": "pixel_top_left",
        "coordinate_frame": "ocr_input_image",
    }
    second = {
        "coordinate_system": "normalized_0_1000",
        "coordinate_frame": "source_page",
    }

    with pytest.raises(CoordinateError):
        ensure_same_frame(first, second)
