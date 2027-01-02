"""P1.7 data integrity tests.

The contract is that provider internal scores reach the final document, that
raw provider evidence survives success, partial, failure and escalation, and
that the asset chain is verified instead of being assumed.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest

import pdf_recognition_engine.engine as engine_module
import pdf_recognition_engine.evidence as evidence_module
import pdf_recognition_engine.providers.mineru as mineru_module
from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.evidence import (
    ProviderEvidenceError,
    archive_provider_payload,
    load_provider_index,
    verify_asset_consistency,
)
from pdf_recognition_engine.ingestion import PageAsset
from pdf_recognition_engine.providers.base import PageInput, ProviderError, ProviderResult
from pdf_recognition_engine.providers.mineru import MinerUProvider
from pdf_recognition_engine.routing import RouteDecision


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
    output_root = tmp_path / "out"
    document_id = f"doc_{hashlib.sha256(source.read_bytes()).hexdigest()[:20]}"
    target = output_root / document_id
    staging = output_root / f".{document_id}.staging"
    assert not target.exists()
    assert not list(output_root.rglob("document.json"))
    assert (staging / "checkpoint.document.json").exists()
    assert not (staging / "document.json").exists()
    output_root = tmp_path / "out"
    document_id = f"doc_{hashlib.sha256(source.read_bytes()).hexdigest()[:20]}"
    target = output_root / document_id
    staging = output_root / f".{document_id}.staging"
    assert not target.exists()
    assert not list(output_root.rglob("document.json"))
    assert (staging / "checkpoint.document.json").exists()
    assert not (staging / "document.json").exists()


# ------------------------------------------------ P1.7 recoverable publish
def _document_id(source: Path) -> str:
    return f"doc_{hashlib.sha256(source.read_bytes()).hexdigest()[:20]}"


def _published_paths(tmp_path: Path, source: Path) -> tuple[Path, Path, Path]:
    output_root = tmp_path / "out"
    document_id = _document_id(source)
    return (
        output_root / document_id,
        output_root / f".{document_id}.staging",
        output_root / f".{document_id}.previous",
    )


def test_successful_publish_marks_manifest_published_and_removes_staging(
    tmp_path: Path,
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"raw jsonl bytes")},
    )
    target, staging, previous = _published_paths(tmp_path, source)
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))

    assert document["document"]["status"] == "completed"
    assert manifest["artifact_state"] == "published"
    assert manifest["checkpoint"] is False
    assert manifest["document_status"] == "completed"
    assert manifest["published_at"]
    assert manifest["validated_at"]
    assert manifest["published_at"] >= manifest["validated_at"]
    assert not staging.exists()
    assert not previous.exists()
    assert (target / "document.json").is_file()
    assert (target / "document.md").is_file()


def test_schema_failure_leaves_no_completed_formal_artifact(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = ArchiveThenSucceedProvider(b"raw jsonl bytes")
    monkeypatch.setattr(
        engine_module,
        "validate_document",
        lambda document, schema_path=None: ["injected schema failure"],
    )

    with pytest.raises(ValueError, match="JSON Schema validation"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider},
        )

    target, staging, _ = _published_paths(tmp_path, source)
    assert not target.exists()
    assert not list((tmp_path / "out").rglob("document.json"))
    assert (staging / "checkpoint.document.json").exists()
    checkpoint_manifest = json.loads(
        (staging / "checkpoint.manifest.json").read_text(encoding="utf-8")
    )
    assert checkpoint_manifest["artifact_state"] == "processing"
    assert checkpoint_manifest["checkpoint"] is True


def test_failed_schema_rerun_preserves_existing_published_artifact(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"first payload")},
    )
    target, staging, _ = _published_paths(tmp_path, source)
    old_document = (target / "document.json").read_bytes()
    old_manifest = (target / "manifest.json").read_bytes()

    monkeypatch.setattr(
        engine_module,
        "validate_document",
        lambda document, schema_path=None: ["injected schema failure"],
    )
    with pytest.raises(ValueError, match="JSON Schema validation"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"second payload")},
        )

    assert (target / "document.json").read_bytes() == old_document
    assert (target / "manifest.json").read_bytes() == old_manifest
    assert json.loads(old_manifest)["artifact_state"] == "published"
    assert staging.exists()
    assert (staging / "checkpoint.document.json").exists()
    assert not (staging / "document.json").exists()


def test_failed_asset_rerun_preserves_existing_published_artifact(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"first payload")},
    )
    target, staging, _ = _published_paths(tmp_path, source)
    old_document = (target / "document.json").read_bytes()

    monkeypatch.setattr(
        engine_module,
        "verify_asset_consistency",
        lambda root, assets: ["injected asset failure"],
    )
    with pytest.raises(ValueError, match="Asset consistency check failed"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"second payload")},
        )

    assert (target / "document.json").read_bytes() == old_document
    assert json.loads((target / "manifest.json").read_text())["artifact_state"] == "published"
    assert not (staging / "document.json").exists()
    assert (staging / "checkpoint.document.json").exists()


def test_manifest_failure_discards_candidate_and_resume_publishes(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = ArchiveThenSucceedProvider(b"raw jsonl bytes")
    original_verify_manifest = engine_module.verify_manifest_artifacts
    monkeypatch.setattr(
        engine_module,
        "verify_manifest_artifacts",
        lambda *args, **kwargs: ["injected manifest failure"],
    )

    with pytest.raises(ValueError, match="Manifest verification failed"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider},
        )

    target, staging, _ = _published_paths(tmp_path, source)
    assert not target.exists()
    assert (staging / "checkpoint.document.json").exists()
    assert not (staging / "document.json").exists()
    assert not (staging / "document.md").exists()
    assert not (staging / "manifest.json").exists()
    calls_after_failure = provider.calls
    assert calls_after_failure == 1

    monkeypatch.setattr(
        engine_module, "verify_manifest_artifacts", original_verify_manifest
    )
    resumed = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": provider},
        resume=True,
    )
    assert provider.calls == calls_after_failure
    assert "Reused completed page" in resumed["processing"]["pages"][0]["route_decision"]["reason"]
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["artifact_state"] == "published"
    assert not staging.exists()


def test_publish_interruption_before_swap_restores_old_target(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"first payload")},
    )
    target, staging, previous = _published_paths(tmp_path, source)
    old_document = (target / "document.json").read_bytes()
    old_manifest = (target / "manifest.json").read_bytes()

    original_install = engine_module._install_staging_directory

    def interrupted_install(staging_dir: Path, target_dir: Path) -> None:
        raise OSError("simulated interruption during directory swap")

    monkeypatch.setattr(engine_module, "_install_staging_directory", interrupted_install)
    with pytest.raises(OSError, match="simulated interruption"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"second payload")},
        )

    assert (target / "document.json").read_bytes() == old_document
    assert (target / "manifest.json").read_bytes() == old_manifest
    assert not previous.exists()
    validated_manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
    assert validated_manifest["artifact_state"] == "validated"
    assert validated_manifest["checkpoint"] is False
    assert (staging / "document.json").exists()

    monkeypatch.setattr(engine_module, "_install_staging_directory", original_install)
    resumed = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"second payload")},
        resume=True,
    )
    assert resumed["document"]["status"] == "completed"
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["artifact_state"] == "published"
    assert not staging.exists()
    assert not previous.exists()


def test_publish_interruption_after_install_is_finalized_on_recovery(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"first payload")},
    )
    target, staging, previous = _published_paths(tmp_path, source)
    original_mark = engine_module._mark_published

    def interrupted_mark(target_dir: Path) -> None:
        raise OSError("simulated disk failure while finalising manifest")

    monkeypatch.setattr(engine_module, "_mark_published", interrupted_mark)
    with pytest.raises(OSError, match="simulated disk failure"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": ArchiveThenSucceedProvider(b"second payload")},
        )

    assert previous.exists()
    assert json.loads((target / "manifest.json").read_text())["artifact_state"] == "validated"
    assert not staging.exists()

    monkeypatch.setattr(engine_module, "_mark_published", original_mark)
    engine_module._recover_interrupted_publish(target, staging, previous)

    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["artifact_state"] == "published"
    assert manifest["published_at"]
    assert not previous.exists()
    verified = engine_module.verify_manifest_artifacts(
        target, manifest, expected_state="published"
    )
    assert verified == []


# ------------------------------------------------- P1.7 evidence consistency
def _archive_payload(
    root: Path, payload: bytes = b'{"result": {}}\n'
) -> dict:
    asset, _ = archive_provider_payload(
        root,
        provider="paddleocr",
        page_number=1,
        payload=payload,
        suffix=".jsonl",
        asset_type="provider_raw_json",
        api_version="api/v2",
        model="PP-OCRv6",
        task_type="text_ocr",
    )
    assert asset is not None
    return asset


def _index_path(root: Path) -> Path:
    return root / "provider" / "index.json"


def _read_index(root: Path) -> dict:
    return json.loads(_index_path(root).read_text(encoding="utf-8"))


def _write_index(root: Path, data: dict) -> None:
    _index_path(root).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def test_scenario_a_existing_file_without_index_is_reindexed_on_archive(
    tmp_path: Path,
) -> None:
    asset = _archive_payload(tmp_path, b'{"result": {"v": 1}}\n')
    archived_path = tmp_path / asset["path"]
    original_bytes = archived_path.read_bytes()
    original_mtime = archived_path.stat().st_mtime_ns
    _index_path(tmp_path).unlink()
    assert load_provider_index(tmp_path) == []

    reused, warnings = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=original_bytes,
        suffix=".jsonl",
        asset_type="provider_raw_json",
        api_version="api/v2",
        model="PP-OCRv6",
        task_type="text_ocr",
    )

    assert warnings == []
    assert reused is not None
    assert reused["asset_id"] == asset["asset_id"]
    assert archived_path.read_bytes() == original_bytes
    assert archived_path.stat().st_mtime_ns == original_mtime
    index = _read_index(tmp_path)
    assert len(index["entries"]) == 1
    assert index["entries"][0]["asset_id"] == asset["asset_id"]
    assert index["entries"][0]["sha256"] == asset["sha256"]
    assert verify_asset_consistency(tmp_path, [reused]) == []


def test_scenario_b_wrong_index_sha_is_detected_and_repaired(tmp_path: Path) -> None:
    asset = _archive_payload(tmp_path)
    index = _read_index(tmp_path)
    index["entries"][0]["sha256"] = "0" * 64
    _write_index(tmp_path, index)

    problems = verify_asset_consistency(tmp_path, [asset])
    assert any("does not match the file on disk" in problem for problem in problems)
    assert any("sha256 does not match the document asset" in problem for problem in problems)

    repaired, warnings = archive_provider_payload(
        tmp_path,
        provider="paddleocr",
        page_number=1,
        payload=b'{"result": {}}\n',
        suffix=".jsonl",
        asset_type="provider_raw_json",
        api_version="api/v2",
        model="PP-OCRv6",
        task_type="text_ocr",
    )
    assert any("did not match the archived payload" in warning for warning in warnings)
    assert repaired is not None
    assert _read_index(tmp_path)["entries"][0]["sha256"] == asset["sha256"]
    assert verify_asset_consistency(tmp_path, [asset]) == []


def test_scenario_c_corrupt_index_is_recovered_with_a_recorded_event(
    tmp_path: Path,
) -> None:
    asset = _archive_payload(tmp_path)
    _index_path(tmp_path).write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ProviderEvidenceError):
        load_provider_index(tmp_path, strict=True)
    assert load_provider_index(tmp_path, strict=False) == []

    problems = verify_asset_consistency(tmp_path, [asset])

    assert problems == []
    index = _read_index(tmp_path)
    assert index["entries"][0]["asset_id"] == asset["asset_id"]
    recovery = index["recovery"]
    assert recovery["recovered_entries"] == 1
    assert "corrupt" in recovery["reason"]
    assert recovery["source"] == "trusted document assets + verified files on disk"


def test_scenario_c_unrecoverable_corrupt_index_fails_explicitly(
    tmp_path: Path,
) -> None:
    _archive_payload(tmp_path)
    _index_path(tmp_path).write_text("{not valid json", encoding="utf-8")

    problems = verify_asset_consistency(tmp_path, [])

    assert any("provider index is corrupt and could not be recovered" in problem for problem in problems)
    # The corrupt index is not silently replaced with an empty valid index.
    assert _index_path(tmp_path).read_text(encoding="utf-8") == "{not valid json"


def test_corrupt_index_is_never_silently_overwritten_by_archive(tmp_path: Path) -> None:
    _archive_payload(tmp_path)
    _index_path(tmp_path).write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ProviderEvidenceError, match="corrupt"):
        archive_provider_payload(
            tmp_path,
            provider="paddleocr",
            page_number=1,
            payload=b'{"result": {}}\n',
            suffix=".jsonl",
            asset_type="provider_raw_json",
            api_version="api/v2",
            model="PP-OCRv6",
            task_type="text_ocr",
        )


def test_scenario_d_missing_index_and_missing_index_record_fail(tmp_path: Path) -> None:
    asset = _archive_payload(tmp_path)
    _index_path(tmp_path).unlink()

    problems = verify_asset_consistency(tmp_path, [asset])
    assert any("provider index is missing for archived provider payloads" in problem for problem in problems)

    _archive_payload(tmp_path)
    index = _read_index(tmp_path)
    index["entries"] = []
    _write_index(tmp_path, index)

    problems = verify_asset_consistency(tmp_path, [asset])
    assert any("document asset is missing from the provider index" in problem for problem in problems)
    assert any("archived provider file is not registered" in problem for problem in problems)


def test_scenario_e_index_entry_missing_from_document_assets_fails(tmp_path: Path) -> None:
    _archive_payload(tmp_path)

    problems = verify_asset_consistency(tmp_path, [])

    assert any("archived provider payload is missing from the document assets" in problem for problem in problems)


def test_duplicate_index_entries_and_duplicate_asset_ids_are_detected(
    tmp_path: Path,
) -> None:
    asset = _archive_payload(tmp_path)
    index = _read_index(tmp_path)
    index["entries"] = [index["entries"][0], dict(index["entries"][0])]
    _write_index(tmp_path, index)

    problems = verify_asset_consistency(tmp_path, [asset, dict(asset)])

    assert any("duplicate provider index entry" in problem for problem in problems)
    assert any("duplicate asset_id" in problem for problem in problems)


def test_index_and_document_asset_field_mismatches_are_detected(tmp_path: Path) -> None:
    asset = _archive_payload(tmp_path)
    index = _read_index(tmp_path)
    index["entries"][0]["page_number"] = 9
    index["entries"][0]["provider"] = "mineru"
    _write_index(tmp_path, index)

    problems = verify_asset_consistency(tmp_path, [asset])

    assert any("field page_number does not match" in problem for problem in problems)
    assert any("field provider does not match" in problem for problem in problems)

    incomplete = dict(asset)
    incomplete.pop("api_version")
    index = _read_index(tmp_path)
    index["entries"][0]["page_number"] = asset["page_number"]
    index["entries"][0]["provider"] = asset["provider"]
    _write_index(tmp_path, index)

    problems = verify_asset_consistency(tmp_path, [incomplete])
    assert any(
        "document asset is missing field api_version" in problem for problem in problems
    )


def test_asset_and_index_path_escapes_are_detected(tmp_path: Path) -> None:
    root = tmp_path / "doc"
    asset = _archive_payload(root)
    escaped = tmp_path / "escape.jsonl"
    escaped.write_bytes(b"escape")
    bad_asset = dict(asset)
    bad_asset["asset_id"] = "../escape.jsonl"
    bad_asset["path"] = "../escape.jsonl"

    problems = verify_asset_consistency(root, [bad_asset])
    assert any("asset path escapes the document directory" in problem for problem in problems)

    index = _read_index(root)
    index["entries"][0]["path"] = "../escape.jsonl"
    _write_index(root, index)
    problems = verify_asset_consistency(root, [asset])
    assert any("asset path escapes the document directory" in problem for problem in problems)


def test_symlink_escape_is_detected(tmp_path: Path) -> None:
    root = tmp_path / "doc"
    asset = _archive_payload(root)
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(b"payload")
    archived = root / asset["path"]
    archived.unlink()
    archived.symlink_to(outside)

    problems = verify_asset_consistency(root, [asset])

    assert any("symbolic link" in problem for problem in problems)


def test_unregistered_provider_file_on_disk_is_detected(tmp_path: Path) -> None:
    asset = _archive_payload(tmp_path)
    orphan = tmp_path / "provider" / "paddleocr" / "orphan.jsonl"
    orphan.write_bytes(b"orphan")

    problems = verify_asset_consistency(tmp_path, [asset])

    assert any("not registered in the provider index" in problem for problem in problems)


# --------------------------------------------- P1.7 MinerU failure evidence
def _mineru_page(root: Path) -> PageInput:
    document_dir = root / "doc"
    assets_dir = document_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    image = assets_dir / "page-0001.png"
    image.write_bytes(b"rendered page")
    return PageInput(
        page_number=1,
        image_path=image,
        input_sha256=hashlib.sha256(b"rendered page").hexdigest(),
        page_width=180.0,
        page_height=270.0,
        pixel_width=180,
        pixel_height=270,
        source_type="scanned_pdf",
        rotation=0,
        assets_dir=assets_dir,
        document_dir=document_dir,
        render_dpi=72.0,
        source_page_asset_id="assets/page-0001.png",
        ocr_input_asset_id="assets/page-0001.png",
    )


def _mineru_provider(zip_bytes: bytes) -> MinerUProvider:
    provider = MinerUProvider(
        Settings(mineru_api_key="test-secret", min_request_interval_seconds=0)
    )

    def fake_request_json(method: str, url: str, **kwargs):
        if url.endswith("/file-urls/batch"):
            return {
                "code": 0,
                "data": {
                    "batch_id": "batch-1",
                    "file_urls": ["https://upload.example/file"],
                },
            }
        return {
            "code": 0,
            "data": {
                "extract_result": [
                    {
                        "file_name": "page-0001.png",
                        "state": "done",
                        "full_zip_url": "https://results.example/result.zip",
                    }
                ]
            },
        }

    provider._request_json = fake_request_json  # type: ignore[method-assign]
    provider._upload_file = lambda *args, **kwargs: None  # type: ignore[method-assign]
    provider._download_zip = lambda url: zip_bytes  # type: ignore[method-assign]
    return provider


def _zip_members(members: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def _assert_mineru_failure_keeps_raw_evidence(
    page: PageInput, zip_bytes: bytes, expected_code: str | None = None
) -> ProviderError:
    provider = _mineru_provider(zip_bytes)
    with pytest.raises(ProviderError) as excinfo:
        provider.parse_page(page, "document_structure")
    error = excinfo.value
    if expected_code is not None:
        assert error.code == expected_code
    digest = hashlib.sha256(zip_bytes).hexdigest()
    root = page.document_dir
    assert root is not None
    assert error.raw_payload_asset_id == "provider/mineru/page-0001.zip"
    assert error.raw_payload_sha256 == digest
    assert error.raw_payload_bytes == len(zip_bytes)
    assert (root / error.raw_payload_asset_id).read_bytes() == zip_bytes
    index = json.loads((root / "provider" / "index.json").read_text(encoding="utf-8"))
    entries = [entry for entry in index["entries"] if entry["asset_id"] == error.raw_payload_asset_id]
    assert len(entries) == 1
    assert entries[0]["sha256"] == digest
    assert entries[0]["bytes"] == len(zip_bytes)
    assert "test-secret" not in str(error)
    assert "Authorization" not in str(error)
    return error


def test_mineru_invalid_zip_failure_keeps_raw_archive(tmp_path: Path) -> None:
    page = _mineru_page(tmp_path)
    _assert_mineru_failure_keeps_raw_evidence(
        page, b"this is not a zip archive", "invalid_result_archive"
    )


def test_mineru_zip_member_check_failure_keeps_raw_archive(tmp_path: Path) -> None:
    page = _mineru_page(tmp_path)
    zip_bytes = _zip_members({"images/oversized.bin": b"\0" * (2 * 1024 * 1024)})
    _assert_mineru_failure_keeps_raw_evidence(
        page, zip_bytes, "result_archive_ratio_limit"
    )


def test_mineru_image_extraction_failure_keeps_raw_archive(
    tmp_path: Path, monkeypatch
) -> None:
    page = _mineru_page(tmp_path)
    zip_bytes = _zip_members(
        {
            "doc_content_list_v2.json": b'[[]]',
            "images/figure.png": b"image bytes",
        }
    )

    def fail_write(path: Path, payload: bytes) -> None:
        raise OSError("simulated disk full during image extraction")

    monkeypatch.setattr(mineru_module, "atomic_write", fail_write)
    _assert_mineru_failure_keeps_raw_evidence(
        page, zip_bytes, "post_download_processing_failed"
    )


def test_mineru_json_parse_failure_keeps_raw_archive(tmp_path: Path) -> None:
    page = _mineru_page(tmp_path)
    deeply_nested = b"[" * 20000 + b"]" * 20000
    zip_bytes = _zip_members(
        {"doc_content_list_v2.json": deeply_nested},
        compression=zipfile.ZIP_STORED,
    )
    _assert_mineru_failure_keeps_raw_evidence(
        page, zip_bytes, "post_download_processing_failed"
    )


def test_mineru_adapter_member_read_failure_keeps_raw_archive(tmp_path: Path) -> None:
    page = _mineru_page(tmp_path)
    zip_bytes = bytearray(
        _zip_members(
            {"doc_content_list_v2.json": b'[["aaaa"]]'},
            compression=zipfile.ZIP_STORED,
        )
    )
    position = zip_bytes.find(b"aaaa")
    assert position > 0
    zip_bytes[position] = ord("b")
    _assert_mineru_failure_keeps_raw_evidence(
        page, bytes(zip_bytes), "post_download_processing_failed"
    )


def test_mineru_structured_result_conversion_failure_keeps_raw_archive(
    tmp_path: Path, monkeypatch
) -> None:
    page = _mineru_page(tmp_path)
    zip_bytes = _zip_members(
        {
            "doc_content_list_v2.json": json.dumps(
                [[{"type": "paragraph", "content": {"paragraph_content": []}, "bbox": [0, 0, 100, 100]}]]
            ).encode("utf-8")
        }
    )

    def fail_result(*args, **kwargs):
        raise RuntimeError("simulated structured result conversion failure")

    monkeypatch.setattr(mineru_module, "ProviderResult", fail_result)
    _assert_mineru_failure_keeps_raw_evidence(
        page, zip_bytes, "post_download_processing_failed"
    )


def test_archive_error_on_corrupt_index_carries_raw_payload_identity(tmp_path: Path) -> None:
    root = tmp_path / "doc"
    index_path = _index_path(root)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("{not valid json", encoding="utf-8")
    payload = _zip_members({"doc_content_list_v2.json": b"[[]]"})

    with pytest.raises(ProviderEvidenceError, match="corrupt") as excinfo:
        archive_provider_payload(
            root,
            provider="mineru",
            page_number=1,
            payload=payload,
            suffix=".zip",
            asset_type="provider_raw_zip",
            api_version="api/v4",
            model="vlm",
            task_type="document_structure",
        )

    error = excinfo.value
    digest = hashlib.sha256(payload).hexdigest()
    assert error.raw_payload_asset_id == "provider/mineru/page-0001.zip"
    assert error.raw_payload_sha256 == digest
    assert error.raw_payload_bytes == len(payload)
    assert (root / "provider" / "mineru" / "page-0001.zip").read_bytes() == payload
    assert index_path.read_text(encoding="utf-8") == "{not valid json"


def test_mineru_corrupt_index_failure_keeps_raw_zip_identity(tmp_path: Path) -> None:
    page = _mineru_page(tmp_path)
    root = page.document_dir
    assert root is not None
    index_path = _index_path(root)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("{not valid json", encoding="utf-8")
    zip_bytes = _zip_members({"doc_content_list_v2.json": b"[[]]"})
    provider = _mineru_provider(zip_bytes)

    with pytest.raises(ProviderError) as excinfo:
        provider.parse_page(page, "document_structure")

    error = excinfo.value
    digest = hashlib.sha256(zip_bytes).hexdigest()
    assert error.code == "provider_evidence_error"
    assert error.raw_payload_asset_id == "provider/mineru/page-0001.zip"
    assert error.raw_payload_sha256 == digest
    assert error.raw_payload_bytes == len(zip_bytes)
    assert (root / error.raw_payload_asset_id).read_bytes() == zip_bytes
    assert index_path.read_text(encoding="utf-8") == "{not valid json"
    assert "test-secret" not in str(error)
    assert "Authorization" not in str(error)


def test_engine_failed_attempt_keeps_raw_zip_when_provider_index_is_corrupt(
    tmp_path: Path,
) -> None:
    page = _mineru_page(tmp_path)
    root = page.document_dir
    assert root is not None
    index_path = _index_path(root)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("{not valid json", encoding="utf-8")
    zip_bytes = _zip_members({"doc_content_list_v2.json": b"[[]]"})
    provider = _mineru_provider(zip_bytes)
    asset = PageAsset(
        page_number=page.page_number,
        image_path=page.image_path,
        image_sha256=page.input_sha256,
        page_width=page.page_width,
        page_height=page.page_height,
        pixel_width=page.pixel_width,
        pixel_height=page.pixel_height,
        rotation=page.rotation,
        source_type=page.source_type,
        render_dpi=72.0,
        preflight={},
    )
    decision = RouteDecision(
        "mineru_vlm",
        "document_structure",
        "corrupt-index regression",
        ("mineru_vlm",),
        0,
    )
    result = engine_module._process_page(
        asset,
        decision,
        tmp_path / "source.pdf",
        None,
        {"mineru_vlm": provider},
        Settings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out"),
        0,
        page.assets_dir,
        page.source_page_asset_id,
    )

    attempt = result["processing_attempts"][0]
    digest = hashlib.sha256(zip_bytes).hexdigest()
    assert result["status"] == "failed"
    assert attempt["status"] == "failed"
    assert attempt["error_code"] == "provider_evidence_error"
    assert attempt["raw_payload_asset_id"] == "provider/mineru/page-0001.zip"
    assert attempt["raw_payload_sha256"] == digest
    assert attempt["raw_payload_bytes"] == len(zip_bytes)
    assert (root / "provider" / "mineru" / "page-0001.zip").read_bytes() == zip_bytes
    assert index_path.read_text(encoding="utf-8") == "{not valid json"


# ------------------------------------- Round 2 P1-4 provider index recovery
class IndexDamagingProvider(ArchiveThenSucceedProvider):
    """Archives a valid payload and then damages the provider index/evidence."""

    def __init__(self, payload: bytes, *, damage: str):
        super().__init__(payload)
        self.damage = damage

    def parse_page(self, page, task_type):
        result = super().parse_page(page, task_type)
        root = page.document_dir
        assert root is not None
        index_path = root / "provider" / "index.json"
        archived = (
            root / "provider" / self.provider_name / f"page-{page.page_number:04d}.jsonl"
        )
        if self.damage == "corrupt":
            index_path.write_text("{not valid json", encoding="utf-8")
        elif self.damage == "tamper":
            archived.write_bytes(b"tampered provider evidence")
            index_path.write_text("{not valid json", encoding="utf-8")
        elif self.damage == "delete":
            archived.unlink()
            index_path.write_text("{not valid json", encoding="utf-8")
        else:  # pragma: no cover - guard against typos in tests
            raise AssertionError(f"unknown damage mode: {self.damage}")
        return result


def test_provider_index_recovery_scenario_a_normal_run(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    payload = b'{"result": {"kept": true}}\n'
    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(payload)},
    )

    target, staging, previous = _published_paths(tmp_path, source)
    assert not staging.exists()
    assert not previous.exists()
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["artifact_state"] == "published"

    raw_assets = [
        asset for asset in document["assets"] if asset["type"] == "provider_raw_json"
    ]
    assert len(raw_assets) == 1
    raw_path = target / raw_assets[0]["path"]
    assert raw_path.read_bytes() == payload
    digest = hashlib.sha256(payload).hexdigest()
    assert raw_assets[0]["sha256"] == digest
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == digest
    index = json.loads((target / "provider" / "index.json").read_text(encoding="utf-8"))
    assert "recovery" not in index
    assert len(index["entries"]) == 1
    assert index["entries"][0]["asset_id"] == raw_assets[0]["asset_id"]
    assert index["entries"][0]["sha256"] == digest
    assert verify_asset_consistency(target, document["assets"]) == []


def test_provider_index_recovery_scenario_b_corrupt_index_is_recovered(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    payload = b'{"result": {"recoverable": true}}\n'
    digest = hashlib.sha256(payload).hexdigest()
    provider = IndexDamagingProvider(payload, damage="corrupt")

    strict_values: list[bool] = []
    original_load = evidence_module.load_provider_index

    def spy_load(document_dir=None, *, strict=True):
        strict_values.append(strict)
        return original_load(document_dir, strict=strict)

    monkeypatch.setattr(evidence_module, "load_provider_index", spy_load)

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": provider},
    )

    # The run never falls back to load_provider_index(strict=False).
    assert False not in strict_values
    target, staging, previous = _published_paths(tmp_path, source)
    assert not staging.exists()
    assert not previous.exists()
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["artifact_state"] == "published"

    raw_path = target / "provider" / "paddleocr" / "page-0001.jsonl"
    assert raw_path.read_bytes() == payload
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == digest
    raw_assets = [
        asset for asset in document["assets"] if asset["type"] == "provider_raw_json"
    ]
    assert len(raw_assets) == 1
    assert raw_assets[0]["sha256"] == digest

    index = json.loads((target / "provider" / "index.json").read_text(encoding="utf-8"))
    assert index["entries"][0]["asset_id"] == "provider/paddleocr/page-0001.jsonl"
    assert index["entries"][0]["sha256"] == digest
    recovery = index["recovery"]
    assert recovery["recovered_entries"] == 1
    assert "corrupt" in recovery["reason"]
    assert recovery["source"] == "trusted document assets + verified files on disk"
    assert verify_asset_consistency(target, document["assets"]) == []


def test_provider_index_recovery_scenario_c_tampered_file_is_rejected(
    tmp_path: Path,
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    payload = b'{"result": {"original": true}}\n'
    provider = IndexDamagingProvider(payload, damage="tamper")

    with pytest.raises(ProviderEvidenceError) as excinfo:
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider},
        )

    message = str(excinfo.value)
    assert "could not be recovered" in message
    assert "sha256 does not match" in message
    target, staging, previous = _published_paths(tmp_path, source)
    assert not target.exists()
    assert not previous.exists()
    assert not list((tmp_path / "out").rglob("document.json"))
    assert not list((tmp_path / "out").rglob("manifest.json"))
    assert not (staging / "checkpoint.document.json").exists()
    # The corrupt index stays corrupt: it is not overwritten with a misleading index.
    index_path = staging / "provider" / "index.json"
    assert index_path.read_text(encoding="utf-8") == "{not valid json"
    tampered = staging / "provider" / "paddleocr" / "page-0001.jsonl"
    assert tampered.read_bytes() == b"tampered provider evidence"


def test_provider_index_recovery_scenario_d_missing_file_is_rejected(
    tmp_path: Path,
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    payload = b'{"result": {"original": true}}\n'
    provider = IndexDamagingProvider(payload, damage="delete")

    with pytest.raises(ProviderEvidenceError) as excinfo:
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider},
        )

    message = str(excinfo.value)
    assert "could not be recovered" in message
    assert "trusted provider file is missing" in message
    target, staging, _ = _published_paths(tmp_path, source)
    assert not target.exists()
    assert not list((tmp_path / "out").rglob("document.json"))
    assert not (staging / "checkpoint.document.json").exists()
    index_path = staging / "provider" / "index.json"
    assert index_path.read_text(encoding="utf-8") == "{not valid json"
    assert not (staging / "provider" / "paddleocr" / "page-0001.jsonl").exists()


def test_provider_index_recovery_scenario_e_failure_preserves_published_artifact(
    tmp_path: Path,
) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    first_payload = b'{"result": {"first": true}}\n'
    run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"paddle_text_ocr": ArchiveThenSucceedProvider(first_payload)},
    )
    target, staging, previous = _published_paths(tmp_path, source)
    old_document = (target / "document.json").read_bytes()
    old_manifest = (target / "manifest.json").read_bytes()
    old_raw = (target / "provider" / "paddleocr" / "page-0001.jsonl").read_bytes()

    provider = IndexDamagingProvider(b'{"result": {"second": true}}\n', damage="tamper")
    with pytest.raises(ProviderEvidenceError, match="could not be recovered"):
        run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider},
        )

    # The previously published formal artifact is untouched.
    assert (target / "document.json").read_bytes() == old_document
    assert (target / "manifest.json").read_bytes() == old_manifest
    assert json.loads(old_manifest)["artifact_state"] == "published"
    assert (target / "provider" / "paddleocr" / "page-0001.jsonl").read_bytes() == old_raw
    assert not previous.exists()
    # The failed staging run is not promoted and has no candidate artifacts.
    assert not (staging / "document.json").exists()
    assert not (staging / "manifest.json").exists()
    assert not (staging / "checkpoint.document.json").exists()
    assert list((tmp_path / "out").rglob("document.json")) == [target / "document.json"]
