"""V1.2 canonical document schema, model relations and V1.1 migration."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pymupdf as fitz
import pytest
from jsonschema import Draft202012Validator

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.models import (
    migrate_document_to_v12,
    normalize_page_relations,
    validate_document_model,
)
from pdf_recognition_engine.validation import (
    load_document_compatible,
    validate_document,
)

ROOT = Path(__file__).resolve().parents[2]
V12_SCHEMA = ROOT / "schemas" / "document.v1.2.schema.json"
V11_SAMPLE = ROOT / "examples" / "correction_example.json"
V10_SAMPLE = ROOT / "examples" / "document.sample.json"
V12_SAMPLE = ROOT / "examples" / "document.v1.2.sample.json"


def v12_document() -> dict:
    return migrate_document_to_v12(json.loads(V11_SAMPLE.read_text(encoding="utf-8")))


def test_v12_schema_is_meta_valid_and_declares_required_relations() -> None:
    schema = json.loads(V12_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["properties"]["schema_version"]["const"] == "1.2.0"
    page = schema["properties"]["pages"]["items"]
    assert "regions" in page["required"]
    assert "regions" in page["properties"]
    block = page["properties"]["blocks"]["items"]
    assert "region_ids" in block["required"]
    assert block["properties"]["region_ids"]["type"] == "array"
    assert "qualityReport" in schema["$defs"]
    assert "routePlan" in schema["$defs"]


def test_v12_sample_and_migrated_v11_validate_under_v12() -> None:
    migrated = v12_document()
    assert migrated["schema_version"] == "1.2.0"
    assert validate_document(migrated) == []
    assert validate_document_model(migrated) == []
    sample = json.loads(V12_SAMPLE.read_text(encoding="utf-8"))
    assert sample["schema_version"] == "1.2.0"
    assert validate_document(sample) == []
    # V1.1 source data stays valid under V1.1 and the old sample is untouched.
    original = json.loads(V11_SAMPLE.read_text(encoding="utf-8"))
    assert original["schema_version"] == "1.1.0"
    assert validate_document(original) == []


def test_v10_and_v11_documents_migrate_to_v12_without_losing_data() -> None:
    for path in (V10_SAMPLE, V11_SAMPLE):
        original = json.loads(path.read_text(encoding="utf-8"))
        snapshot = copy.deepcopy(original)
        migrated = migrate_document_to_v12(original)
        assert original == snapshot
        assert validate_document(original) == []
        assert migrated["schema_version"] == "1.2.0"
        assert validate_document(migrated) == []
        assert migrated["migration"]["from_schema_version"] == original["schema_version"]
        # Assets and raw provider evidence are never modified.
        assert migrated["assets"] == original["assets"]
        for page_original, page_migrated in zip(original["pages"], migrated["pages"]):
            assert len(page_migrated["regions"]) >= len(
                [
                    block
                    for block in page_original["blocks"]
                    if isinstance(block.get("source_region"), dict)
                ]
            )
            for block in page_migrated["blocks"]:
                assert "source_region" not in block
                assert isinstance(block["region_ids"], list)
                for region_id in block["region_ids"]:
                    assert region_id in {
                        region["region_id"] for region in page_migrated["regions"]
                    }


def test_migration_preserves_embedded_region_content() -> None:
    original = json.loads(V11_SAMPLE.read_text(encoding="utf-8"))
    embedded = [
        block["source_region"]
        for block in original["pages"][0]["blocks"]
        if isinstance(block.get("source_region"), dict)
    ]
    migrated = migrate_document_to_v12(original)
    regions = {region["region_id"]: region for region in migrated["pages"][0]["regions"]}
    for region in embedded:
        migrated_region = regions[region["region_id"]]
        for key, value in region.items():
            assert migrated_region[key] == value


def test_migration_is_idempotent_and_rejects_conflicts() -> None:
    migrated = v12_document()
    again = migrate_document_to_v12(migrated)
    assert again == migrated

    broken = json.loads(V11_SAMPLE.read_text(encoding="utf-8"))
    page = broken["pages"][0]
    region = next(
        block["source_region"]
        for block in page["blocks"]
        if isinstance(block.get("source_region"), dict)
    )
    conflicting = copy.deepcopy(region)
    conflicting["text"] = "conflicting legacy region text"
    page["regions"] = [conflicting]
    with pytest.raises(ValueError, match="conflicts with an existing Page.regions"):
        migrate_document_to_v12(broken)


def test_v12_schema_rejects_missing_page_regions_and_block_region_ids() -> None:
    document = v12_document()
    without_regions = copy.deepcopy(document)
    without_regions["pages"][0].pop("regions")
    errors = validate_document(without_regions)
    assert any("regions" in error and "required" in error for error in errors)

    without_ids = copy.deepcopy(document)
    for block in without_ids["pages"][0]["blocks"]:
        block.pop("region_ids")
    errors = validate_document(without_ids)
    assert any("region_ids" in error for error in errors)


def test_v12_model_rejects_duplicate_region_ids_and_unknown_references() -> None:
    document = v12_document()
    page = document["pages"][0]
    first = copy.deepcopy(page["regions"][0])
    page["regions"].append(first)
    errors = validate_document(document)
    assert any("duplicate region_id" in error for error in errors)

    document = v12_document()
    page = document["pages"][0]
    page["blocks"][0]["region_ids"].append("p1_missing_region")
    errors = validate_document(document)
    assert any("unknown region" in error for error in errors)


def test_v12_model_rejects_region_page_mismatch_and_missing_asset_reference() -> None:
    document = v12_document()
    document["pages"][0]["regions"][0]["page_number"] = 2
    assert any("does not match owning page" in error for error in validate_document(document))

    document = v12_document()
    document["pages"][0]["regions"][0]["source_asset_id"] = "assets/missing.png"
    assert any(
        "source_asset_id" in error and "does not reference" in error
        for error in validate_document(document)
    )

    document = v12_document()
    document["pages"][0]["regions"][0].pop("source_asset_id")
    assert any("has no source_asset_id" in error for error in validate_document(document))


def test_v12_model_requires_explicit_coordinate_system_and_provider_payload() -> None:
    document = v12_document()
    document["pages"][0]["regions"][0]["provider"] = "mineru"
    document["pages"][0]["regions"][0]["provider_payload_asset_id"] = None
    document["pages"][0]["regions"][0].pop("coordinate_system", None)
    document["pages"][0]["regions"][0]["bbox"] = {
        "format": "xyxy",
        "coordinates": [0, 0, 10, 10],
    }
    errors = validate_document(document)
    assert any("provider_payload_asset_id" in error for error in errors)
    assert any("coordinate_system" in error for error in errors)


def test_v12_model_rejects_inconsistent_legacy_embedded_region() -> None:
    document = v12_document()
    page = document["pages"][0]
    region = page["regions"][0]
    page["blocks"][0]["region_ids"] = [region["region_id"]]
    page["blocks"][0]["source_region"] = {**region, "text": "mismatch"}
    errors = validate_document(document)
    assert any("disagrees with Page.regions" in error for error in errors)


def test_v12_engine_output_uses_canonical_relations(tmp_path: Path) -> None:
    source = tmp_path / "native.pdf"
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_text((45, 75), "A clean native PDF page with extractable text.", fontsize=12)
    page.insert_text((45, 120), "A second line for stable native extraction.", fontsize=11)
    document.save(source)
    document.close()

    output = run_document(
        source,
        tmp_path / "out",
        settings=Settings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out"),
    )
    assert output["schema_version"] == "1.2.0"
    assert validate_document(output) == []
    for page in output["pages"]:
        assert isinstance(page["regions"], list)
        for block in page["blocks"]:
            assert "source_region" not in block
            assert isinstance(block["region_ids"], list)


def test_v12_engine_provider_output_has_region_references(tmp_path: Path) -> None:
    payload = (
        b'{"result":{"ocrResults":[{"prunedResult":{"rec_texts":["Page text"],'
        b'"rec_scores":[0.91],"rec_polys":[[[10,20],[110,20],[110,60],[10,60]]]}}]}}\n'
    )

    class ReplayProvider:
        provider_name = "paddleocr"

        def capabilities(self):
            raise NotImplementedError

        def parse_page(self, page_input, task_type):
            from pdf_recognition_engine.adapters.base import page_context_from_input
            from pdf_recognition_engine.adapters.paddle_v2 import (
                PaddleAIStudioJobsV2Adapter,
            )
            from pdf_recognition_engine.evidence import archive_provider_payload
            from pdf_recognition_engine.providers.base import ProviderResult

            asset, warnings = archive_provider_payload(
                page_input.document_dir,
                provider="paddleocr",
                page_number=page_input.page_number,
                payload=payload,
                suffix=".jsonl",
                asset_type="provider_raw_json",
                api_version="api/v2",
                model="PP-OCRv6",
                task_type=task_type,
            )
            context = page_context_from_input(
                page_input, payload_asset_id=asset["asset_id"] if asset else None
            )
            result = PaddleAIStudioJobsV2Adapter().parse(payload, context)
            return ProviderResult(
                provider="paddleocr",
                model_sku="PP-OCRv6",
                api_version="api/v2",
                blocks=result.blocks,
                raw_response_sha256=asset["sha256"],
                warnings=warnings + result.warnings,
                status="success",
                assets=[asset],
                regions=[region.to_dict() for region in result.regions],
                adapter_metadata=result.to_metadata(),
            )

    import io

    from PIL import Image

    image_bytes = io.BytesIO()
    Image.new("RGB", (420, 600), "white").save(image_bytes, format="PNG")
    source = tmp_path / "scan.pdf"
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    document.save(source)
    document.close()

    output = run_document(
        source,
        tmp_path / "out",
        settings=Settings(
            cache_dir=tmp_path / "cache",
            output_dir=tmp_path / "out",
            min_request_interval_seconds=0,
        ),
        providers={"paddle_text_ocr": ReplayProvider()},
    )
    page = output["pages"][0]
    assert validate_document(output) == []
    assert page["regions"]
    region_ids = {region["region_id"] for region in page["regions"]}
    provider_blocks = [block for block in page["blocks"] if block["provider"] == "paddleocr"]
    assert provider_blocks
    for block in provider_blocks:
        assert "source_region" not in block
        assert block["region_ids"]
        assert set(block["region_ids"]).issubset(region_ids)
    assert all(region["source_asset_id"] == page["source_page_asset_id"] for region in page["regions"])
    assert all(region["provider_payload_asset_id"] for region in page["regions"])


def test_normalize_page_relations_moves_source_region_without_duplication() -> None:
    region = {
        "region_id": "p1_r1",
        "page_number": 1,
        "provider": "paddleocr",
        "provider_stage": "raw_ocr",
        "granularity": "line",
        "text": "x",
        "score_status": "partially_available",
        "source_asset_id": "assets/page-0001.png",
        "provider_payload_asset_id": "provider/paddleocr/page-0001.jsonl",
        "bbox": {
            "format": "xyxy",
            "coordinates": [0, 0, 10, 10],
            "coordinate_system": "pixel_top_left",
            "coordinate_frame": "ocr_input_image",
        },
    }
    page = {
        "page_number": 1,
        "regions": [],
        "blocks": [
            {"block_id": "b1", "type": "paragraph", "text": "x", "source_region": dict(region)}
        ],
    }
    normalize_page_relations(page)
    assert len(page["regions"]) == 1
    stored = page["regions"][0]
    assert stored["region_id"] == "p1_r1"
    assert stored["source_asset_id"] == "assets/page-0001.png"
    assert stored["coordinate_system"] == "pixel_top_left"
    assert stored["alignment_status"] == "not_applicable"
    assert "source_region" not in page["blocks"][0]
    assert page["blocks"][0]["region_ids"] == ["p1_r1"]


def test_load_document_compatible_reads_v11_and_migrates(tmp_path: Path) -> None:
    raw = tmp_path / "document.json"
    raw.write_text(V11_SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    assert load_document_compatible(raw)["schema_version"] == "1.1.0"
    migrated = load_document_compatible(raw, target_version="1.2.0")
    assert migrated["schema_version"] == "1.2.0"
    assert validate_document(migrated) == []


def test_geometry_less_region_is_explicitly_unknown_and_valid() -> None:
    # PaddleOCR structure output contains markdown image references that have
    # no bbox at all; V1.2 must state that explicitly instead of failing schema
    # validation of the whole document.
    document = v12_document()
    page = document["pages"][0]
    page["regions"].append(
        {
            "region_id": "p1_paddle_markdown_0001",
            "page_number": page["page_number"],
            "provider": "paddleocr",
            "provider_stage": "postprocessed_parser_output",
            "granularity": "block",
            "text": "",
            "bbox": None,
            "provider_bbox": None,
            "score_status": "not_provided",
            "source_asset_id": "assets/page-0001.png",
            "provider_payload_asset_id": "provider/mineru/page-0001.zip",
            "alignment_status": "unverified",
        }
    )
    normalize_page_relations(page)
    region = next(r for r in page["regions"] if r["region_id"] == "p1_paddle_markdown_0001")
    assert region["coordinate_system"] == "unknown"
    assert region["alignment_status"] == "not_applicable"
    assert validate_document(document) == []
