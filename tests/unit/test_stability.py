from __future__ import annotations

import hashlib
import stat
import threading
import time
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.providers.base import ProviderError, ProviderResult
from pdf_recognition_engine.rate_limit import RequestGate
from pdf_recognition_engine.utils import atomic_write


def make_scan_pdf(path: Path) -> None:
    import io

    from PIL import Image

    image_buffer = io.BytesIO()
    Image.new("RGB", (420, 600), "white").save(image_buffer, format="PNG")
    document = fitz.open()
    page = document.new_page(width=420, height=600)
    page.insert_image(page.rect, stream=image_buffer.getvalue())
    document.save(path)
    document.close()


class CountingPaddle:
    provider_name = "paddleocr"

    def __init__(self, retry_first: bool = False):
        self.calls = 0
        self.retry_first = retry_first

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        self.calls += 1
        if self.retry_first and self.calls == 1:
            raise ProviderError("paddleocr", "http_503", "temporary failure", retryable=True)
        return ProviderResult(
            provider="paddleocr",
            model_sku="configured-model",
            api_version="api/v2",
            blocks=[
                {
                    "block_id": f"p{page.page_number}_test",
                    "type": "paragraph",
                    "text": "recognized text",
                    "bbox": [5, 5, 150, 30],
                    "reading_order": 1,
                    "provider": "paddleocr",
                    "warnings": [],
                }
            ],
        )


def test_request_gate_limits_parallel_calls() -> None:
    gate = RequestGate(minimum_interval_seconds=0, max_concurrent=1)
    active = 0
    maximum_active = 0
    state_lock = threading.Lock()

    def request() -> None:
        nonlocal active, maximum_active
        with gate.request():
            with state_lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.01)
            with state_lock:
                active -= 1

    threads = [threading.Thread(target=request) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert maximum_active == 1


def test_retry_then_success_is_recorded_as_two_attempts(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    provider = CountingPaddle(retry_first=True)
    config = Settings(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        max_provider_retries=2,
        retry_backoff_seconds=0.001,
        min_request_interval_seconds=0,
    )

    document = run_document(
        source,
        tmp_path / "out",
        settings=config,
        providers={"paddle_text_ocr": provider},
    )

    assert provider.calls == 2
    assert document["pages"][0]["status"] == "completed"
    assert [item["status"] for item in document["pages"][0]["processing_attempts"]] == [
        "failed",
        "success",
    ]


def test_resume_cache_is_invalidated_when_model_changes(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    output_dir = tmp_path / "out"
    provider = CountingPaddle()
    first = Settings(
        cache_dir=tmp_path / "cache",
        output_dir=output_dir,
        paddle_text_model="model-v1",
        min_request_interval_seconds=0,
    )

    run_document(source, output_dir, settings=first, providers={"paddle_text_ocr": provider})
    run_document(source, output_dir, settings=first, providers={"paddle_text_ocr": provider}, resume=True)
    assert provider.calls == 1

    changed = Settings(
        cache_dir=tmp_path / "cache",
        output_dir=output_dir,
        paddle_text_model="model-v2",
        min_request_interval_seconds=0,
    )
    run_document(source, output_dir, settings=changed, providers={"paddle_text_ocr": provider}, resume=True)
    assert provider.calls == 2


def test_settings_repr_and_manifest_never_include_provider_keys(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    secret = "private-test-token-value"
    config = Settings(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        paddle_access_token=secret,
        min_request_interval_seconds=0,
    )
    assert secret not in repr(config)

    run_document(source, tmp_path / "out", settings=config, providers={})
    document_id = hashlib.sha256(source.read_bytes()).hexdigest()[:20]
    manifest = (tmp_path / "out" / f"doc_{document_id}" / "manifest.json").read_text()
    assert secret not in manifest


def test_atomic_outputs_use_private_file_permissions(tmp_path: Path) -> None:
    output = tmp_path / "private" / "document.json"
    atomic_write(output, b"{}")
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
