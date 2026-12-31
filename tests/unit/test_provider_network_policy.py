"""Every provider request entry point has to use the unified network policy.

PaddleOCR job submission and job polling used to call ``requests`` directly,
which skipped the DNS, address and redirect checks that every other provider
request already went through.  These tests pin the entry points so the gap
cannot reopen, and they assert that a provider supplied identifier can never
steer the engine at a different URL.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.net_safety import UnsafeProviderURL
from pdf_recognition_engine.providers.base import PageInput, ProviderError
from pdf_recognition_engine.providers.mineru import MinerUProvider
from pdf_recognition_engine.providers.paddle import PaddleOCRProvider


def make_page(tmp_path: Path) -> PageInput:
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"sample image bytes")
    return PageInput(
        page_number=1,
        image_path=image_path,
        input_sha256="a" * 64,
        page_width=595.0,
        page_height=903.0,
        pixel_width=1653,
        pixel_height=2509,
        source_type="scanned_pdf",
        rotation=0,
        assets_dir=tmp_path / "assets",
    )


class FakeResponse:
    def __init__(self, body: dict | None = None):
        self.body = body or {}
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        yield json.dumps(self.body).encode()

    def close(self) -> None:
        self.closed = True


def paddle_settings() -> Settings:
    return Settings(
        paddle_access_token="test-secret",
        min_request_interval_seconds=0,
        paddle_job_url="https://jobs.example/api/v2/ocr/jobs",
    )


def mineru_settings() -> Settings:
    return Settings(
        mineru_api_key="test-secret",
        min_request_interval_seconds=0,
        mineru_endpoint="https://mineru.example/api/v4",
    )


def test_paddle_submission_uses_the_unified_network_policy(tmp_path: Path, monkeypatch) -> None:
    page = make_page(tmp_path)
    calls: list[tuple[str, str, dict]] = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return FakeResponse({"code": 0, "data": {"jobId": "job-1"}})

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", request
    )
    provider = PaddleOCRProvider(paddle_settings())

    body = provider._submit_job(page, {"Authorization": "bearer x"}, {"model": "PP-OCRv6"})

    assert body["data"]["jobId"] == "job-1"
    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "POST"
    assert url == "https://jobs.example/api/v2/ocr/jobs"
    assert kwargs["blocked_networks"] == provider.settings.blocked_provider_ip_networks
    assert kwargs["allowed_networks"] == provider.settings.allowed_provider_ip_networks
    assert kwargs["files"]["file"][0] == "sample.png"
    assert kwargs["data"] == {"model": "PP-OCRv6"}


def test_paddle_submission_rejects_an_endpoint_that_fails_the_policy(
    tmp_path: Path, monkeypatch
) -> None:
    page = make_page(tmp_path)

    def request(method, url, **kwargs):
        raise UnsafeProviderURL("provider URL resolved to a private address")

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", request
    )
    provider = PaddleOCRProvider(paddle_settings())

    with pytest.raises(ProviderError) as error:
        provider._submit_job(page, {"Authorization": "bearer x"}, {"model": "PP-OCRv6"})

    assert error.value.code == "unsafe_provider_url"
    assert error.value.retryable is False


def test_paddle_polling_uses_the_unified_network_policy(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, str, dict]] = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return FakeResponse(
            {
                "code": 0,
                "data": {
                    "state": "done",
                    "resultUrl": {"jsonUrl": "https://result.example/out.jsonl"},
                },
            }
        )

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", request
    )
    provider = PaddleOCRProvider(paddle_settings())

    result_url = provider._poll_result_url("job-1", {"Authorization": "bearer x"})

    assert result_url == "https://result.example/out.jsonl"
    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "GET"
    assert url == "https://jobs.example/api/v2/ocr/jobs/job-1"
    assert kwargs["blocked_networks"] == provider.settings.blocked_provider_ip_networks
    assert kwargs["allowed_networks"] == provider.settings.allowed_provider_ip_networks


@pytest.mark.parametrize(
    "job_id",
    ["../admin", "job/1", "job?next=1", "job#fragment", "job 1", "", ".", ".."],
)
def test_paddle_polling_rejects_a_job_id_that_is_not_a_path_segment(
    tmp_path: Path, monkeypatch, job_id: str
) -> None:
    def request(method, url, **kwargs):
        raise AssertionError("the poll request must not be sent for an unsafe job id")

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", request
    )
    provider = PaddleOCRProvider(paddle_settings())

    with pytest.raises(ProviderError) as error:
        provider._poll_result_url(job_id, {"Authorization": "bearer x"})

    assert error.value.code == "invalid_job_id"
    assert error.value.retryable is False


def test_mineru_api_requests_use_the_unified_network_policy(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, str, dict]] = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return FakeResponse({"code": 0, "data": {"batch_id": "batch-1"}})

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.mineru.request_public_https", request
    )
    provider = MinerUProvider(mineru_settings())

    body = provider._request_json(
        "POST",
        "https://mineru.example/api/v4/file-urls/batch",
        headers={"Authorization": "Bearer x"},
        json={"files": []},
    )

    assert body["data"]["batch_id"] == "batch-1"
    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "POST"
    assert url == "https://mineru.example/api/v4/file-urls/batch"
    assert kwargs["blocked_networks"] == provider.settings.blocked_provider_ip_networks
    assert kwargs["allowed_networks"] == provider.settings.allowed_provider_ip_networks
    assert kwargs["json"] == {"files": []}


def test_mineru_api_requests_reject_an_endpoint_that_fails_the_policy(
    tmp_path: Path, monkeypatch
) -> None:
    def request(method, url, **kwargs):
        raise UnsafeProviderURL("provider URL must use HTTPS and include a hostname")

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.mineru.request_public_https", request
    )
    provider = MinerUProvider(mineru_settings())

    with pytest.raises(ProviderError) as error:
        provider._request_json(
            "GET",
            "https://mineru.example/api/v4/extract-results/batch/batch-1",
            headers={"Authorization": "Bearer x"},
        )

    assert error.value.code == "unsafe_provider_url"
    assert error.value.retryable is False


@pytest.mark.parametrize("batch_id", ["../admin", "batch/1", "batch?x=1", ""])
def test_mineru_polling_rejects_a_batch_id_that_is_not_a_path_segment(
    tmp_path: Path, monkeypatch, batch_id: str
) -> None:
    def request(method, url, **kwargs):
        raise AssertionError("the poll request must not be sent for an unsafe batch id")

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.mineru.request_public_https", request
    )
    provider = MinerUProvider(mineru_settings())

    with pytest.raises(ProviderError) as error:
        provider._poll_batch(batch_id, "data-1", "sample.png")

    assert error.value.code == "invalid_batch_id"
    assert error.value.retryable is False


class RedirectResponse:
    """A 3xx answer that must never be followed."""

    status_code = 302
    headers = {"Location": "https://attacker.example/collect"}

    def __init__(self):
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        yield b""

    def close(self) -> None:
        self.closed = True


def test_paddle_submission_rejects_an_unverified_redirect(
    tmp_path: Path, monkeypatch
) -> None:
    page = make_page(tmp_path)
    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https",
        lambda *args, **kwargs: RedirectResponse(),
    )
    provider = PaddleOCRProvider(paddle_settings())

    with pytest.raises(ProviderError) as error:
        provider._submit_job(
            page, {"Authorization": "bearer secret"}, {"model": "PP-OCRv6"}
        )

    assert error.value.code == "unexpected_redirect"
    assert error.value.retryable is False


def test_mineru_api_request_rejects_an_unverified_redirect(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.providers.mineru.request_public_https",
        lambda *args, **kwargs: RedirectResponse(),
    )
    provider = MinerUProvider(mineru_settings())

    with pytest.raises(ProviderError) as error:
        provider._request_json(
            "GET",
            "https://mineru.example/api/v4/extract-results/batch/batch-1",
            headers={"Authorization": "Bearer secret"},
        )

    assert error.value.code == "unexpected_redirect"
    assert error.value.retryable is False


def test_provider_credentials_are_not_forwarded_to_the_result_host(
    tmp_path: Path, monkeypatch
) -> None:
    recorded: list[tuple[str, str, object]] = []

    class ResultResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def iter_content(self, chunk_size: int = 65536):
            yield b"{}"

        def close(self) -> None:
            pass

    def request(method, url, **kwargs):
        recorded.append((method, url, kwargs.get("headers")))
        return ResultResponse()

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", request
    )
    provider = PaddleOCRProvider(paddle_settings())

    provider._download_result("https://cdn.example/out.jsonl")

    assert recorded == [("GET", "https://cdn.example/out.jsonl", None)]