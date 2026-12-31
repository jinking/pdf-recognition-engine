"""Mandatory provider fixture replay.

These tests never skip: the desensitised fixtures are committed with the
repository, so a clean clone can replay the real provider response structure
without the private audit package and without any paid API call.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.regions import PageContext

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "providers"
MANIFEST = json.loads((FIXTURE_DIR / "fixtures.json").read_text(encoding="utf-8"))

PADDLE_FIXTURE = FIXTURE_DIR / "paddle_jobs_v2_ocrv6.jsonl"
STRUCTURE_FIXTURE = FIXTURE_DIR / "paddle_jobs_v2_structurev3.jsonl"
MINERU_FIXTURE = FIXTURE_DIR / "mineru_cloud_v4_page1.zip"


def make_context(provider_payload_asset_id: str) -> PageContext:
    """Page 1 geometry of the audited document: 595x903 pt rendered at 200 dpi."""

    return PageContext(
        page_number=1,
        page_width_pt=595.0,
        page_height_pt=903.0,
        pixel_width=1653,
        pixel_height=2509,
        render_dpi=200.0,
        rotation=0,
        source_type="scanned_pdf",
        provider_payload_asset_id=provider_payload_asset_id,
    )


def test_fixture_files_match_the_recorded_sha256() -> None:
    for entry in MANIFEST["fixtures"]:
        payload = (FIXTURE_DIR / entry["file"]).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"], entry["file"]
        assert len(payload) == entry["bytes"]


def test_fixtures_are_classified_as_desensitised_real_responses() -> None:
    assert MANIFEST["classification"] == "desensitised real provider responses"
    assert "not_a_real_response" in MANIFEST
    providers = {entry["provider"] for entry in MANIFEST["fixtures"]}
    assert providers == {"paddleocr", "mineru"}


def test_fixtures_contain_no_signed_urls_or_credentials() -> None:
    forbidden = ("aistudio-app.com", "OSSAccessKeyId", "Signature=", "Authorization", "bearer ")
    for entry in MANIFEST["fixtures"]:
        payload = (FIXTURE_DIR / entry["file"]).read_bytes()
        if entry["file"].endswith(".zip"):
            with zipfile.ZipFile(FIXTURE_DIR / entry["file"]) as archive:
                payload = b"".join(archive.read(name) for name in archive.namelist())
        text = payload.decode("utf-8", errors="ignore")
        for marker in forbidden:
            assert marker not in text, f"{entry['file']} still contains {marker}"


def test_paddle_ocrv6_fixture_replays_with_real_score_semantics() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(
        PADDLE_FIXTURE.read_bytes(),
        make_context("provider/paddleocr/page-0001.jsonl"),
    )

    assert not result.warnings
    assert result.provider_stage == "raw_ocr"
    assert len(result.regions) == 35
    assert len(result.blocks) == 35
    region = result.regions[0]
    assert region.alignment_status == "verified"
    assert region.recognition_score is not None
    assert region.detection_score is None
    assert region.score_status == "partially_available"
    assert region.bbox is not None
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinate_system"] == "pixel_top_left"
    assert region.provider_bbox["coordinate_frame"] == "ocr_input_image"
    assert region.provider_bbox["image_width"] == 1653
    assert region.provider_bbox["image_height"] == 2509
    assert result.provider_config["text_rec_score_thresh"] == 0.0
    assert result.extra["detection_boxes"]["count"] == 35


def test_paddle_structure_fixture_keeps_formula_and_layout_scores_separated() -> None:
    result = PaddleAIStudioJobsV2Adapter().parse(
        STRUCTURE_FIXTURE.read_bytes(),
        make_context("provider/paddleocr/page-0001.jsonl"),
    )

    assert result.provider_stage == "postprocessed_parser_output"
    formulas = [region for region in result.regions if "formula" in region.region_id]
    assert len(formulas) == 11
    assert all(formula.score_status == "not_provided" for formula in formulas)
    internal = result.provider_internal_scores["layout_classification_score"]
    assert internal["status"] == "not_verified_as_ocr_score"
    assert all(region.detection_score is None for region in result.regions)
    # The audited response has no table_res_list, so the adapter must not claim it.
    assert "table_res_list_present" not in result.extra


def test_mineru_fixture_replays_with_normalized_provider_coordinates() -> None:
    result = MinerUCloudV4Adapter().parse(
        MINERU_FIXTURE.read_bytes(),
        make_context("provider/mineru/page-0001.zip"),
    )

    assert not result.warnings
    assert result.provider_stage == "postprocessed_parser_output"
    assert result.raw_text is None
    assert len(result.regions) == 24
    region = result.regions[0]
    assert region.provider_bbox["coordinate_system"] == "normalized_0_1000"
    assert region.provider_bbox["coordinate_frame"] == "source_page"
    assert region.provider_bbox["coordinates"] == [196, 81, 873, 107]
    assert region.bbox["coordinate_system"] == "pixel_top_left"
    assert region.bbox["coordinates"] == [
        196 / 1000 * 1653,
        81 / 1000 * 2509,
        873 / 1000 * 1653,
        107 / 1000 * 2509,
    ]
    assert region.alignment_status == "verified"
    assert region.recognition_score is None
    assert region.score_status == "not_provided"
    internal = result.provider_internal_scores["model_json_score"]
    assert internal["status"] == "not_verified"
    assert result.provider_config["page_width_pt"] == 595.0
    assert result.provider_config["page_height_pt"] == 903.0


def test_mineru_fixture_exposes_no_verified_table_cell_geometry() -> None:
    result = MinerUCloudV4Adapter().parse(
        MINERU_FIXTURE.read_bytes(),
        make_context("provider/mineru/page-0001.zip"),
    )

    tables = [block for block in result.blocks if block["type"] == "table"]
    for table in tables:
        assert table["table"]["cells"] == []
        assert table["table"]["cell_geometry_status"] == "not_verified"
