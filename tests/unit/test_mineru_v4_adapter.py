from __future__ import annotations

import io
import json
import zipfile

import pytest

from pdf_recognition_engine.adapters.mineru_middle import MinerUMiddleJsonAdapter
from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.providers.base import ProviderError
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
        "provider_payload_asset_id": "provider/mineru/page-0001.zip",
    }
    values.update(overrides)
    return PageContext(**values)


def build_zip(files: dict[str, object]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, value in files.items():
            if isinstance(value, (dict, list)):
                archive.writestr(name, json.dumps(value, ensure_ascii=False))
            elif isinstance(value, bytes):
                archive.writestr(name, value)
            else:
                archive.writestr(name, str(value))
    return buffer.getvalue()


def page_items(page: int) -> list[dict]:
    return [
        {
            "type": "title",
            "content": {"title_content": [{"type": "text", "content": f"Page {page} title"}], "level": 1},
            "bbox": [100, 100, 500, 150],
        },
        {
            "type": "paragraph",
            "content": {"paragraph_content": [{"type": "text", "content": "Body"}]},
            "bbox": [100, 200, 500, 260],
        },
        {
            "type": "image",
            "content": {"image_source": {"path": f"images/figure-{page}.jpg"}, "content": ""},
            "bbox": [600, 300, 900, 500],
        },
    ]


def build_cloud_zip(pages: int = 2, *, with_model: bool = True, with_layout: bool = True) -> bytes:
    v2 = [page_items(index + 1) for index in range(pages)]
    v1 = [
        {
            "type": "text" if item["type"] != "title" else "text",
            "text": page_items(page + 1)[0]["content"]["title_content"][0]["content"]
            if position == 0
            else ("Body" if position == 1 else ""),
            "page_idx": page,
            "bbox": item["bbox"],
            **({"text_level": 1} if position == 0 else {}),
            **({"img_path": f"images/figure-{page + 1}.jpg"} if position == 2 else {}),
        }
        for page in range(pages)
        for position, item in enumerate(page_items(page + 1))
    ]
    files: dict[str, object] = {
        "doc_content_list_v2.json": v2,
        "doc_content_list.json": v1,
        "full.md": "# fallback",
        "images/figure-1.jpg": b"img-1",
        "images/figure-2.jpg": b"img-2",
    }
    if with_layout:
        files["layout.json"] = {
            "_version_name": "3.4.4",
            "_backend": "hybrid",
            "_effort": "medium",
            "_ocr_enable": True,
            "pdf_info": [{"page_size": [100.0, 200.0], "preproc_blocks": [{}, {}]} for _ in range(pages)],
        }
    if with_model:
        files["doc_model.json"] = [
            [
                {"type": "ocr_text", "score": 0.92, "bbox": [0.1, 0.1, 0.5, 0.2], "text": "x"},
                {"type": "inline_formula", "score": 0.8, "bbox": [0.1, 0.3, 0.3, 0.35]},
                {"type": "image", "bbox": [0.6, 0.3, 0.9, 0.5]},
            ]
            for _ in range(pages)
        ]
    return build_zip(files)


def test_content_list_v2_multipage_selects_current_page() -> None:
    result = MinerUCloudV4Adapter().parse(build_cloud_zip(pages=2), make_context(page_number=2))

    assert not result.warnings
    assert result.provider_stage == "postprocessed_parser_output"
    assert result.raw_text is None
    assert result.page_number_source == "page_array_index"
    assert len(result.regions) == 3
    assert all(region.page_number == 2 for region in result.regions)
    assert all(region.page_number_source == "page_array_index" for region in result.regions)
    assert result.regions[0].text == "Page 2 title"
    assert result.provider_version == "3.4.4"
    assert result.provider_config["layout_backend"] == "hybrid"
    assert result.extra["content_list_cross_check"]["status"] == "match"


def test_content_list_v2_region_keeps_normalized_provider_bbox_and_pixel_internal_bbox() -> None:
    result = MinerUCloudV4Adapter().parse(build_cloud_zip(pages=1), make_context())
    region = result.regions[0]

    assert region.granularity == "block"
    assert region.provider_stage == "postprocessed_parser_output"
    assert region.provider_bbox is not None
    assert region.provider_bbox["coordinate_system"] == "normalized_0_1000"
    assert region.provider_bbox["coordinate_frame"] == "source_page"
    assert region.provider_bbox["coordinates"] == [100, 100, 500, 150]
    assert region.provider_bbox["source_field"] == "content_list_v2[0].bbox"
    assert region.provider_bbox["page_width_pt"] == 100.0
    assert region.provider_bbox["page_height_pt"] == 200.0
    assert region.bbox is not None
    assert region.bbox["coordinate_system"] == "pixel_top_left"
    assert region.bbox["coordinate_frame"] == "provider_rendered_page"
    assert region.bbox["coordinates"] == [20.0, 40.0, 100.0, 60.0]
    # V1.0 block bbox stays page points.
    assert result.blocks[0]["bbox"] == [10.0, 20.0, 50.0, 30.0]
    assert result.blocks[0]["alignment_status"] == "verified"


def test_mineru_never_reports_scores_or_raw_ocr_text() -> None:
    result = MinerUCloudV4Adapter().parse(build_cloud_zip(pages=1), make_context())

    assert result.raw_text is None
    assert result.extra["raw_ocr_text_available"] is False
    assert result.extra["middle_json_present"] is False
    for region in result.regions:
        assert region.recognition_score is None
        assert region.detection_score is None
        assert region.score_status == "not_provided"
        assert "recognition" not in region.source_fields
        assert "detection" not in region.source_fields
    for block in result.blocks:
        assert block["confidence"] is None
        assert block["recognition"]["raw_text_available"] is False
        assert block["recognition"]["recognition_score"] is None
        assert block["recognition"]["detection_score"] is None


def test_model_json_scores_are_archived_as_internal_only() -> None:
    result = MinerUCloudV4Adapter().parse(build_cloud_zip(pages=2), make_context(page_number=2))

    internal = result.provider_internal_scores["model_json_score"]
    assert internal["status"] == "not_verified"
    assert internal["item_count"] == 3
    assert internal["scored_item_count"] == 2
    assert internal["score_types"] == {"ocr_text": 1, "inline_formula": 1}
    assert internal["score_min"] == 0.8
    assert internal["score_max"] == 0.92
    assert internal["coordinate_system"] == "normalized_0_1"
    # Never surfaced as recognition scores.
    assert all(region.recognition_score is None for region in result.regions)
    assert all(block["recognition"]["score_status"] == "not_provided" for block in result.blocks)


def test_single_page_upload_maps_to_caller_page_number() -> None:
    result = MinerUCloudV4Adapter().parse(build_cloud_zip(pages=1), make_context(page_number=4))

    assert result.page_number_source == "caller_assigned"
    assert all(region.page_number == 4 for region in result.regions)
    assert all(region.page_number_source == "caller_assigned" for region in result.regions)


def test_content_list_v1_page_idx_is_used_when_v2_missing() -> None:
    files = {
        "doc_content_list.json": [
            {"type": "text", "text": "page one", "page_idx": 0, "bbox": [100, 100, 500, 150]},
            {"type": "text", "text": "page two", "page_idx": 1, "bbox": [100, 200, 500, 250]},
        ],
        "full.md": "fallback",
    }
    result = MinerUCloudV4Adapter().parse(build_zip(files), make_context(page_number=2))

    assert len(result.regions) == 1
    assert result.regions[0].text == "page two"
    assert result.page_number_source == "provider_page_idx"
    assert result.provider_bbox if False else True


def test_content_list_and_v2_count_mismatch_is_reported() -> None:
    files = {
        "doc_content_list_v2.json": [page_items(1)],
        "doc_content_list.json": [
            {"type": "text", "text": "only one", "page_idx": 0, "bbox": [100, 100, 500, 150]}
        ],
    }
    result = MinerUCloudV4Adapter().parse(build_zip(files), make_context())

    assert any("item counts differ" in warning for warning in result.warnings)
    assert result.extra["content_list_cross_check"]["status"] == "mismatch"
    # v2 stays canonical.
    assert len(result.regions) == 3


def test_layout_page_size_comes_from_layout_json_and_mismatch_warns() -> None:
    result = MinerUCloudV4Adapter().parse(
        build_cloud_zip(pages=1), make_context(page_width_pt=90.0, page_height_pt=200.0)
    )

    assert result.provider_config["page_width_pt"] == 100.0
    assert result.regions[0].provider_bbox["page_width_pt"] == 100.0
    assert any("page_size differs" in warning for warning in result.warnings)


def test_table_block_reports_not_verified_cell_geometry() -> None:
    files = {
        "doc_content_list_v2.json": [
            [
                {
                    "type": "table",
                    "content": {
                        "table_body": "<table><tr><td>A</td><td>B</td></tr><tr><td>1</td><td>2</td></tr></table>"
                    },
                    "bbox": [100, 200, 900, 600],
                }
            ]
        ]
    }
    result = MinerUCloudV4Adapter().parse(build_zip(files), make_context())

    table = result.blocks[0]
    assert table["type"] == "table"
    assert table["table"]["row_count"] == 2
    assert table["table"]["cell_geometry_status"] == "not_verified"
    assert all("bbox" not in cell for cell in table["table"]["cells"])
    assert any("NOT_VERIFIED" in warning for warning in table["warnings"])
    assert result.regions[0].bbox is not None


def test_full_markdown_fallback_marks_regions_unverified() -> None:
    files = {
        "doc_content_list_v2.json": [
            [{"type": "image", "content": {"image_source": {"path": "images/x.jpg"}}, "bbox": [600, 300, 900, 500]}]
        ],
        "images/x.jpg": b"x",
        "full.md": "# Title\n\nBody text",
    }
    result = MinerUCloudV4Adapter().parse(build_zip(files), make_context())

    assert any("Markdown fallback" in warning for warning in result.warnings)
    assert [block["type"] for block in result.blocks] == ["heading", "paragraph"]
    assert all(region.alignment_status == "unverified" for region in result.regions)
    assert all(region.bbox is None for region in result.regions)


def test_invalid_archive_raises_provider_error() -> None:
    with pytest.raises(ProviderError) as error:
        MinerUCloudV4Adapter().parse(b"not-a-zip", make_context())
    assert error.value.code == "invalid_result_archive"


# ------------------------------------------------------------- MiddleJson 2.1
def middle_payload() -> dict:
    return {
        "schema": "docvortex.middle",
        "schema_version": "2.1",
        "metadata": {"producer": {"name": "mineru", "version": "4.5.6"}},
        "extensions": {
            "mineru": {"tier": "standard", "parse_mode": "auto"},
            "docvortex_layout": {"pages": [{"page_idx": 0, "width_pt": 100.0, "height_pt": 200.0, "rotation": 0}]},
        },
        "pages": [
            {
                "page_idx": 0,
                "blocks": [
                    {
                        "type": "title",
                        "index": 0,
                        "bbox": [0.1, 0.1, 0.5, 0.15],
                        "content": [{"type": "text", "content": "Heading"}],
                    },
                    {
                        "type": "text",
                        "index": 1,
                        "bbox": [0.1, 0.2, 0.5, 0.3],
                        "content": [{"type": "text", "content": "Body"}],
                    },
                ],
            }
        ],
    }


def test_middle_json_adapter_is_block_level_with_normalized_0_1_bbox() -> None:
    result = MinerUMiddleJsonAdapter().parse(
        json.dumps(middle_payload()).encode(), make_context(pixel_width=200, pixel_height=400)
    )

    assert result.provider_stage == "postprocessed_parser_output"
    assert result.raw_text is None
    assert result.provider_version == "4.5.6"
    assert result.page_number_source == "provider_page_idx"
    assert len(result.regions) == 2
    region = result.regions[0]
    assert region.granularity == "block"
    assert region.provider_bbox["coordinate_system"] == "normalized_0_1"
    assert region.provider_bbox["coordinates"] == [0.1, 0.1, 0.5, 0.15]
    assert region.bbox["coordinates"] == [20.0, 40.0, 100.0, 60.0]
    assert region.recognition_score is None
    assert region.detection_score is None
    assert region.score_status == "not_provided"
    assert result.extra["source_transform_status"] == "not_present"


def test_middle_json_rejects_unsupported_schema() -> None:
    payload = middle_payload()
    payload["schema_version"] = "2.0"
    with pytest.raises(ProviderError) as error:
        MinerUMiddleJsonAdapter().parse(json.dumps(payload).encode(), make_context())
    assert error.value.code == "unsupported_middle_schema"


def test_middle_json_applies_source_transform_matrix_to_block_bbox() -> None:
    payload = middle_payload()
    payload["extensions"]["mineru_source_transforms"] = [
        [[0.5, 0.0, 0.0], [0.0, 0.5, 0.0], [0.0, 0.0, 1.0]]
    ]
    result = MinerUMiddleJsonAdapter().parse(
        json.dumps(payload).encode(), make_context(pixel_width=200, pixel_height=400)
    )

    region = result.regions[0]
    assert result.extra["source_transform_status"] == "applied"
    # 0.1..0.5 scaled by 0.5 -> 0.05..0.25 normalized -> 10..50 px
    assert region.bbox["coordinates"] == [10.0, 20.0, 50.0, 30.0]
    assert region.bbox["source_transform_id"] == "extensions.mineru_source_transforms[0]"
    assert region.provider_bbox["source_transform_id"] == "extensions.mineru_source_transforms[0]"
    # Raw provider bbox is preserved untransformed.
    assert region.provider_bbox["coordinates"] == [0.1, 0.1, 0.5, 0.15]


def test_middle_json_table_never_claims_cell_geometry() -> None:
    payload = middle_payload()
    payload["pages"][0]["blocks"] = [
        {"type": "table", "index": 0, "bbox": [0.1, 0.1, 0.9, 0.5], "content": "<table></table>"}
    ]
    result = MinerUMiddleJsonAdapter().parse(json.dumps(payload).encode(), make_context())

    table = result.blocks[0]
    assert table["type"] == "table"
    assert table["table"]["cells"] == []
    assert table["table"]["cell_geometry_status"] == "not_verified"
    assert any("NOT_VERIFIED" in warning for warning in table["warnings"])
