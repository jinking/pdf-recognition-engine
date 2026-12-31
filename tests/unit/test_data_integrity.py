"""P1.7 data integrity tests.

The contract is that provider internal scores reach the final document, that
raw provider evidence survives success, partial, failure and escalation, and
that the asset chain is verified instead of being assumed.
"""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.evidence import (
    archive_provider_payload,
    verify_asset_consistency,
)
from pdf_recognition_engine.providers.base import ProviderError, ProviderResult


def make_scan_pdf(path: Path) -> None:
    image_bytes = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (420, 600), "white").save(image_bytes, format="PNG")
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    document.save(path)
    document.close()


class ArchiveThenFailProvider:
    """Provider that archives its raw payload and then fails to parse it."""

    provider_name = "paddleocr"

    def __init__(self, payload: bytes):
        self.payload = payload
        self.calls = 0

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        self.calls += 1
        asset, _ = archive_provider_payload(
            page.document_dir,
            provider=self.provider_name,
            page_number=page.page_number,
            payload=self.payload,
            suffix=".jsonl",
            asset_type="provider_raw_json",
            api_version="api/v2",
            model="PP-OCRv6",
            task_type=task_type,
        )
        error = ProviderError(
            self.provider_name, "invalid_result_jsonl", "adapter failed after archiving"
        )
        error.attach_raw_payload(asset["asset_id"], asset["sha256"], asset["bytes"])
        raise error


class ArchiveThenSucceedProvider(ArchiveThenFailProvider):
    """Provider that archives its raw payload and returns a usable result."""

    provider_name = "paddleocr"
    asset_type = "provider_raw_json"
    suffix = ".jsonl"
    api_version = "api/v2"
    model = "PP-OCRv6"

    def parse_page(self, page, task_type):
        self.calls += 1
        asset, _ = archive_provider_payload(
            page.document_dir,
            provider=self.provider_name,
            page_number=page.page_number,
            payload=self.payload,
            suffix=self.suffix,
            asset_type=self.asset_type,
            api_version=self.api_version,
            model=self.model,
            task_type=task_type,
        )
        return ProviderResult(
            provider=self.provider_name,
            model_sku=self.model,
            api_version=self.api_version,
            blocks=[
                {
                    "block_id": f"p{page.page_number}_b1",
                    "type": "paragraph",
                    "text": "recognized text",
                    "bbox": [5, 5, 150, 30],
                    "reading_order": 1,
                    "provider": self.provider_name,
                    "warnings": [],
                }
            ],
            raw_response_sha256=asset["sha256"],
            assets=[asset],
            regions=[],
            adapter_metadata={
                "adapter_name": "paddle_ai_studio_jobs_v2",
                "adapter_version": "1.0.0",
                "raw_payload_asset_id": asset["asset_id"],
                "raw_payload_sha256": asset["sha256"],
                "raw_payload_bytes": asset["bytes"],
                "provider_internal_scores": {
                    "model_json_score": {
                        "status": "not_verified",
                        "score_max": 0.92,
                        "score_min": 0.8,
                    }
                },
                "adapter_extra": {"table_cell_geometry": "not_verified"},
            },
            provider_internal_scores={
                "model_json_score": {
                    "status": "not_verified",
                    "score_max": 0.92,
                    "score_min": 0.8,
                }
            },
            adapter_extra={"table_cell_geometry": "not_verified"},
        )


class ArchiveThenSucceedMinerUProvider(ArchiveThenSucceedProvider):
    """MinerU flavoured provider used for the escalation path."""

    provider_name = "mineru"
    asset_type = "provider_raw_zip"
    suffix = ".zip"
    api_version = "api/v4"
    model = "vlm"


def settings(tmp_path: Path) -> Settings:
    return Settings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out")


def test_provider_internal_scores_reach_the_processing_attempts(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = ArchiveThenSucceedProvider(b"raw jsonl bytes")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": provider},
    )

    attempt = document["pages"][0]["processing_attempts"][0]
    assert attempt["adapter"]["provider_internal_scores"]["model_json_score"]["status"] == (
        "not_verified"
    )
    assert attempt["adapter"]["adapter_extra"]["table_cell_geometry"] == "not_verified"
    # The internal score never becomes an OCR confidence.
    assert attempt["status"] == "success"
    assert document["pages"][0]["blocks"][0].get("confidence") is None


def test_failed_attempt_keeps_the_archived_raw_payload(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = ArchiveThenFailProvider(b'{"result":{}}\n')

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": provider},
    )

    page = document["pages"][0]
    attempt = page["processing_attempts"][0]
    assert attempt["status"] == "failed"
    assert attempt["error_code"] == "invalid_result_jsonl"
    assert attempt["raw_payload_asset_id"] == "provider/paddleocr/page-0001.jsonl"
    assert attempt["raw_payload_sha256"]
    assert attempt["raw_payload_bytes"] == len(b'{"result":{}}\n')
    archived = [
        asset for asset in document["assets"] if asset["type"] == "provider_raw_json"
    ]
    assert len(archived) == 1
    assert archived[0]["asset_id"] == attempt["raw_payload_asset_id"]
    assert archived[0]["sha256"] == attempt["raw_payload_sha256"]
    assert archived[0]["bytes"] == attempt["raw_payload_bytes"]


def test_escalation_keeps_the_evidence_of_the_failed_first_provider(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    first = ArchiveThenFailProvider(b'{"result":{}}\n')
    second = ArchiveThenSucceedMinerUProvider(b"raw zip bytes")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": first, "mineru_vlm": second},
    )

    page = document["pages"][0]
    providers_used = [attempt["provider"] for attempt in page["processing_attempts"]]
    # A failed attempt keeps the routing name; a successful one names the vendor.
    assert providers_used == ["paddle_text_ocr", "mineru"]
    raw_types = sorted(asset["type"] for asset in document["assets"] if "provider_raw" in asset["type"])
    assert raw_types == ["provider_raw_json", "provider_raw_zip"]
    for attempt in page["processing_attempts"]:
        assert attempt.get("raw_payload_asset_id")
        assert attempt.get("raw_payload_sha256")


def test_asset_consistency_detects_a_missing_file(tmp_path: Path) -> None:
    asset, _ = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"payload",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )
    (tmp_path / asset["path"]).unlink()

    problems = verify_asset_consistency(tmp_path, [asset])

    assert any("asset file is missing" in problem for problem in problems)


def test_asset_consistency_detects_a_sha256_mismatch(tmp_path: Path) -> None:
    asset, _ = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"payload",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )
    (tmp_path / asset["path"]).write_bytes(b"tampered")

    problems = verify_asset_consistency(tmp_path, [asset])

    assert any("sha256 does not match" in problem for problem in problems)


def test_asset_consistency_detects_an_index_entry_missing_from_the_assets(
    tmp_path: Path,
) -> None:
    archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"payload",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )

    problems = verify_asset_consistency(tmp_path, [])

    assert any(
        "missing from the document assets" in problem for problem in problems
    )


def test_different_responses_for_one_page_do_not_overwrite_old_evidence(
    tmp_path: Path,
) -> None:
    first, _ = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"first payload",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )
    second, _ = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b"second payload",
        suffix=".jsonl",
        asset_type="provider_raw_json",
    )

    assert first["asset_id"] != second["asset_id"]
    assert (tmp_path / first["path"]).read_bytes() == b"first payload"
    assert (tmp_path / second["path"]).read_bytes() == b"second payload"


def test_engine_rejects_an_inconsistent_asset_chain(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = ArchiveThenSucceedProvider(b"raw jsonl bytes")

    def broken(target, assets):
        return ["asset file is missing: provider/mineru/page-0001.zip"]

    monkeypatch.setattr(
        "pdf_recognition_engine.engine.verify_asset_consistency", broken
    )

    try:
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider},
        )
    except ValueError as error:
        assert "Asset consistency check failed" in str(error)
    else:
        raise AssertionError("inconsistent asset chain was not rejected")
