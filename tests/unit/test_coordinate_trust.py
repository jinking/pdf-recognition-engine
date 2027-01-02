"""P1.6 coordinate trust tests.

Every case drives the real adapter parse path: a Paddle jobs api/v2 JSONL
payload or a MinerU cloud api/v4 result archive.  The contract is that an
illegal provider coordinate never becomes a verified internal coordinate and
is never silently clipped into the page.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest

import pdf_recognition_engine.engine as engine_module
from pdf_recognition_engine.adapters.base import page_context_from_input
from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.evidence import archive_provider_payload
from pdf_recognition_engine.ingestion import ingest_file
from pdf_recognition_engine.providers.base import PageInput, ProviderResult
from pdf_recognition_engine.regions import (
    CoordinateError,
    PageContext,
    assess_page_geometry,
    ensure_same_frame,
    expected_render_pixels,
    verify_page_geometry,
)
from pdf_recognition_engine.utils import dumps_strict_json, loads_strict_json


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
    # 100x200 pt page rotated 90 degrees renders as 400x200 px at 144 dpi.
    context = make_context(
        rotation=90,
        page_width_pt=100.0,
        page_height_pt=200.0,
        pixel_width=400,
        pixel_height=200,
    )
    result = MinerUCloudV4Adapter().parse(
        mineru_zip([mineru_item([100, 100, 500, 150])], page_size=[200.0, 100.0]),
        context,
    )

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    # Normalized [100,100,500,150] -> visible pixels [40,20,200,30] ->
    # visible points [20,10,100,15] -> unrotated page points [10,100,15,180].
    assert region.bbox["coordinates"] == [40.0, 20.0, 200.0, 30.0]
    block_bbox = result.blocks[0]["bbox"]
    assert block_bbox == [10.0, 100.0, 15.0, 180.0]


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


# --------------------------------------------------- P1.6 real PDF geometry
def make_real_pdf(
    path: Path,
    width: float,
    height: float,
    *,
    rotation: int = 0,
    cropbox: tuple[float, float, float, float] | None = None,
    scanned: bool = False,
) -> None:
    document = fitz.open()
    page = document.new_page(width=width, height=height)
    if scanned:
        from PIL import Image

        image_bytes = io.BytesIO()
        bitmap = Image.new("RGB", (max(1, int(width * 2)), max(1, int(height * 2))), "white")
        bitmap.save(image_bytes, format="PNG")
        page.insert_image(page.rect, stream=image_bytes.getvalue())
    else:
        page.insert_text((5, 15), "geometry probe", fontsize=5)
    if cropbox is not None:
        page.set_cropbox(fitz.Rect(*cropbox))
    if rotation:
        page.set_rotation(rotation)
    document.save(path)
    document.close()


def real_page_input(
    pdf_path: Path,
    work_dir: Path,
    dpi: int,
    **overrides,
) -> tuple[PageInput, PageContext]:
    ingested = ingest_file(pdf_path, work_dir, dpi)
    asset = ingested.pages[0]
    values = {
        "page_number": asset.page_number,
        "image_path": asset.image_path,
        "input_sha256": asset.image_sha256,
        "page_width": asset.page_width,
        "page_height": asset.page_height,
        "pixel_width": asset.pixel_width,
        "pixel_height": asset.pixel_height,
        "source_type": "scanned_pdf",
        "rotation": asset.rotation,
        "assets_dir": asset.image_path.parent,
        "document_dir": asset.image_path.parent.parent,
        "render_dpi": asset.render_dpi,
        "source_page_asset_id": "assets/page-0001.png",
        "ocr_input_asset_id": "assets/page-0001.png",
    }
    values.update(overrides)
    page_input = PageInput(**values)
    return page_input, page_context_from_input(page_input)


def sized_paddle_payload(
    width: int,
    height: int,
    *,
    box: list[float] | None = None,
    polygon: list[list[float]] | None = None,
) -> bytes:
    pruned: dict = {"rec_texts": ["Page text"], "rec_scores": [0.91]}
    if polygon is not None:
        pruned["rec_polys"] = [polygon]
    elif box is not None:
        pruned["rec_boxes"] = [box]
    else:
        pruned["rec_boxes"] = [[1, 1, 10, 10]]
    payload = {
        "errorCode": 0,
        "result": {
            "dataInfo": {"width": width, "height": height, "type": "image"},
            "ocrResults": [{"prunedResult": pruned}],
        },
    }
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


INTERNAL_PAGE_WIDTH = 180.0
INTERNAL_PAGE_HEIGHT = 270.0
# Visible point box [18, 18, 72, 54] on every rotation; DPI scales the pixels.
VISIBLE_POINT_BOX = [18.0, 18.0, 72.0, 54.0]
EXPECTED_SOURCE_BOX = {
    0: [18.0, 18.0, 72.0, 54.0],
    90: [18.0, 198.0, 54.0, 252.0],
    180: [108.0, 216.0, 162.0, 252.0],
    270: [126.0, 18.0, 162.0, 72.0],
}
PIXEL_BOX_BY_DPI = {
    72: [18, 18, 72, 54],
    144: [36, 36, 144, 108],
    200: [50, 50, 200, 150],
    300: [75, 75, 300, 225],
}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("dpi", [72, 144, 200, 300])
def test_real_pdf_rotations_and_dpis_assert_exact_pdf_point_values(
    tmp_path: Path, rotation: int, dpi: int
) -> None:
    pdf_path = tmp_path / f"rotated-{rotation}-{dpi}.pdf"
    make_real_pdf(pdf_path, INTERNAL_PAGE_WIDTH, INTERNAL_PAGE_HEIGHT, rotation=rotation)
    page_input, context = real_page_input(pdf_path, tmp_path / "ingest", dpi)

    visible_width = (
        INTERNAL_PAGE_HEIGHT if rotation in {90, 270} else INTERNAL_PAGE_WIDTH
    )
    visible_height = (
        INTERNAL_PAGE_WIDTH if rotation in {90, 270} else INTERNAL_PAGE_HEIGHT
    )
    assert page_input.rotation == rotation
    assert page_input.page_width == INTERNAL_PAGE_WIDTH
    assert page_input.page_height == INTERNAL_PAGE_HEIGHT
    assert (page_input.pixel_width, page_input.pixel_height) == (
        int(visible_width * dpi / 72),
        int(visible_height * dpi / 72),
    )
    assessment = assess_page_geometry(context)
    assert assessment.trusted is True
    assert assessment.problems == ()
    assert assessment.rotation == rotation
    assert assessment.source_page_pt == (INTERNAL_PAGE_WIDTH, INTERNAL_PAGE_HEIGHT)
    assert assessment.visible_page_pt == (visible_width, visible_height)
    assert verify_page_geometry(context) == []

    pixel_box = PIXEL_BOX_BY_DPI[dpi]
    payload = sized_paddle_payload(page_input.pixel_width, page_input.pixel_height, box=pixel_box)
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)

    assert result.warnings == []
    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinate_system"] == "pixel_top_left"
    assert region.bbox["coordinate_frame"] == "ocr_input_image"
    assert region.bbox["coordinates"] == pixel_box
    expected = EXPECTED_SOURCE_BOX[rotation]
    assert result.blocks[0]["bbox"] == pytest.approx(expected, abs=1e-9)
    assert result.extra["page_geometry"]["trusted"] is True
    assert result.extra["page_geometry"]["source_page_pt"] == [
        INTERNAL_PAGE_WIDTH,
        INTERNAL_PAGE_HEIGHT,
    ]


def test_real_pdf_cropbox_rotation_asserts_cropbox_relative_points(tmp_path: Path) -> None:
    pdf_path = tmp_path / "cropped-rotated.pdf"
    make_real_pdf(
        pdf_path,
        400.0,
        500.0,
        cropbox=(50.0, 60.0, 250.0, 360.0),
        rotation=90,
    )
    page_input, context = real_page_input(pdf_path, tmp_path / "ingest", 144)

    # PyMuPDF/CropBox: unrotated CropBox is 200x300 pt; rotated 90 deg,
    # the visible page is 300x200 pt and renders to 600x400 px at 144 dpi.
    assert page_input.page_width == 200.0
    assert page_input.page_height == 300.0
    assert page_input.rotation == 90
    assert (page_input.pixel_width, page_input.pixel_height) == (600, 400)
    assessment = assess_page_geometry(context)
    assert assessment.trusted is True
    assert assessment.source_page_pt == (200.0, 300.0)
    assert assessment.visible_page_pt == (300.0, 200.0)

    # Visible box [30, 20, 90, 50] pt -> [60, 40, 180, 100] px at 144 dpi.
    payload = sized_paddle_payload(600, 400, box=[60, 40, 180, 100])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [60.0, 40.0, 180.0, 100.0]
    # 90 deg inverse: (x, y) -> (y, page_height - x) with page_height = 300.
    assert result.blocks[0]["bbox"] == pytest.approx([20.0, 210.0, 50.0, 270.0], abs=1e-9)


def test_real_pdf_non_standard_size_geometry_is_verified(tmp_path: Path) -> None:
    pdf_path = tmp_path / "nonstandard.pdf"
    make_real_pdf(pdf_path, 173.5, 241.25, rotation=180)
    page_input, context = real_page_input(pdf_path, tmp_path / "ingest", 200)

    assessment = assess_page_geometry(context)
    assert assessment.trusted is True
    assert assessment.source_page_pt == (173.5, 241.25)
    assert assessment.render_px == (page_input.pixel_width, page_input.pixel_height)
    assert assessment.expected_render_px is not None
    assert assessment.expected_render_px[0] == pytest.approx(page_input.pixel_width, rel=0.02)
    assert assessment.expected_render_px[1] == pytest.approx(page_input.pixel_height, rel=0.02)

    box = [20, 30, page_input.pixel_width - 20, page_input.pixel_height - 30]
    payload = sized_paddle_payload(page_input.pixel_width, page_input.pixel_height, box=box)
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)
    assert result.regions[0].alignment_status == "verified"
    assert result.blocks[0]["bbox"] is not None
    x0, y0, x1, y1 = result.blocks[0]["bbox"]
    assert 0 <= x0 < x1 <= 173.5
    assert 0 <= y0 < y1 <= 241.25


def test_real_pdf_scaled_ocr_input_uses_recorded_known_transform(tmp_path: Path) -> None:
    pdf_path = tmp_path / "rotated-scaled.pdf"
    make_real_pdf(pdf_path, 180.0, 270.0, rotation=90)
    _, context = real_page_input(pdf_path, tmp_path / "ingest", 144)
    # Rendered page is 540x360 px; the provider OCR input is downscaled to
    # 135x90 px (factor 4), so the recorded scale is 2 pt per OCR pixel.
    payload = sized_paddle_payload(135, 90, box=[15, 10, 45, 25])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [15.0, 10.0, 45.0, 25.0]
    assert region.bbox["image_width"] == 135
    assert region.bbox["image_height"] == 90
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinate_frame"] == "ocr_input_image"
    assert region.provider_bbox["source_transform_id"] == "paddle-ocr-input-to-source-page"
    # OCR box [15,10,45,25] -> rendered [60,40,180,100] -> visible points
    # [30,20,90,50] -> 90 deg inverse [20,180,50,240].
    assert result.blocks[0]["bbox"] == pytest.approx([20.0, 180.0, 50.0, 240.0], abs=1e-9)
    transform = result.extra["coordinate_transform"]
    assert transform["from_frame"] == "ocr_input_image"
    assert transform["to_frame"] == "source_page"
    assert transform["transform_id"] == "paddle-ocr-input-to-source-page"
    assert transform["ocr_input_size"] == [135, 90]
    assert transform["rendered_size"] == [540, 360]
    assert transform["visible_page_pt"] == [270.0, 180.0]
    assert transform["source_page_pt"] == [180.0, 270.0]
    assert transform["scale_pt_per_px"] == [2.0, 2.0]
    assert transform["rotation"] == 90
    assert any("OCR input image size differs" in warning for warning in result.warnings)


def test_real_pdf_dimension_mismatch_makes_coordinates_unverified(tmp_path: Path) -> None:
    pdf_path = tmp_path / "mismatch.pdf"
    make_real_pdf(pdf_path, 180.0, 270.0, rotation=90)
    _, context = real_page_input(
        pdf_path,
        tmp_path / "ingest",
        144,
        pixel_width=500,
        pixel_height=360,
    )
    assessment = assess_page_geometry(context)
    assert assessment.trusted is False
    assert any("relative error" in problem for problem in assessment.problems)

    payload = sized_paddle_payload(500, 360, box=[36, 36, 144, 108])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)

    region = result.regions[0]
    assert region.alignment_status == "unverified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [36.0, 36.0, 144.0, 108.0]
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinates"] == [36.0, 36.0, 144.0, 108.0]
    assert result.blocks[0]["bbox"] is None
    assert any("Page geometry verification failed" in warning for warning in result.blocks[0]["warnings"])
    assert any("Render pixel width does not match" in warning for warning in result.warnings)


def test_real_pdf_missing_page_size_makes_coordinates_unverified(tmp_path: Path) -> None:
    pdf_path = tmp_path / "missing-size.pdf"
    make_real_pdf(pdf_path, 180.0, 270.0)
    _, context = real_page_input(
        pdf_path,
        tmp_path / "ingest",
        72,
        page_width=0.0,
        page_height=0.0,
    )
    assessment = assess_page_geometry(context)
    assert assessment.trusted is False
    assert any("missing a positive pdf point size" in problem for problem in assessment.problems)

    payload = sized_paddle_payload(180, 270, box=[10, 10, 50, 50])
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)
    assert result.regions[0].alignment_status == "unverified"
    assert result.blocks[0]["bbox"] is None
    assert result.regions[0].provider_bbox is not None


@pytest.mark.parametrize(
    "box,expected_problem",
    [
        ([10, 10, 200, 50], "coordinate_out_of_bounds"),
        ([-5, 10, 50, 40], "coordinate_out_of_bounds"),
        ([60, 50, 10, 10], "coordinate_invalid"),
        ([10, 20, 10, 50], "coordinate_invalid"),
    ],
)
def test_real_pdf_illegal_coordinates_are_rejected_without_clipping(
    tmp_path: Path, box: list[float], expected_problem: str
) -> None:
    pdf_path = tmp_path / "illegal.pdf"
    make_real_pdf(pdf_path, 180.0, 270.0)
    page_input, context = real_page_input(pdf_path, tmp_path / "ingest", 72)
    payload = sized_paddle_payload(page_input.pixel_width, page_input.pixel_height, box=box)
    result = PaddleAIStudioJobsV2Adapter().parse(payload, context)

    region = result.regions[0]
    assert region.alignment_status == "unverified"
    assert region.bbox is None
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinates"] == box
    assert result.blocks[0]["bbox"] is None
    assert any(expected_problem in warning for warning in result.warnings)


def test_geometry_relative_error_uses_actual_vs_expected_pixel_formula() -> None:
    # Page 100x200 pt at 144 dpi -> expected 200x400 px.
    trusted = assess_page_geometry(make_context())
    assert trusted.trusted is True
    assert trusted.expected_render_px == (200.0, 400.0)

    # 210x380 px vs 200x400 px gives an exact 0.05 relative error on both axes.
    mismatched = assess_page_geometry(make_context(pixel_width=210, pixel_height=380))
    assert mismatched.trusted is False
    messages = " ".join(mismatched.problems)
    assert "relative error 0.0500" in messages
    assert "Render pixel width does not match" in messages
    assert "Render pixel height does not match" in messages


class ReplayPaddleProvider:
    provider_name = "paddleocr"

    def __init__(self, payload: bytes):
        self.payload = payload

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page: PageInput, task_type: str) -> ProviderResult:
        raw_asset, raw_warnings = archive_provider_payload(
            page.document_dir,
            provider="paddleocr",
            page_number=page.page_number,
            payload=self.payload,
            suffix=".jsonl",
            asset_type="provider_raw_json",
            api_version="api/v2",
            model="PP-OCRv6",
            task_type=task_type,
        )
        context = page_context_from_input(
            page,
            payload_asset_id=raw_asset["asset_id"] if raw_asset else None,
        )
        result = PaddleAIStudioJobsV2Adapter().parse(self.payload, context)
        return ProviderResult(
            provider="paddleocr",
            model_sku="PP-OCRv6",
            api_version="api/v2",
            blocks=result.blocks,
            raw_response_sha256=hashlib.sha256(self.payload).hexdigest(),
            warnings=raw_warnings + result.warnings,
            status="success" if result.blocks else "partial",
            assets=[raw_asset] if raw_asset else [],
            regions=[region.to_dict() for region in result.regions],
            adapter_metadata=result.to_metadata(),
        )


def test_production_pipeline_records_geometry_and_rotated_pdf_points(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "scanned-rotated.pdf"
    make_real_pdf(pdf_path, 180.0, 270.0, rotation=90, scanned=True)
    # 144 dpi, rotated 90 deg: 540x360 px; box [36,36,144,108] px equals
    # visible points [18,18,72,54] and source page points [18,198,54,252].
    payload = sized_paddle_payload(540, 360, box=[36, 36, 144, 108])
    provider = ReplayPaddleProvider(payload)
    settings = Settings(
        cache_dir=tmp_path / "cache", output_dir=tmp_path / "out", render_dpi=144
    )

    document = run_document(
        pdf_path,
        tmp_path / "out",
        settings=settings,
        providers={"paddle_text_ocr": provider, "paddle_structure": provider},
    )

    page = document["pages"][0]
    assert page["status"] == "completed"
    assert page["rotation"] == 90
    assert page["page_width"] == 180.0
    assert page["page_height"] == 270.0
    assert page["blocks"][0]["bbox"] == pytest.approx([18.0, 198.0, 54.0, 252.0], abs=1e-9)
    assert page["regions"][0]["alignment_status"] == "verified"
    process_page = document["processing"]["pages"][0]
    assert process_page["geometry_warnings"] == []
    assert process_page["page_geometry"]["trusted"] is True
    assert process_page["page_geometry"]["rotation"] == 90
    assert page["page_geometry"]["trusted"] is True
    attempt = page["processing_attempts"][-1]
    adapter_extra = attempt["adapter"]["adapter_extra"]
    geometry = adapter_extra["page_geometry"]
    assert geometry["trusted"] is True
    assert geometry["rotation"] == 90
    assert geometry["source_page_pt"] == [180.0, 270.0]
    assert geometry["visible_page_pt"] == [270.0, 180.0]
    assert geometry["expected_render_px"] == [540.0, 360.0]
    assert geometry["render_px"] == [540, 360]
    assert adapter_extra["coordinate_frames"]["provider_coordinate_frame"] == {
        "coordinate_system": "pixel_top_left",
        "coordinate_frame": "ocr_input_image",
        "source_fields": "rec_polys/rec_boxes/block_bbox/dt_polys",
    }
    assert adapter_extra["coordinate_frames"]["source_page"]["page_width_pt"] == 180.0



def test_missing_render_dpi_is_never_trusted_and_derived_dpi_is_separate() -> None:
    context = make_context(render_dpi=None)
    assert context.recorded_dpi is None
    assert context.derived_dpi == pytest.approx(144.0)
    assert expected_render_pixels(context) is None

    assessment = assess_page_geometry(context)
    assert assessment.trusted is False
    assert assessment.expected_render_px is None
    assert any("Render DPI is missing" in problem for problem in assessment.problems)

    result = PaddleAIStudioJobsV2Adapter().parse(paddle_payload(), context)
    assert result.regions[0].alignment_status == "unverified"
    assert result.blocks[0]["bbox"] is None
    assert any("Render DPI is missing" in warning for warning in result.warnings)

    recorded = make_context(render_dpi=200.0)
    assert recorded.recorded_dpi == 200.0
    assert recorded.derived_dpi == pytest.approx(144.0)
    assert expected_render_pixels(recorded) == pytest.approx((277.77777777777777, 555.5555555555555))

    rotated = make_context(
        page_width_pt=100.0,
        page_height_pt=200.0,
        pixel_width=400,
        pixel_height=200,
        rotation=90,
        render_dpi=None,
    )
    assert rotated.recorded_dpi is None
    assert rotated.derived_dpi == pytest.approx(144.0)


@pytest.mark.parametrize(
    "overrides,expected_message",
    [
        ({"render_dpi": float("nan")}, "Render DPI is not finite"),
        ({"render_dpi": float("inf")}, "Render DPI is not finite"),
        ({"render_dpi": -144.0}, "Render DPI is not positive"),
        ({"page_width_pt": float("nan")}, "non-finite pdf point size"),
        ({"page_height_pt": float("inf")}, "non-finite pdf point size"),
        ({"pixel_width": float("nan")}, "non-finite render pixel size"),
        ({"pixel_height": float("inf")}, "non-finite render pixel size"),
        ({"rotation": float("nan")}, "not one of 0/90/180/270 degrees"),
    ],
)
def test_non_finite_or_invalid_geometry_is_never_trusted(
    overrides: dict, expected_message: str
) -> None:
    assessment = assess_page_geometry(make_context(**overrides))
    assert assessment.trusted is False
    assert any(expected_message in problem for problem in assessment.problems), assessment.problems
    assert evaluation_finite(assessment.as_dict())
    result = PaddleAIStudioJobsV2Adapter().parse(
        paddle_payload(), make_context(**overrides)
    )
    assert result.regions[0].alignment_status == "unverified"
    assert result.blocks[0]["bbox"] is None
    assert result.regions[0].bbox is not None
    assert result.regions[0].provider_bbox is not None


def evaluation_finite(value) -> bool:
    if isinstance(value, dict):
        return all(evaluation_finite(item) for item in value.values())
    if isinstance(value, list):
        return all(evaluation_finite(item) for item in value)
    if isinstance(value, float):
        return math.isfinite(value)
    return True


# ------------------------------------------- Round 2 P1-2 / P1-3 / P2-1
def _reject_json_constant(token: str):
    raise ValueError(f"non-standard JSON constant {token!r}")


def strict_json_loads(text: str):
    """Parse RFC 8259 JSON; fail on NaN / Infinity / -Infinity."""

    return json.loads(text, parse_constant=_reject_json_constant)


class ReplayMinerUProvider:
    provider_name = "mineru"

    def __init__(self, payload: bytes):
        self.payload = payload

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page: PageInput, task_type: str) -> ProviderResult:
        raw_asset, raw_warnings = archive_provider_payload(
            page.document_dir,
            provider="mineru",
            page_number=page.page_number,
            payload=self.payload,
            suffix=".zip",
            asset_type="provider_raw_zip",
            api_version="api/v4",
            model="vlm",
            task_type=task_type,
        )
        context = page_context_from_input(
            page,
            payload_asset_id=raw_asset["asset_id"] if raw_asset else None,
        )
        result = MinerUCloudV4Adapter().parse(self.payload, context)
        return ProviderResult(
            provider="mineru",
            model_sku="vlm",
            api_version="api/v4",
            blocks=result.blocks,
            raw_response_sha256=hashlib.sha256(self.payload).hexdigest(),
            warnings=raw_warnings + result.warnings,
            status="success" if result.blocks else "partial",
            assets=[raw_asset] if raw_asset else [],
            regions=[region.to_dict() for region in result.regions],
            adapter_metadata=result.to_metadata(),
        )


def make_hybrid_pdf(
    path: Path, width: float = 420.0, height: float = 600.0
) -> None:
    """A PDF with a native text layer and an embedded image (route: mineru_vlm)."""

    from PIL import Image

    image_bytes = io.BytesIO()
    bitmap = Image.new("RGB", (int(width * 2), int(height * 2)), "white")
    bitmap.save(image_bytes, format="PNG")
    document = fitz.open()
    page = document.new_page(width=width, height=height)
    page.insert_text((20, 30), "hybrid text layer probe", fontsize=12)
    page.insert_image(
        fitz.Rect(20, 80, width - 20, height - 60), stream=image_bytes.getvalue()
    )
    document.save(path)
    document.close()


NON_FINITE_COORDINATES = [
    pytest.param(math.nan, id="nan"),
    pytest.param(math.inf, id="infinity"),
    pytest.param(-math.inf, id="negative-infinity"),
]


@pytest.mark.parametrize("coordinate", NON_FINITE_COORDINATES)
def test_full_pipeline_paddle_non_finite_coordinate_is_strict_json(
    tmp_path: Path, coordinate: float
) -> None:
    pdf_path = tmp_path / "scanned.pdf"
    make_real_pdf(pdf_path, 420.0, 600.0, scanned=True)
    payload = sized_paddle_payload(
        840, 1200, polygon=[[10, 20], [coordinate, 20], [coordinate, 60], [10, 60]]
    )
    provider = ReplayPaddleProvider(payload)
    settings = Settings(
        cache_dir=tmp_path / "cache", output_dir=tmp_path / "out", render_dpi=144
    )

    document = run_document(
        pdf_path,
        tmp_path / "out",
        settings=settings,
        providers={"paddle_text_ocr": provider, "paddle_structure": provider},
    )

    page = document["pages"][0]
    assert page["status"] == "completed"
    assert len(page["regions"]) == 1
    region = page["regions"][0]
    assert region["alignment_status"] == "unverified"
    assert region["bbox"] is None
    assert region["provider_bbox"]["coordinates"] == []
    assert region["provider_bbox"]["coordinates_status"] == "invalid_non_finite"
    assert page["blocks"][0]["bbox"] is None
    assert any("coordinate_invalid" in warning for warning in page["warnings"])

    target = tmp_path / "out" / f"doc_{hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:20]}"
    digest = hashlib.sha256(payload).hexdigest()
    raw_path = target / "provider" / "paddleocr" / "page-0001.jsonl"
    assert raw_path.read_bytes() == payload
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == digest
    raw_assets = [asset for asset in document["assets"] if asset["type"] == "provider_raw_json"]
    assert len(raw_assets) == 1
    assert raw_assets[0]["sha256"] == digest
    index = json.loads((target / "provider" / "index.json").read_text(encoding="utf-8"))
    assert index["entries"][0]["sha256"] == digest

    text = (target / "document.json").read_text(encoding="utf-8")
    parsed = strict_json_loads(text)
    assert parsed["pages"][0]["regions"][0]["provider_bbox"]["coordinates"] == []
    assert "NaN" not in text
    assert "Infinity" not in text
    assert "dumps_strict_json" in globals()
    assert dumps_strict_json(document, label="Canonical document")


@pytest.mark.parametrize("coordinate", NON_FINITE_COORDINATES)
def test_full_pipeline_mineru_non_finite_coordinate_is_strict_json(
    tmp_path: Path, coordinate: float
) -> None:
    pdf_path = tmp_path / "hybrid.pdf"
    make_hybrid_pdf(pdf_path, 420.0, 600.0)
    payload = mineru_zip(
        [mineru_item([100, 100, coordinate, 150])], page_size=[420.0, 600.0]
    )
    provider = ReplayMinerUProvider(payload)
    settings = Settings(
        cache_dir=tmp_path / "cache", output_dir=tmp_path / "out", render_dpi=144
    )

    document = run_document(
        pdf_path,
        tmp_path / "out",
        settings=settings,
        providers={"mineru_vlm": provider},
    )

    page = document["pages"][0]
    assert page["status"] == "completed"
    assert page["route"] == "mixed"
    regions = [
        region
        for region in page["regions"]
        if region["provider_payload_asset_id"] == "provider/mineru/page-0001.zip"
    ]
    assert len(regions) == 1
    region = regions[0]
    assert region["alignment_status"] == "unverified"
    assert region["bbox"] is None
    assert region["provider_bbox"]["coordinates"] == []
    assert region["provider_bbox"]["coordinates_status"] == "invalid_non_finite"
    provider_blocks = [
        block
        for block in page["blocks"]
        if (block.get("source_region") or {}).get("region_id") == region["region_id"]
    ]
    assert len(provider_blocks) == 1
    assert provider_blocks[0]["bbox"] is None
    assert any("coordinate_invalid" in warning for warning in page["warnings"])

    target = tmp_path / "out" / f"doc_{hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:20]}"
    digest = hashlib.sha256(payload).hexdigest()
    raw_path = target / "provider" / "mineru" / "page-0001.zip"
    assert raw_path.read_bytes() == payload
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == digest
    raw_assets = [asset for asset in document["assets"] if asset["type"] == "provider_raw_zip"]
    assert len(raw_assets) == 1
    assert raw_assets[0]["sha256"] == digest
    index = json.loads((target / "provider" / "index.json").read_text(encoding="utf-8"))
    assert index["entries"][0]["sha256"] == digest

    text = (target / "document.json").read_text(encoding="utf-8")
    parsed = strict_json_loads(text)
    assert parsed["pages"][0]["regions"][0]["provider_bbox"]["coordinates"] == []
    assert "NaN" not in text
    assert "Infinity" not in text
    assert dumps_strict_json(document, label="Canonical document")


def test_strict_json_helpers_reject_non_finite_values() -> None:
    for constant in ("NaN", "Infinity", "-Infinity"):
        with pytest.raises(ValueError):
            loads_strict_json('{"value": ' + constant + "}")
    with pytest.raises(ValueError, match="non-standard JSON"):
        dumps_strict_json({"value": math.nan}, label="Test document")
    with pytest.raises(ValueError, match="non-standard JSON"):
        dumps_strict_json({"value": math.inf}, label="Test document")
    with pytest.raises(ValueError, match="non-standard JSON"):
        dumps_strict_json({"nested": [1, -math.inf]}, label="Test document")


def test_engine_fails_explicitly_on_residual_non_finite_number(
    tmp_path: Path, monkeypatch
) -> None:
    pdf_path = tmp_path / "scanned.pdf"
    make_real_pdf(pdf_path, 420.0, 600.0, scanned=True)
    payload = sized_paddle_payload(840, 1200, box=[10, 20, 110, 60])
    provider = ReplayPaddleProvider(payload)
    settings = Settings(
        cache_dir=tmp_path / "cache", output_dir=tmp_path / "out", render_dpi=144
    )
    original_build = engine_module.build_document_json

    def poisoned_build(**kwargs):
        document = original_build(**kwargs)
        document["quality_summary"]["warnings"].append(float("nan"))
        return document

    monkeypatch.setattr(engine_module, "build_document_json", poisoned_build)
    monkeypatch.setattr(
        engine_module, "validate_document", lambda document, schema_path=None: []
    )

    with pytest.raises(ValueError, match="non-standard JSON numeric"):
        run_document(
            pdf_path,
            tmp_path / "out",
            settings=settings,
            providers={"paddle_text_ocr": provider, "paddle_structure": provider},
        )

    target = tmp_path / "out" / f"doc_{hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:20]}"
    assert not target.exists()
    assert not list((tmp_path / "out").rglob("document.json"))
    assert not list((tmp_path / "out").rglob("manifest.json"))


INVALID_MINERU_PAGE_SIZES = [
    pytest.param([math.nan, 200], id="nan-width"),
    pytest.param([math.inf, 200], id="infinity-width"),
    pytest.param([-math.inf, 200], id="negative-infinity-width"),
    pytest.param([0, 200], id="zero-width"),
    pytest.param([-100, 200], id="negative-width"),
    pytest.param([100, 0], id="zero-height"),
    pytest.param([100, -200], id="negative-height"),
    pytest.param(["100", "200"], id="numeric-strings"),
    pytest.param(["abc", 200], id="non-numeric-string"),
    pytest.param([None, 200], id="null-width"),
    pytest.param([True, 200], id="boolean-width"),
]


@pytest.mark.parametrize("page_size", INVALID_MINERU_PAGE_SIZES)
def test_mineru_invalid_layout_page_size_is_unverified_without_default(
    page_size: list,
) -> None:
    payload = mineru_zip([mineru_item([100, 100, 500, 150])], page_size=page_size)
    result = MinerUCloudV4Adapter().parse(payload, make_context())

    region = result.regions[0]
    assert region.alignment_status == "unverified"
    assert region.bbox is None
    assert region.provider_bbox is not None
    # The raw provider bbox is preserved, not clipped to zero or a default page.
    assert region.provider_bbox["coordinates"] == [100, 100, 500, 150]
    assert result.blocks[0]["bbox"] is None
    assert result.extra["layout_page_size_status"] == "invalid"
    assert result.extra["layout_page_sizes_pt"] == [None]
    assert result.extra["layout_page_size_problems"]
    joined = "\n".join(result.warnings)
    assert "page_size" in joined
    assert "provider page geometry is not trusted" in joined
    assert "not mapped to the local page" in joined
    assert "page_geometry_mismatch" in joined


def test_mineru_valid_layout_page_size_still_verified() -> None:
    result = MinerUCloudV4Adapter().parse(
        mineru_zip([mineru_item([100, 100, 500, 150])], page_size=[100.0, 200.0]),
        make_context(),
    )

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [20.0, 40.0, 100.0, 60.0]
    assert result.extra["layout_page_sizes_pt"] == [[100.0, 200.0]]
    assert result.extra["layout_page_size_problems"] == []
    assert "layout_page_size_status" not in result.extra
    assert result.warnings == []


def test_mineru_valid_layout_page_size_cropbox_rotation_still_verified(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "cropped-rotated.pdf"
    make_real_pdf(
        pdf_path, 400.0, 500.0, cropbox=(50.0, 60.0, 250.0, 360.0), rotation=90
    )
    page_input, context = real_page_input(pdf_path, tmp_path / "ingest", 144)
    assert page_input.rotation == 90
    assert (page_input.page_width, page_input.page_height) == (200.0, 300.0)
    assert (page_input.pixel_width, page_input.pixel_height) == (600, 400)

    result = MinerUCloudV4Adapter().parse(
        mineru_zip(
            [mineru_item([100, 100, 500, 150])], page_size=[300.0, 200.0]
        ),
        context,
    )

    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.bbox is not None
    assert region.bbox["coordinates"] == [60.0, 40.0, 300.0, 60.0]
    assert result.blocks[0]["bbox"] == [20.0, 150.0, 30.0, 270.0]
    assert result.extra["layout_page_sizes_pt"] == [[300.0, 200.0]]
    assert result.warnings == []


def test_engine_assesses_page_geometry_once_per_page(
    tmp_path: Path, monkeypatch
) -> None:
    pdf_path = tmp_path / "scanned.pdf"
    make_real_pdf(pdf_path, 420.0, 600.0, scanned=True)
    payload = sized_paddle_payload(840, 1200, box=[10, 20, 110, 60])
    provider = ReplayPaddleProvider(payload)
    settings = Settings(
        cache_dir=tmp_path / "cache", output_dir=tmp_path / "out", render_dpi=144
    )
    calls = {"assess": 0, "context": 0}
    original_assess = engine_module.assess_page_geometry
    original_context = engine_module.PageContext

    def counting_assess(context):
        calls["assess"] += 1
        return original_assess(context)

    def counting_context(*args, **kwargs):
        calls["context"] += 1
        return original_context(*args, **kwargs)

    monkeypatch.setattr(engine_module, "assess_page_geometry", counting_assess)
    monkeypatch.setattr(engine_module, "PageContext", counting_context)

    document = run_document(
        pdf_path,
        tmp_path / "out",
        settings=settings,
        providers={"paddle_text_ocr": provider, "paddle_structure": provider},
    )

    assert calls == {"assess": 1, "context": 1}
    page = document["pages"][0]
    process_page = document["processing"]["pages"][0]
    assert page["page_geometry"] == process_page["page_geometry"]
    assert page["regions"][0]["alignment_status"] == "verified"
