"""V1.1 schema and schema-version dispatcher tests (P1.5)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from pdf_recognition_engine.validation import load_validator, validate_document

ROOT = Path(__file__).resolve().parents[2]
V10_SCHEMA = ROOT / "schemas" / "document.schema.json"
V11_SCHEMA = ROOT / "schemas" / "document.v1.1.schema.json"
DOCS_V11_SCHEMA = ROOT / "docs" / "v1.1" / "schemas" / "document.schema.json"
V10_SAMPLE = ROOT / "examples" / "document.sample.json"
CORRECTION_SAMPLE = ROOT / "examples" / "correction_example.json"


def test_both_schema_files_are_meta_valid_and_v11_copies_match() -> None:
    v10 = json.loads(V10_SCHEMA.read_text(encoding="utf-8"))
    v11 = json.loads(V11_SCHEMA.read_text(encoding="utf-8"))
    docs_v11 = json.loads(DOCS_V11_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(v10)
    Draft202012Validator.check_schema(v11)
    assert v11 == docs_v11
    assert v11["properties"]["schema_version"]["const"] == "1.1.0"
    assert "bbox" in v11["$defs"]
    assert v11["properties"]["pages"]["items"]["properties"]["blocks"]["items"]["properties"]["text"]["type"] == [
        "string",
        "null",
    ]


def test_v10_sample_fails_v11_schema_only_on_schema_version() -> None:
    v11 = json.loads(V11_SCHEMA.read_text(encoding="utf-8"))
    validator = Draft202012Validator(v11)
    sample = json.loads(V10_SAMPLE.read_text(encoding="utf-8"))
    errors = list(validator.iter_errors(sample))
    assert len(errors) == 1
    assert list(errors[0].absolute_path) == ["schema_version"]


def test_correction_design_package_sample_is_valid_under_v11() -> None:
    sample = json.loads(CORRECTION_SAMPLE.read_text(encoding="utf-8"))

    assert sample["schema_version"] == "1.1.0"
    assert validate_document(sample) == []

    blocks = sample["pages"][0]["blocks"]
    # A missing confidence stays null and is never written as 0.
    assert blocks[0]["confidence"] is None
    # A table block keeps the cell geometry NOT_VERIFIED and claims no cells.
    assert blocks[1]["type"] == "table"
    assert blocks[1]["table"]["cell_geometry_status"] == "not_verified"
    assert blocks[1]["table"]["cells"] == []
    # The provider coordinate frame is preserved next to the unified bbox.
    assert blocks[0]["provider_bbox"]["coordinate_system"] == "normalized_0_1000"
    assert blocks[0]["source_region"]["provider_bbox"]["coordinate_system"] == "normalized_0_1000"
    # The raw provider payload is referenced as an archived asset.
    assert any(asset["type"] == "provider_raw_zip" for asset in sample["assets"])
    # The provider internal score is kept as evidence and is not an OCR score.
    attempt = sample["pages"][0]["processing_attempts"][0]
    assert attempt["adapter"]["provider_internal_scores"]["model_json_score"]["status"] == "not_verified"
    assert blocks[0]["recognition"]["recognition_score"] is None
    assert blocks[0]["recognition"]["detection_score"] is None


def test_validate_document_dispatches_on_schema_version() -> None:
    sample = json.loads(V10_SAMPLE.read_text(encoding="utf-8"))
    assert validate_document(sample) == []

    upgraded = copy.deepcopy(sample)
    upgraded["schema_version"] = "1.1.0"
    assert validate_document(upgraded) == []

    broken = copy.deepcopy(upgraded)
    broken["pages"][0]["blocks"][0]["confidence"] = 1.5
    assert validate_document(broken)

    explicit_v10 = validate_document(broken, schema_version="1.0.0")
    # The V1.0 schema does not know the 1.1 version constant.
    assert any("schema_version" in error for error in explicit_v10)


def test_v11_accepts_provider_evidence_fields() -> None:
    sample = json.loads(V10_SAMPLE.read_text(encoding="utf-8"))
    document = copy.deepcopy(sample)
    document["schema_version"] = "1.1.0"
    page = document["pages"][0]
    page["render_dpi"] = 200.0
    page["source_page_asset_id"] = "assets/page-0001.png"
    page["ocr_input_asset_id"] = "assets/page-0001.png"
    page["source_transform_status"] = "identity"
    block = page["blocks"][0]
    block["text"] = None
    block["confidence"] = None
    block["provider_bbox"] = {
        "format": "xyxy",
        "coordinates": [100, 200, 900, 600],
        "coordinate_system": "normalized_0_1000",
        "coordinate_frame": "source_page",
        "source_field": "content_list_v2[0].bbox",
        "page_width_pt": 595.0,
        "page_height_pt": 903.0,
    }
    block["recognition"] = {
        "provider_text": "",
        "provider_stage": "postprocessed_parser_output",
        "raw_text_available": False,
        "recognition_score": None,
        "detection_score": None,
        "score_status": "not_provided",
    }
    block["source_region"] = {
        "region_id": "p1_mineru_block_0001",
        "page_number": 1,
        "provider": "mineru",
        "provider_stage": "postprocessed_parser_output",
        "granularity": "block",
        "text": "",
        "score_status": "not_provided",
        "bbox": {
            "format": "xyxy",
            "coordinates": [0, 0, 10, 10],
            "coordinate_system": "pixel_top_left",
            "coordinate_frame": "source_page",
        },
    }
    document["assets"] = [
        {
            "asset_id": "provider/mineru/page-0001.zip",
            "type": "provider_raw_zip",
            "path": "provider/mineru/page-0001.zip",
            "sha256": "b" * 64,
        },
        {
            "asset_id": "assets/page-0001.png",
            "type": "ocr_input_image",
            "path": "assets/page-0001.png",
            "sha256": "c" * 64,
        },
    ]

    assert validate_document(document) == []

    invalid = copy.deepcopy(document)
    invalid["assets"][0]["type"] = "pdf_render"
    assert any("assets/0/type" in error for error in validate_document(invalid))


def test_load_validator_supports_explicit_version_and_custom_path() -> None:
    v11 = load_validator(schema_version="1.1.0")
    sample = json.loads(V10_SAMPLE.read_text(encoding="utf-8"))
    sample["schema_version"] = "1.1.0"
    assert list(v11.iter_errors(sample)) == []
    custom = load_validator(schema_path=V10_SCHEMA)
    assert list(custom.iter_errors(json.loads(V10_SAMPLE.read_text(encoding="utf-8")))) == []
