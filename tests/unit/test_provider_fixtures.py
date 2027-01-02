"""Mandatory provider fixture replay.

These tests never skip: the desensitised fixtures are committed with the
repository, so a clean clone can replay the real provider response structure
without the private audit package and without any paid API call.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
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


# ------------------------------------------------------------------ P0 safety
import importlib.util  # noqa: E402
import io  # noqa: E402
import re  # noqa: E402

import pytest  # noqa: E402

AUDIT_DIR = Path(__file__).resolve().parents[2] / "audit" / "v1.1-p0"
AUDIT_AVAILABLE = (AUDIT_DIR / "mineru_raw" / "mineru_pdf6p.zip").exists() and (
    AUDIT_DIR / "paddle_raw" / "paddle_p0001_ocrv6.jsonl"
).exists()


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "fixture_builder", FIXTURE_DIR / "build_fixtures.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILDER = _load_builder()


def _iter_fixture_json_strings():
    for entry in MANIFEST["fixtures"]:
        path = FIXTURE_DIR / entry["file"]
        if entry["file"].endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                for member in archive.namelist():
                    if member.endswith(".json"):
                        yield from _walk_strings(json.loads(archive.read(member)))
        else:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    yield from _walk_strings(json.loads(line))


def _walk_strings(value, path: str = "$", key: str | None = None):
    if isinstance(value, dict):
        for child_key, child in value.items():
            assert not BUILDER._looks_like_url(child_key)
            assert not BUILDER._UUID_RE.search(child_key)
            assert len(child_key) <= 64
            yield from _walk_strings(child, f"{path}.{child_key}", child_key)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk_strings(child, f"{path}[{index}]", key)
    elif isinstance(value, str):
        yield path, value, key


def test_every_json_string_at_every_nesting_level_is_synthetic() -> None:
    for path, value, key in _iter_fixture_json_strings():
        assert BUILDER._token_is_safe(value, key=key), (
            f"{path} under key {key!r} contains non-synthetic value"
        )


def test_all_zip_members_are_scanned_and_free_of_residue() -> None:
    for entry in MANIFEST["fixtures"]:
        payload = (FIXTURE_DIR / entry["file"]).read_bytes()
        assert BUILDER.scan_fixture_text_for_residue(entry["file"], payload) == []


def test_zip_member_names_have_no_document_uuid_or_original_images() -> None:
    with zipfile.ZipFile(MINERU_FIXTURE) as archive:
        names = archive.namelist()
        assert names
        for name in names:
            assert not BUILDER._UUID_RE.search(name), name
            assert "/" not in name or name.startswith("images/synthetic-")
        assert "document_model.json" in names
        assert "document_content_list_v2.json" in names
        assert "document_content_list.json" in names
        assert "full.md" in names
        assert "layout.json" in names
        image_names = [name for name in names if name.startswith("images/")]
        assert image_names
        for name in image_names:
            payload = archive.read(name)
            assert payload == BUILDER.SYNTHETIC_IMAGE_BYTES
            assert payload.startswith(b"\xff\xd8\xff\xe0synthetic")
            with pytest.raises(Exception):
                from PIL import Image

                with Image.open(io.BytesIO(payload)) as image:  # pragma: no cover
                    image.load()


def test_model_json_text_formulas_and_scores_are_sanitised() -> None:
    with zipfile.ZipFile(MINERU_FIXTURE) as archive:
        model = json.loads(archive.read("document_model.json"))
    assert isinstance(model, list) and len(model) == 1 and isinstance(model[0], list)
    items = model[0]
    assert items
    for item in items:
        for key in ("content", "text", "latex"):
            if key in item and item[key] is not None:
                assert isinstance(item[key], str)
                assert BUILDER._token_is_safe(item[key], key=key), item[key]
        if "bbox" in item:
            assert all(isinstance(value, (int, float)) for value in item["bbox"])
        if "score" in item and item["score"] is not None:
            assert isinstance(item["score"], (int, float))
        assert BUILDER._token_is_safe(str(item.get("type")), key="type")


def test_no_uuid_signed_url_or_credential_markers_remain_anywhere() -> None:
    placeholder_ids = {BUILDER.PLACEHOLDER_LOG_ID, BUILDER.PLACEHOLDER_UUID}
    forbidden = (
        "authorization=",
        "OSSAccessKeyId",
        "Signature=",
        "X-Amz-",
        "bearer ",
        "pplines-online",
        "bcebos.com",
        "aistudio-app.com",
        "token=",
    )
    for entry in MANIFEST["fixtures"]:
        path = FIXTURE_DIR / entry["file"]
        payload = path.read_bytes()
        if entry["file"].endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                text_parts = []
                for name in archive.namelist():
                    assert not BUILDER._UUID_RE.search(name)
                    raw = archive.read(name)
                    if name.endswith((".json", ".md")):
                        text_parts.append(raw.decode("utf-8"))
                combined = "\n".join(text_parts)
        else:
            combined = payload.decode("utf-8")
        for marker in forbidden:
            assert marker.lower() not in combined.lower(), f"{entry['file']} has {marker}"
        urls = re.findall(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"',}\]]+", combined)
        if entry["provider"] == "paddleocr":
            assert urls, "paddle fixtures should carry synthetic placeholder URLs"
        for url in urls:
            assert url.startswith("https://example.invalid/"), url
            assert "?" not in url and "=" not in url
        for uuid_value in BUILDER._UUID_RE.findall(combined):
            assert uuid_value in placeholder_ids, uuid_value
        assert "http://" not in combined.lower()


def test_paddle_fixtures_keep_coordinates_and_scores_but_no_payload_text() -> None:
    for filename in ("paddle_jobs_v2_ocrv6.jsonl", "paddle_jobs_v2_structurev3.jsonl"):
        lines = (FIXTURE_DIR / filename).read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        result = record["result"]
        assert record["logId"] == BUILDER.PLACEHOLDER_LOG_ID
        ocr = result["ocrResults"][0]["prunedResult"]
        assert len(ocr["rec_texts"]) == len(ocr["rec_polys"])
        assert len(ocr["rec_texts"]) == len(ocr["rec_scores"])
        assert all(
            BUILDER._token_is_safe(text, key="rec_texts") for text in ocr["rec_texts"]
        )
        assert all(
            isinstance(score, (int, float)) and not isinstance(score, bool)
            for score in ocr["rec_scores"]
        )
        # Signed URLs are replaced everywhere, including nested image fields.
        assert result["ocrResults"][0]["inputImage"].startswith("https://example.invalid/")
        assert result["ocrResults"][0]["ocrImage"].startswith("https://example.invalid/")
        for item in result.get("preprocessedImages", []):
            assert item.startswith("https://example.invalid/")


def _synthetic_paddle_payload(secret: str) -> dict:
    return {
        "logId": "12345678-1234-1234-1234-123456789abc",
        "result": {
            "dataInfo": {"width": 200, "height": 400, "type": "image"},
            "preprocessedImages": ["https://cdn.example/signed/input.jpg?token=SECRET"],
            "ocrResults": [
                {
                    "inputImage": "https://cdn.example/input.jpg?authorization=SECRET",
                    "ocrImage": "https://cdn.example/ocr.jpg?authorization=SECRET",
                    "prunedResult": {
                        "rec_texts": [secret, "第二段机密原文"],
                        "rec_scores": [0.91, 0.88],
                        "rec_polys": [
                            [[1, 2], [30, 2], [30, 20], [1, 20]],
                            [[1, 30], [40, 30], [40, 50], [1, 50]],
                        ],
                    },
                }
            ],
            "layoutParsingResults": [
                {
                    "markdown": {
                        "text": f"{secret}\n\n<table><tr><td>{secret}</td></tr></table>",
                        "images": {"imgs/original-name.jpg": "https://cdn.example/i.jpg?token=SECRET"},
                    },
                    "prunedResult": {
                        "parsing_res_list": [
                            {
                                "block_label": "text",
                                "block_content": secret,
                                "block_bbox": [1, 2, 30, 20],
                            },
                            {
                                "block_label": "formula",
                                "block_content": "SECRET_FORMULA_42",
                                "block_bbox": [1, 30, 40, 50],
                            },
                        ],
                        "formula_res_list": [
                            {
                                "rec_formula": "SECRET_FORMULA_42",
                                "dt_polys": [1, 30, 40, 50],
                            }
                        ],
                    },
                }
            ],
        },
    }


def test_sanitiser_removes_planted_secrets_at_any_nesting_level(tmp_path: Path) -> None:
    secret = "PLANTED-SECRET-DOCUMENT-TEXT"
    raw_path = tmp_path / "raw.jsonl"
    raw_path.write_text(
        json.dumps(_synthetic_paddle_payload(secret), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    target = tmp_path / "out.jsonl"
    BUILDER.build_paddle_fixture(raw_path, target)
    text = target.read_text(encoding="utf-8")
    for needle in (
        secret,
        "第二段机密原文",
        "SECRET_FORMULA_42",
        "original-name.jpg",
        "12345678-1234-1234-1234-123456789abc",
        "cdn.example",
        "token=SECRET",
        "authorization=SECRET",
    ):
        assert needle not in text
    assert BUILDER.scan_fixture_text_for_residue("out.jsonl", target.read_bytes()) == []

    record = json.loads(text.splitlines()[0])
    pruned = record["result"]["ocrResults"][0]["prunedResult"]
    assert pruned["rec_scores"] == [0.91, 0.88]
    assert pruned["rec_polys"] == [
        [[1, 2], [30, 2], [30, 20], [1, 20]],
        [[1, 30], [40, 30], [40, 50], [1, 50]],
    ]
    assert len(pruned["rec_texts"]) == 2
    parsing = record["result"]["layoutParsingResults"][0]["prunedResult"]["parsing_res_list"]
    assert [item["block_label"] for item in parsing] == ["text", "formula"]
    assert [item["block_bbox"] for item in parsing] == [[1, 2, 30, 20], [1, 30, 40, 50]]


def test_sanitiser_removes_planted_secrets_in_a_zip_archive(tmp_path: Path) -> None:
    secret = "PLANTED-SECRET-DOCUMENT-TEXT"
    raw_zip = tmp_path / "raw.zip"
    with zipfile.ZipFile(raw_zip, "w") as archive:
        archive.writestr(
            "11111111-2222-3333-4444-555555555555_content_list_v2.json",
            json.dumps(
                [
                    [
                        {
                            "type": "paragraph",
                            "content": {
                                "paragraph_content": [
                                    {"type": "text", "content": secret},
                                    {"type": "equation_inline", "content": "SECRET_LATEX_42"},
                                ]
                            },
                            "bbox": [100, 200, 300, 400],
                        }
                    ]
                ]
            ),
        )
        archive.writestr(
            "11111111-2222-3333-4444-555555555555_model.json",
            json.dumps(
                [[{"type": "text", "bbox": [0.1, 0.2, 0.3, 0.4], "score": 0.77, "content": secret}]]
            ),
        )
        archive.writestr("layout.json", json.dumps({"_version_name": "3.4.4", "pdf_info": [{"page_size": [100, 200]}]}))
        archive.writestr("full.md", f"# {secret}\n\nSECRET_LATEX_42")
        archive.writestr(
            "images/1111111111111111111111111111111111111111111111111111111111111111.jpg",
            b"\xff\xd8\xff\xe0real-original-image-bytes\xff\xd9",
        )
        archive.writestr("11111111-2222-3333-4444-555555555555_origin.pdf", b"%PDF-secret")
    target = tmp_path / "out.zip"
    BUILDER.build_mineru_fixture(raw_zip, target)
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert names
        for name in names:
            assert not BUILDER._UUID_RE.search(name)
        combined = "\n".join(
            archive.read(name).decode("utf-8", errors="ignore")
            for name in names
            if not name.startswith("images/")
        )
        assert secret not in combined
        assert "SECRET_LATEX_42" not in combined
        assert "real-original-image-bytes" not in combined
        image_payload = archive.read(next(name for name in names if name.startswith("images/")))
        assert image_payload == BUILDER.SYNTHETIC_IMAGE_BYTES
        model = json.loads(archive.read("document_model.json"))
        assert model[0][0]["bbox"] == [0.1, 0.2, 0.3, 0.4]
        assert model[0][0]["score"] == 0.77
        content = json.loads(archive.read("document_content_list_v2.json"))
        assert content[0][0]["bbox"] == [100, 200, 300, 400]
    assert BUILDER.scan_fixture_text_for_residue("out.zip", target.read_bytes()) == []


def test_fixture_generation_is_deterministic(tmp_path: Path) -> None:
    secret = "DETERMINISM-SECRET"
    raw_path = tmp_path / "raw.jsonl"
    raw_path.write_text(
        json.dumps(_synthetic_paddle_payload(secret), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    first = tmp_path / "first.jsonl"
    second = tmp_path / "second.jsonl"
    BUILDER.build_paddle_fixture(raw_path, first)
    BUILDER.build_paddle_fixture(raw_path, second)
    assert first.read_bytes() == second.read_bytes()


@pytest.mark.skipif(not AUDIT_AVAILABLE, reason="local audit package is not present")
def test_committed_fixtures_rebuild_byte_identically_from_the_audit(tmp_path: Path) -> None:
    paddle = tmp_path / "paddle.jsonl"
    structure = tmp_path / "structure.jsonl"
    mineru = tmp_path / "mineru.zip"
    BUILDER.build_paddle_fixture(AUDIT_DIR / "paddle_raw" / "paddle_p0001_ocrv6.jsonl", paddle)
    BUILDER.build_paddle_fixture(
        AUDIT_DIR / "paddle_raw" / "paddle_p0001_structurev3.jsonl", structure
    )
    BUILDER.build_mineru_fixture(AUDIT_DIR / "mineru_raw" / "mineru_pdf6p.zip", mineru)
    assert paddle.read_bytes() == PADDLE_FIXTURE.read_bytes()
    assert structure.read_bytes() == STRUCTURE_FIXTURE.read_bytes()
    assert mineru.read_bytes() == MINERU_FIXTURE.read_bytes()

def test_unknown_json_keys_are_replaced_and_unsafe_keys_are_flagged() -> None:
    raw_line = json.dumps({"Alice Smith": "restricted text"}, ensure_ascii=False) + "\n"
    raw_findings = BUILDER.scan_fixture_text_for_residue("raw.jsonl", raw_line.encode())
    assert raw_findings, "scanner must flag non-whitelisted key names"

    sanitized = BUILDER.sanitize_json_payload({"Alice Smith": "restricted text"})
    assert "Alice Smith" not in sanitized
    assert len(sanitized) == 1
    (key, value), = sanitized.items()
    assert BUILDER._REDACTED_KEY_RE.fullmatch(key), key
    assert BUILDER._token_is_safe(value)
    clean_line = json.dumps(sanitized, ensure_ascii=False) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", clean_line.encode()) == []


def test_dollar_prefixed_unknown_keys_are_flagged_in_jsonl_and_zip() -> None:
    payload = {"$Alice Smith": "示例文本 000"}
    raw_line = json.dumps(payload, ensure_ascii=False) + "\n"

    findings = BUILDER.scan_fixture_text_for_residue("raw.jsonl", raw_line.encode())
    assert any("non-whitelisted key" in finding for finding in findings), findings

    sanitized = BUILDER.sanitize_json_payload(payload)
    (safe_key, _), = sanitized.items()
    assert BUILDER._REDACTED_KEY_RE.fullmatch(safe_key), safe_key
    clean_line = json.dumps(sanitized, ensure_ascii=False) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", clean_line.encode()) == []

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("document_model.json", json.dumps(payload, ensure_ascii=False))
    findings = BUILDER.scan_fixture_text_for_residue("raw.zip", buffer.getvalue())
    assert any("non-whitelisted key" in finding for finding in findings), findings


def test_numbers_under_unknown_fields_are_removed_and_flagged() -> None:
    payload = {"identity_number": 987654321, "nested": {"patient_card": 123456789}}
    raw_line = json.dumps(payload, ensure_ascii=False) + "\n"
    raw_findings = BUILDER.scan_fixture_text_for_residue("raw.jsonl", raw_line.encode())
    assert raw_findings, "scanner must flag numbers under unknown fields"

    sanitized = BUILDER.sanitize_json_payload(payload)
    assert "identity_number" not in sanitized
    assert "nested" not in sanitized
    assert list(sanitized.values())[0] == 0
    nested_value = list(sanitized.values())[1]
    assert isinstance(nested_value, dict) and list(nested_value.values()) == [0]
    for key in sanitized:
        assert BUILDER._REDACTED_KEY_RE.fullmatch(key), key
    clean_line = json.dumps(sanitized, ensure_ascii=False) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", clean_line.encode()) == []

    nested_sanitized = BUILDER.sanitize_json_payload(
        {"outer": {"inner_number": 5551234, "inner_text": "secret note"}}
    )
    outer_key, outer_value = next(iter(nested_sanitized.items()))
    assert BUILDER._REDACTED_KEY_RE.fullmatch(outer_key)
    inner_values = list(outer_value.values())
    assert 0 in inner_values
    for inner_key, inner_value in outer_value.items():
        assert BUILDER._REDACTED_KEY_RE.fullmatch(inner_key)
        assert inner_value == 0 or BUILDER._token_is_safe(inner_value)


def test_unknown_archive_member_names_are_renamed_and_traversal_is_rejected(
    tmp_path: Path,
) -> None:
    secret = "PLANTED-SECRET-BINARY-PAYLOAD"
    raw_zip = tmp_path / "raw.zip"
    with zipfile.ZipFile(raw_zip, "w") as archive:
        archive.writestr("11111111-2222-3333-4444-555555555555_content_list_v2.json", "[]")
        archive.writestr("Alice Smith_model.json", json.dumps([[]]))
        archive.writestr("document_alice_smith.json", "[]")
        archive.writestr("sub/notes.txt", secret)
        archive.writestr("payload.bin", secret.encode("utf-8"))
        archive.writestr("full.md", f"# {secret}")
        archive.writestr("layout.json", json.dumps({"_version_name": "3.4.4", "pdf_info": []}))

    target = tmp_path / "out.zip"
    BUILDER.build_mineru_fixture(raw_zip, target)
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        for name in names:
            assert BUILDER._archive_member_name_is_safe(name), name
            assert "Alice" not in name
            assert "alice" not in name
            assert "payload" not in name
            assert "notes" not in name
        assert "document_content_list_v2.json" in names
        assert not any(name.startswith("sub/") for name in names)
        for name in names:
            payload = archive.read(name)
            assert secret.encode("utf-8") not in payload
            if not name.endswith(".json") and not name.endswith(".md") and not name.endswith(".txt"):
                assert payload == b""
    assert BUILDER.scan_fixture_text_for_residue("out.zip", target.read_bytes()) == []

    for bad_name in (
        "../Alice Smith_model.json",
        "sub/../../Alice Smith_model.json",
        "/absolute/Alice Smith_model.json",
        "sub\\..\\Alice Smith_model.json",
        "C:\\secret\\Alice Smith_model.json",
    ):
        with pytest.raises(ValueError, match="unsafe archive member path"):
            BUILDER._sanitize_archive_member_name(bad_name, {})
        bad_zip = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad_zip, "w") as archive:
            archive.writestr(bad_name, "[]")
        with pytest.raises(ValueError, match="unsafe archive member path"):
            BUILDER.build_mineru_fixture(bad_zip, tmp_path / "bad-out.zip")


def test_zip_scanner_inspects_every_member_including_unknown_suffixes() -> None:
    secret = "PLANTED-SECRET-BINARY-PAYLOAD"

    def zip_bytes(members: dict[str, bytes]) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, payload in members.items():
                archive.writestr(name, payload)
        return buffer.getvalue()

    buffered = zip_bytes(
        {
            "layout.json": json.dumps(
                {"_version_name": "3.4.4", "pdf_info": [{"page_size": [100, 200]}]}
            ).encode(),
            "full.md": BUILDER.synthetic_markdown(0).encode(),
            "payload.bin": secret.encode(),
        }
    )
    findings = BUILDER.scan_fixture_text_for_residue("scan.zip", buffered)
    assert any("payload.bin" in finding for finding in findings), findings

    synthetic_binary = zip_bytes(
        {
            "layout.json": json.dumps(
                {"_version_name": "3.4.4", "pdf_info": [{"page_size": [100, 200]}]}
            ).encode(),
            "full.md": BUILDER.synthetic_markdown(0).encode(),
            "member-0123456789ab.bin": secret.encode(),
        }
    )
    findings = BUILDER.scan_fixture_text_for_residue("scan.zip", synthetic_binary)
    assert any("unsupported member carries non-empty payload" in finding for finding in findings)

    clean_binary = zip_bytes(
        {
            "layout.json": json.dumps(
                {"_version_name": "3.4.4", "pdf_info": [{"page_size": [100, 200]}]}
            ).encode(),
            "full.md": BUILDER.synthetic_markdown(0).encode(),
            "member-0123456789ab.bin": b"",
        }
    )
    assert BUILDER.scan_fixture_text_for_residue("scan.zip", clean_binary) == []

    raw_json = zip_bytes(
        {
            "document_model.json": json.dumps(
                {"Alice Smith": "secret text", "identity_number": 987654321}
            ).encode()
        }
    )
    findings = BUILDER.scan_fixture_text_for_residue("scan.zip", raw_json)
    assert sum("non-whitelisted key" in finding for finding in findings) == 2
    assert any("numeric value under non-whitelisted field" in finding for finding in findings)


def test_zip_scanner_flags_path_traversal_member_names() -> None:
    for bad_name in ("../Alice Smith_model.json", "/absolute.json", "sub/../../x.json"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(bad_name, "[]")
        findings = BUILDER.scan_fixture_text_for_residue("scan.zip", buffer.getvalue())
        assert any("unsafe or non-whitelisted archive member name" in finding for finding in findings), findings



def test_boolean_and_null_values_under_unknown_fields_are_dropped_and_flagged() -> None:
    payload = {
        "patient_has_condition": True,
        "patient_is_smoker": False,
        "medical_flag": None,
        "nested": {
            "deep": [{"has_issue": True, "empty": None}, False, None, "kept text"]
        },
        "use_table_recognition": True,
        "return_word_box": False,
        "block_order": None,
        "content": None,
        "page_count": None,
    }
    raw_line = json.dumps(payload, ensure_ascii=False) + "\n"
    raw_findings = BUILDER.scan_fixture_text_for_residue("raw.jsonl", raw_line.encode())
    assert any("boolean under non-whitelisted field" in f for f in raw_findings), raw_findings
    assert any("null under non-whitelisted field" in f for f in raw_findings), raw_findings

    sanitized = BUILDER.sanitize_json_payload(payload)
    for dropped in (
        "patient_has_condition",
        "patient_is_smoker",
        "medical_flag",
        "nested",
    ):
        assert dropped not in sanitized
    for dropped_value in ("patient_has_condition", "patient_is_smoker", "medical_flag"):
        assert dropped_value not in sanitized
    assert sanitized["use_table_recognition"] is True
    assert sanitized["return_word_box"] is False
    assert sanitized["block_order"] is None
    assert sanitized["content"] is None
    assert sanitized["page_count"] is None
    # The nested object keeps only renamed keys and safe synthetic values.
    nested_out = [value for key, value in sanitized.items() if BUILDER._REDACTED_KEY_RE.fullmatch(key)]
    assert len(nested_out) == 1
    clean_line = json.dumps(sanitized, ensure_ascii=False) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", clean_line.encode()) == []

    nested_payload = {
        "container": {
            "patient_has_condition": True,
            "patient_is_smoker": False,
            "medical_flag": None,
            "text": "sensitive note",
        }
    }
    nested_sanitized = BUILDER.sanitize_json_payload(nested_payload)
    container_key, container = next(iter(nested_sanitized.items()))
    assert BUILDER._REDACTED_KEY_RE.fullmatch(container_key), container_key
    assert container == {"text": "示例文本 000"}
    nested_line = json.dumps(nested_sanitized, ensure_ascii=False) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", nested_line.encode()) == []


def test_boolean_and_null_bypass_is_flagged_in_jsonl_and_zip() -> None:
    payload = {"patient_has_condition": True, "medical_flag": None}
    raw_line = json.dumps(payload, ensure_ascii=False) + "\n"

    jsonl_findings = BUILDER.scan_fixture_text_for_residue("raw.jsonl", raw_line.encode())
    assert any("boolean under non-whitelisted field" in f for f in jsonl_findings), jsonl_findings
    assert any("null under non-whitelisted field" in f for f in jsonl_findings), jsonl_findings

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("document_model.json", "[[{\"flag\": true, \"empty\": null}]]")
    zip_findings = BUILDER.scan_fixture_text_for_residue("raw.zip", buffer.getvalue())
    assert any("boolean under non-whitelisted field" in f for f in zip_findings), zip_findings
    assert any("null under non-whitelisted field" in f for f in zip_findings), zip_findings

    assert BUILDER.sanitize_json_payload(payload) == {}


def test_enum_values_are_only_accepted_under_enum_fields() -> None:
    raw_line = json.dumps({"rec_texts": ["text"], "label": "text"}, ensure_ascii=False) + "\n"
    findings = BUILDER.scan_fixture_text_for_residue("raw.jsonl", raw_line.encode())
    assert any("rec_texts" in finding for finding in findings), findings
    assert not any("label" in finding for finding in findings), findings

    for key in ("text", "content", "rec_texts"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("document_model.json", json.dumps({key: ["image"]}, ensure_ascii=False))
        findings = BUILDER.scan_fixture_text_for_residue("raw.zip", buffer.getvalue())
        assert findings, f"{key} must not accept enum words as arbitrary text"

    sanitized = BUILDER.sanitize_json_payload({"rec_texts": ["text"], "label": "text"})
    assert sanitized["rec_texts"] == ["示例文本 000"]
    assert sanitized["label"] == "text"
    clean_line = json.dumps(sanitized, ensure_ascii=False) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", clean_line.encode()) == []

    # Enum values are only legal under the explicit enum keys.
    allowed = json.dumps(
        {"label": "text", "type": "paragraph", "block_label": "image"}, ensure_ascii=False
    ) + "\n"
    assert BUILDER.scan_fixture_text_for_residue("clean.jsonl", allowed.encode()) == []


def test_zip_scanner_rejects_duplicate_member_names_and_checks_every_entry(tmp_path: Path) -> None:
    def duplicate_zip(members: list[tuple[str, str]]) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, payload in members:
                archive.writestr(name, payload)
        return buffer.getvalue()

    # Earlier hidden member carries a key that would be skipped if the scanner
    # only read the last member by filename.
    hidden_secret = duplicate_zip(
        [
            ("document_model.json", json.dumps({"Alice Smith": "secret"})),
            ("document_model.json", "[]"),
        ]
    )
    findings = BUILDER.scan_fixture_text_for_residue("dup.zip", hidden_secret)
    assert any("duplicate archive member name" in f for f in findings), findings
    assert any("non-whitelisted key" in f for f in findings), findings

    clean_then_secret = duplicate_zip(
        [
            ("document_model.json", "[]"),
            ("document_model.json", json.dumps({"Alice Smith": "secret"})),
        ]
    )
    findings = BUILDER.scan_fixture_text_for_residue("dup.zip", clean_then_secret)
    assert any("duplicate archive member name" in f for f in findings), findings



    duplicate_input = tmp_path / "duplicate-input.zip"
    with zipfile.ZipFile(duplicate_input, "w") as archive:
        archive.writestr("document_model.json", "[]")
        archive.writestr("document_model.json", "[[{}]]")
    with pytest.raises(ValueError, match="duplicate archive member name"):
        BUILDER.build_mineru_fixture(duplicate_input, tmp_path / "out.zip")

# ------------------------------------------------- P0-1/P0-2/P1-1 hardening
def _zip_extra(payload: bytes = b"secret") -> bytes:
    """A well-formed ZIP extra-field TLV (custom header id + length + data)."""

    return struct.pack("<HH", 0xCAFE, len(payload)) + payload


def _zip_bytes(members: dict[str, bytes | str], *, metadata: dict | None = None) -> bytes:
    """Build a ZIP in memory, optionally attaching comments/extra fields."""

    metadata = metadata or {}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if metadata.get("archive_comment"):
            archive.comment = metadata["archive_comment"]
        for name, content in members.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            member_meta = (metadata.get("members") or {}).get(name, {})
            if member_meta.get("comment"):
                info.comment = member_meta["comment"]
            if member_meta.get("extra"):
                info.extra = member_meta["extra"]
            archive.writestr(info, content.encode("utf-8") if isinstance(content, str) else content)
    return buffer.getvalue()


def test_duplicate_json_keys_are_rejected_at_every_level() -> None:
    top_level = (
        '{"rec_texts": ["真实患者姓名"], "rec_texts": ["示例文本 001"]}\n'
    ).encode("utf-8")
    findings = BUILDER.scan_fixture_text_for_residue("dup_top.jsonl", top_level)
    assert findings
    joined = "\n".join(findings)
    assert "dup_top.jsonl:line1" in joined
    assert "duplicate JSON object key" in joined
    assert "'rec_texts'" in joined
    assert "at rec_texts" in joined

    nested = '{"result": {"value": 1, "value": 2}}\n'.encode("utf-8")
    findings = BUILDER.scan_fixture_text_for_residue("dup_nested.jsonl", nested)
    assert findings
    joined = "\n".join(findings)
    assert "dup_nested.jsonl:line1" in joined
    assert "duplicate JSON object key" in joined
    assert "result.value" in joined


def test_duplicate_json_keys_are_rejected_with_sensitive_value_before_or_after() -> None:
    secrets = ["真实患者姓名", "身份证号 110101199001011234"]
    for order in (0, 1):
        values = [secrets[0], "示例文本 000"]
        if order == 1:
            values.reverse()
        line = (
            '{"rec_texts": ['
            + json.dumps(values[0], ensure_ascii=False)
            + '], "rec_texts": ['
            + json.dumps(values[1], ensure_ascii=False)
            + ']}\n'
        ).encode("utf-8")
        findings = BUILDER.scan_fixture_text_for_residue("dup_secret.jsonl", line)
        assert any("duplicate JSON object key 'rec_texts'" in item for item in findings)
        # The scan reports the duplicate key location, not the sensitive value.
        assert all(secrets[0] not in item for item in findings)


def test_duplicate_json_keys_in_zip_members_are_rejected() -> None:
    top_level = _zip_bytes(
        {"layout.json": '{"pdf_info": [{"page_size": [100, 200]}], "pdf_info": []}'}
    )
    findings = BUILDER.scan_fixture_text_for_residue("dup_top.zip", top_level)
    assert findings
    joined = "\n".join(findings)
    assert "dup_top.zip:layout.json" in joined
    assert "duplicate JSON object key 'pdf_info'" in joined
    assert "at pdf_info" in joined

    nested = _zip_bytes(
        {"document_model.json": '{"nested": {"score": 1, "score": 2}}'}
    )
    findings = BUILDER.scan_fixture_text_for_residue("dup_nested.zip", nested)
    assert findings
    joined = "\n".join(findings)
    assert "dup_nested.zip:document_model.json" in joined
    assert "duplicate JSON object key 'score'" in joined
    assert "nested.score" in joined


def test_builders_reject_duplicate_json_keys(tmp_path: Path) -> None:
    raw_jsonl = tmp_path / "raw.jsonl"
    raw_jsonl.write_text(
        '{"result": {"rec_texts": ["示例文本 000"], "rec_texts": ["示例文本 001"]}}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate JSON object key"):
        BUILDER.build_paddle_fixture(raw_jsonl, tmp_path / "out.jsonl")

    raw_zip = tmp_path / "raw.zip"
    raw_zip.write_bytes(
        _zip_bytes({"document_model.json": '{"a": 1, "a": 2}'})
    )
    with pytest.raises(ValueError, match="duplicate JSON object key"):
        BUILDER.build_mineru_fixture(raw_zip, tmp_path / "out.zip")


def _clean_fixture_zip(**metadata) -> bytes:
    return _zip_bytes(
        {
            "layout.json": '{"pdf_info": [{"page_size": [100, 200]}]}',
            "full.md": BUILDER.synthetic_markdown(0),
        },
        metadata=metadata,
    )


def test_zip_metadata_is_scanned_and_empty_metadata_passes() -> None:
    assert BUILDER.scan_fixture_text_for_residue("clean.zip", _clean_fixture_zip()) == []

    comment = BUILDER.scan_fixture_text_for_residue(
        "comment.zip",
        _clean_fixture_zip(archive_comment=b"secret archive comment"),
    )
    assert any("unexpected ZIP archive comment" in item for item in comment)

    member_comment = BUILDER.scan_fixture_text_for_residue(
        "member_comment.zip",
        _clean_fixture_zip(members={"layout.json": {"comment": b"secret member comment"}}),
    )
    assert any(
        "member_comment.zip:layout.json" in item and "unexpected ZIP member comment" in item
        for item in member_comment
    )

    extra = BUILDER.scan_fixture_text_for_residue(
        "extra.zip",
        _clean_fixture_zip(
            members={"layout.json": {"extra": _zip_extra()}}
        ),
    )
    assert any(
        "extra.zip:layout.json" in item and "unexpected ZIP member extra field" in item
        for item in extra
    )


def test_multiple_members_with_metadata_are_each_flagged() -> None:
    payload = _zip_bytes(
        {
            "layout.json": '{"pdf_info": []}',
            "full.md": BUILDER.synthetic_markdown(0),
        },
        metadata={
            "members": {
                "layout.json": {"comment": b"c1", "extra": _zip_extra()},
                "full.md": {"comment": b"c2"},
            }
        },
    )
    findings = BUILDER.scan_fixture_text_for_residue("multi.zip", payload)
    joined = "\n".join(findings)
    assert "multi.zip:layout.json: unexpected ZIP member comment" in joined
    assert "multi.zip:layout.json: unexpected ZIP member extra field" in joined
    assert "multi.zip:full.md: unexpected ZIP member comment" in joined


def test_mineru_builder_discards_source_zip_metadata(tmp_path: Path) -> None:
    raw_zip = tmp_path / "raw.zip"
    raw_zip.write_bytes(
        _zip_bytes(
            {
                "11111111-2222-3333-4444-555555555555_content_list_v2.json": json.dumps(
                    [[{"type": "text", "content": {"paragraph_content": [{"type": "text", "content": "secret"}]}, "bbox": [1, 2, 3, 4]}]]
                ),
                "layout.json": json.dumps({"_version_name": "3.4.4", "pdf_info": [{"page_size": [100, 200]}]}),
                "full.md": "# secret",
            },
            metadata={
                "archive_comment": b"raw archive comment",
                "members": {
                    "layout.json": {"comment": b"raw member comment", "extra": _zip_extra()},
                    "full.md": {"comment": b"raw md comment"},
                },
            },
        )
    )
    target = tmp_path / "out.zip"
    BUILDER.build_mineru_fixture(raw_zip, target)
    with zipfile.ZipFile(target) as archive:
        assert archive.comment == b""
        for info in archive.infolist():
            assert info.comment == b""
            assert info.extra == b""
    assert BUILDER.scan_fixture_text_for_residue("out.zip", target.read_bytes()) == []


@pytest.mark.parametrize(
    "number_text",
    ["NaN", "Infinity", "-Infinity", "1e999", "-1e999"],
)
@pytest.mark.parametrize(
    "document",
    [
        '{value}',  # scalar/top-level number
        '{{"score": {value}}}',  # whitelisted score field
        '{{"bbox": [0, 0, {value}, 100]}}',  # whitelisted bbox
        '{{"rec_scores": [{value}]}}',  # whitelisted array element
        '{{"result": {{"detail": {{"score": {value}}}}}}}',  # nested object
    ],
)
def test_non_finite_numbers_are_rejected_in_jsonl(document: str, number_text: str) -> None:
    line = (document.format(value=number_text) + "\n").encode("utf-8")
    findings = BUILDER.scan_fixture_text_for_residue("nonfinite.jsonl", line)
    assert findings
    assert any("non-finite" in item.lower() for item in findings), findings


@pytest.mark.parametrize("number_text", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_non_finite_numbers_are_rejected_in_zip_json(number_text: str) -> None:
    payload = _zip_bytes(
        {
            "document_model.json": document_with_number(number_text),
            "layout.json": '{"pdf_info": [{"page_size": [100, 200]}]}',
        }
    )
    findings = BUILDER.scan_fixture_text_for_residue("nonfinite.zip", payload)
    assert findings
    assert any("document_model.json" in item and "non-finite" in item.lower() for item in findings), findings


def document_with_number(number_text: str) -> str:
    return '{"result": {"bbox": [0, 0, ' + number_text + ', 100], "score": ' + number_text + "}}"


@pytest.mark.parametrize(
    "value",
    [math.nan, math.inf, -math.inf, float("1e999")],
)
def test_sanitiser_never_preserves_non_finite_numbers(value: float) -> None:
    # A bare top-level number is replaced with a finite zero.
    top_level = BUILDER.sanitize_json_payload(value)
    assert isinstance(top_level, float) and math.isfinite(top_level)
    assert top_level == 0.0
    assert math.isfinite(json.loads(json.dumps(top_level, allow_nan=False)))

    payloads = [
        {"score": value},
        {"bbox": [0, 0, value, 100]},
        {"rec_scores": [value]},
        {"result": {"nested": {"score": value}}},
        {"bbox": [1, 2, 3, value]},
    ]
    for payload in payloads:
        sanitized = BUILDER.sanitize_json_payload(payload)
        serialized = json.dumps(sanitized, ensure_ascii=False, allow_nan=False)
        assert "NaN" not in serialized and "Infinity" not in serialized
        assert BUILDER.scan_fixture_text_for_residue("sanitized.jsonl", (serialized + "\n").encode()) == []


def test_builders_reject_non_finite_json_numbers(tmp_path: Path) -> None:
    raw_jsonl = tmp_path / "raw.jsonl"
    raw_jsonl.write_text('{"score": 1e999}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="non-finite"):
        BUILDER.build_paddle_fixture(raw_jsonl, tmp_path / "out.jsonl")

    raw_zip = tmp_path / "raw.zip"
    raw_zip.write_bytes(_zip_bytes({"layout.json": '{"pdf_info": [{"page_size": [NaN, 200]}]}'}))
    with pytest.raises(ValueError, match="non-finite"):
        BUILDER.build_mineru_fixture(raw_zip, tmp_path / "out.zip")
