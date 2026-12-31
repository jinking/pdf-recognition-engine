from __future__ import annotations

import json
from pathlib import Path

from pdf_recognition_engine.evidence import archive_provider_payload
from pdf_recognition_engine.utils import sha256_bytes


def test_archive_provider_payload_writes_bytes_and_registers_asset(tmp_path: Path) -> None:
    payload = b'{"result": {"rec_texts": ["hello"]}}\n'
    asset, warnings = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=payload,
        suffix=".jsonl",
        asset_type="provider_raw_json",
        api_version="api/v2",
        model="PP-OCRv6",
        task_type="text_ocr",
    )

    assert not warnings
    assert asset is not None
    assert asset["asset_id"] == "provider/paddleocr/page-0001.jsonl"
    assert asset["path"] == asset["asset_id"]
    assert asset["type"] == asset["kind"] == "provider_raw_json"
    assert asset["sha256"] == sha256_bytes(payload)
    assert asset["bytes"] == len(payload)
    archived = tmp_path / "provider" / "paddleocr" / "page-0001.jsonl"
    assert archived.read_bytes() == payload

    index = json.loads((tmp_path / "provider" / "index.json").read_text(encoding="utf-8"))
    assert index["index_version"] == "1.0.0"
    assert [entry["asset_id"] for entry in index["entries"]] == ["provider/paddleocr/page-0001.jsonl"]
    assert index["entries"][0]["sha256"] == asset["sha256"]


def test_archive_provider_payload_reuses_identical_bytes(tmp_path: Path) -> None:
    payload = b"PK\x03\x04zip-bytes"
    first, first_warnings = archive_provider_payload(
        tmp_path,
        provider="mineru",
        page_number=2,
        payload=payload,
        suffix=".zip",
        asset_type="provider_raw_zip",
    )
    second, second_warnings = archive_provider_payload(
        tmp_path,
        provider="mineru",
        page_number=2,
        payload=payload,
        suffix=".zip",
        asset_type="provider_raw_zip",
    )

    assert not first_warnings and not second_warnings
    assert first is not None and second is not None
    assert first["asset_id"] == second["asset_id"]
    assert first["archived_at"] == second["archived_at"]
    assert len(list((tmp_path / "provider" / "mineru").iterdir())) == 1


def test_archive_provider_payload_keeps_previous_bytes_on_rerun(tmp_path: Path) -> None:
    first, _ = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"first-revision",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )
    second, second_warnings = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"second-revision",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )

    assert not second_warnings
    assert first is not None and second is not None
    assert first["asset_id"] == "provider/paddleocr/page-0001.jsonl"
    assert second["asset_id"] != first["asset_id"]
    assert second["asset_id"].startswith("provider/paddleocr/page-0001-")
    assert second["asset_id"].endswith(".jsonl")
    assert (tmp_path / first["asset_id"]).read_bytes() == b"first-revision"
    assert (tmp_path / second["asset_id"]).read_bytes() == b"second-revision"

    index = json.loads((tmp_path / "provider" / "index.json").read_text(encoding="utf-8"))
    assert sorted(entry["sha256"] for entry in index["entries"]) == sorted(
        [first["sha256"], second["sha256"]]
    )


def test_archive_provider_payload_without_document_dir_reports_warning(tmp_path: Path) -> None:
    asset, warnings = archive_provider_payload(
        None,
        provider="paddleocr",
        page_number=1,
        payload=b"bytes",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )

    assert asset is None
    assert len(warnings) == 1
    assert "not archived" in warnings[0]


def test_archive_provider_payload_rejects_unknown_asset_type(tmp_path: Path) -> None:
    try:
        archive_provider_payload(
            tmp_path,
            provider="paddleocr",
            page_number=1,
            payload=b"bytes",
            suffix=".jsonl",
            asset_type="figure",
        )
    except ValueError as exc:
        assert "Unsupported raw provider asset type" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected ValueError")
