"""OPTIONAL private replay against the unmodified P0 audit payloads.

This module is the *optional* half of the provider replay evidence.  It reads
the unmodified audit package in ``audit/v1.1-p0/``, which is deliberately not
committed (``.gitignore`` contains ``/audit/``).  When the package is absent
every test here is skipped, so a green CI run does **not** mean this file
executed.

The *mandatory* half lives in
``tests/unit/test_provider_fixtures.py``.  It replays the desensitised copies
in ``tests/fixtures/providers/`` and is never skipped, so CI always proves the
adapters still parse the real response shapes.  See
``tests/fixtures/providers/PROVENANCE.md`` for the derivation of those
fixtures.

No test in this file calls an API.  The assertions check that the adapters
reproduce the documented facts from the real JSONL / ZIP bytes.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.regions import PageContext

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "audit" / "v1.1-p0"
MANIFEST = AUDIT / "page_manifest.json"

pytestmark = pytest.mark.skipif(
    not MANIFEST.exists(), reason="P0 audit evidence is not present in this checkout"
)


def audit_pages() -> list[dict]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["pages"]


def context_for(page: dict) -> PageContext:
    return PageContext(
        page_number=int(page["page_number"]),
        page_width_pt=float(page["page_width_pt"]),
        page_height_pt=float(page["page_height_pt"]),
        pixel_width=int(page["pixel_width"]),
        pixel_height=int(page["pixel_height"]),
        render_dpi=float(page.get("render_dpi") or 200.0),
        rotation=int(page.get("rotation") or 0),
        source_type=str(page.get("source_type") or "scanned_pdf"),
    )


def test_real_paddle_ocrv6_all_six_pages() -> None:
    adapter = PaddleAIStudioJobsV2Adapter()
    pages = audit_pages()
    assert len(pages) == 6
    for page in pages:
        raw_path = AUDIT / "paddle_raw" / f"paddle_p{int(page['page_number']):04d}_ocrv6.jsonl"
        raw = raw_path.read_bytes()
        payload = json.loads(raw.decode("utf-8").splitlines()[0])
        pruned = payload["result"]["ocrResults"][0]["prunedResult"]
        result = adapter.parse(raw, context_for(page))

        assert not result.warnings
        assert result.provider_stage == "raw_ocr"
        assert len(result.regions) == len(pruned["rec_texts"])
        assert len(result.blocks) == len(result.regions)
        assert result.raw_text is not None
        assert len(result.raw_text.splitlines()) == len(pruned["rec_texts"])
        assert result.provider_config["text_rec_score_thresh"] == 0.0
        assert result.extra["detection_boxes"]["count"] == len(pruned["dt_polys"])
        for region, text, score, polygon in zip(
            result.regions, pruned["rec_texts"], pruned["rec_scores"], pruned["rec_polys"]
        ):
            assert region.text == text.strip()
            assert region.granularity == "line"
            assert region.provider_stage == "raw_ocr"
            assert region.recognition_score == pytest.approx(float(score))
            # The hosted API never returned dt_scores.
            assert region.detection_score is None
            assert region.score_status == "partially_available"
            assert region.alignment_status == "verified"
            assert region.bbox["format"] == "polygon"
            assert region.bbox["coordinate_system"] == "pixel_top_left"
            assert region.bbox["coordinate_frame"] == "ocr_input_image"
            assert region.bbox["image_width"] == page["pixel_width"]
            assert region.bbox["image_height"] == page["pixel_height"]
            assert region.provider_bbox["coordinates"] == polygon
            assert region.source_fields["recognition"].startswith("result.ocrResults[0].prunedResult.rec_scores[")
            # Internal pixel box matches the raw polygon bounds.
            xs = [point[0] for point in polygon]
            ys = [point[1] for point in polygon]
            internal_xs = [point[0] for point in region.bbox["coordinates"]]
            internal_ys = [point[1] for point in region.bbox["coordinates"]]
            assert min(internal_xs) == pytest.approx(min(xs))
            assert max(internal_xs) == pytest.approx(max(xs))
            assert min(internal_ys) == pytest.approx(min(ys))
            assert max(internal_ys) == pytest.approx(max(ys))
        for block in result.blocks:
            assert block["bbox"] is not None
            x0, y0, x1, y1 = block["bbox"]
            assert 0 <= x0 < x1 <= page["page_width_pt"] + 1e-6
            assert 0 <= y0 < y1 <= page["page_height_pt"] + 1e-6
            assert block["confidence"] == block["recognition"]["recognition_score"]
            assert block["recognition"]["detection_score"] is None


def test_real_paddle_structurev3_page_one() -> None:
    page = audit_pages()[0]
    raw = (AUDIT / "paddle_raw" / "paddle_p0001_structurev3.jsonl").read_bytes()
    result = PaddleAIStudioJobsV2Adapter().parse(raw, context_for(page))

    assert not result.warnings
    assert result.provider_stage == "postprocessed_parser_output"
    assert len(result.blocks) == 22
    assert all(block["bbox"] is not None for block in result.blocks)
    assert sum(1 for region in result.regions if region.granularity == "line") == 54
    assert sum(1 for region in result.regions if region.granularity == "block") == 33
    assert result.extra["formula_region_count"] == 11
    assert all(
        region.provider_stage == "raw_ocr"
        for region in result.regions
        if region.granularity == "line"
    )
    assert all(region.score_status == "not_provided" for region in result.regions if region.granularity == "block")
    internal = result.provider_internal_scores["layout_classification_score"]
    assert internal["status"] == "not_verified_as_ocr_score"
    assert internal["box_count"] == 50
    # No OCR detection score exists; layout classification scores never leak in.
    assert all(region.detection_score is None for region in result.regions)
    assert all(block["recognition"]["detection_score"] is None for block in result.blocks)
    assert any(region.region_id.endswith("formula_0001") for region in result.regions)


def _load_zip_json(archive: zipfile.ZipFile, suffix: str):
    name = next(name for name in archive.namelist() if name.endswith(suffix))
    return json.loads(archive.read(name).decode("utf-8"))


def test_real_mineru_cloud_v4_all_six_pages() -> None:
    adapter = MinerUCloudV4Adapter()
    archive_path = AUDIT / "mineru_raw" / "mineru_pdf6p.zip"
    archive_bytes = archive_path.read_bytes()
    with zipfile.ZipFile(archive_path) as archive:
        content_v2 = _load_zip_json(archive, "content_list_v2.json")
        content_v1 = _load_zip_json(archive, "content_list.json")
        layout = _load_zip_json(archive, "layout.json")
        model = _load_zip_json(archive, "_model.json")
        names = archive.namelist()

    assert "middle_json.json" not in " ".join(names)
    assert content_v1 and len(content_v1) >= len(content_v2)
    pages = audit_pages()
    assert len(pages) == 6
    assert len(content_v2) == 6
    for page in pages:
        index = int(page["page_number"]) - 1
        result = adapter.parse(archive_bytes, context_for(page))

        assert not result.warnings
        assert result.provider_stage == "postprocessed_parser_output"
        assert result.raw_text is None
        assert result.page_number_source == "page_array_index"
        assert result.provider_version == "3.4.4"
        assert result.extra["middle_json_present"] is False
        assert result.extra["content_list_cross_check"]["status"] == "match"
        assert result.provider_config["layout_backend"] == "hybrid"
        assert len(result.regions) == len(content_v2[index])
        assert len(result.blocks) == len(result.regions)
        page_size = layout["pdf_info"][index]["page_size"]
        assert result.provider_config["page_width_pt"] == float(page_size[0])
        assert result.provider_config["page_height_pt"] == float(page_size[1])
        for region, item in zip(result.regions, content_v2[index]):
            assert region.granularity == "block"
            assert region.recognition_score is None
            assert region.detection_score is None
            assert region.score_status == "not_provided"
            assert region.page_number == page["page_number"]
            assert region.provider_bbox["coordinate_system"] == "normalized_0_1000"
            assert region.provider_bbox["coordinate_frame"] == "source_page"
            assert region.provider_bbox["coordinates"] == item["bbox"]
            assert region.bbox["coordinate_system"] == "pixel_top_left"
            assert region.bbox["coordinate_frame"] == "provider_rendered_page"
            expected = [
                item["bbox"][0] / 1000.0 * page["pixel_width"],
                item["bbox"][1] / 1000.0 * page["pixel_height"],
                item["bbox"][2] / 1000.0 * page["pixel_width"],
                item["bbox"][3] / 1000.0 * page["pixel_height"],
            ]
            assert region.bbox["coordinates"] == pytest.approx(expected)
        internal = result.provider_internal_scores["model_json_score"]
        assert internal["status"] == "not_verified"
        scored_types = internal["score_types"]
        expected_scored = [
            item.get("type")
            for item in model[index]
            if isinstance(item.get("score"), (int, float))
        ]
        assert internal["scored_item_count"] == len(expected_scored)
        assert dict(scored_types) == {
            key: expected_scored.count(key) for key in dict.fromkeys(expected_scored)
        }
        assert all(block["confidence"] is None for block in result.blocks)
        assert all(block["recognition"]["score_status"] == "not_provided" for block in result.blocks)


def test_real_mineru_content_list_matches_layout_coordinates() -> None:
    """Cross-check the 0-1000 content_list mapping against layout.json pt geometry."""

    page = audit_pages()[0]
    archive_path = AUDIT / "mineru_raw" / "mineru_pdf6p.zip"
    with zipfile.ZipFile(archive_path) as archive:
        layout = _load_zip_json(archive, "layout.json")
    result = MinerUCloudV4Adapter().parse(archive_path.read_bytes(), context_for(page))

    first_layout_block = layout["pdf_info"][0]["preproc_blocks"][0]["bbox"]
    first_region = result.regions[0]
    # Internal bbox is pixels; convert back to page points and compare with layout pt.
    x0, y0, x1, y1 = first_region.bbox["coordinates"]
    scale_x = page["page_width_pt"] / page["pixel_width"]
    scale_y = page["page_height_pt"] / page["pixel_height"]
    mapped = [x0 * scale_x, y0 * scale_y, x1 * scale_x, y1 * scale_y]
    for mapped_value, layout_value in zip(mapped, first_layout_block):
        assert abs(mapped_value - float(layout_value)) <= 2.0
    # And the first block bbox in page points is consistent with the same mapping.
    assert result.blocks[0]["bbox"] == pytest.approx(mapped, abs=0.01)


def test_real_mineru_single_page_image_upload_uses_caller_page() -> None:
    page = audit_pages()[2]
    archive_path = AUDIT / "mineru_raw" / "mineru_p0001_image.zip"
    result = MinerUCloudV4Adapter().parse(archive_path.read_bytes(), context_for(page))

    assert result.page_number_source == "caller_assigned"
    assert result.regions
    assert all(region.page_number == page["page_number"] for region in result.regions)
    assert all(region.page_number_source == "caller_assigned" for region in result.regions)
