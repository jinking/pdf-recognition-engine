"""PaddleOCR AI Studio hosted jobs API adapter (requests based)."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import requests

from ..adapters.base import page_context_from_input
from ..adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from ..config import ConfigurationError, Settings
from ..evidence import archive_provider_payload
from ..net_safety import (
    UnsafeProviderURL,
    read_limited_response,
    request_public_https,
    safe_url_path_segment,
)
from ..rate_limit import request_gate
from ..utils import atomic_write, sha256_bytes
from .base import PageInput, ProviderCapabilities, ProviderError, ProviderResult

logger = logging.getLogger("pdf_recognition_engine.providers.paddle")
_MAX_PADDLE_ASSET_LINKS = 256


class PaddleOCRProvider:
    provider_name = "paddleocr"
    api_version = "api/v2"

    def __init__(self, settings: Settings):
        if not settings.paddle_access_token:
            raise ConfigurationError("PaddleOCR", ("PADDLEOCR_ACCESS_TOKEN",))
        if not settings.paddle_job_url.startswith("https://"):
            raise ConfigurationError("PaddleOCR", ("PADDLEOCR_JOB_URL must use HTTPS",))
        self.settings = settings

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_name=self.provider_name,
            input_formats=("png", "jpeg", "tiff", "webp"),
            task_types=("text_ocr", "document_structure", "document_structure_vl"),
            supports_tables=True,
            supports_formulas=True,
            returns_coordinates=True,
            returns_confidence=True,
            supports_reading_order=True,
            returns_regions=True,
            model_version=None,
            api_version=self.api_version,
        )

    def parse_page(self, page: PageInput, task_type: str) -> ProviderResult:
        model, optional_payload = self._task_settings(task_type)
        headers = {"Authorization": f"{self.settings.paddle_auth_scheme} {self.settings.paddle_access_token}"}
        payload = {"model": model, "optionalPayload": json.dumps(optional_payload, separators=(",", ":"))}
        body = self._submit_job(page, headers, payload)
        data = body.get("data") or {}
        job_id = data.get("jobId") or data.get("job_id")
        if not job_id:
            raise ProviderError(self.provider_name, "invalid_submit_response", "PaddleOCR response did not contain a job id")

        result_url = self._poll_result_url(str(job_id), headers)
        jsonl_bytes = self._download_result(result_url)
        raw_hash = hashlib.sha256(jsonl_bytes).hexdigest()
        raw_asset, raw_warnings = archive_provider_payload(
            page.document_dir,
            provider=self.provider_name,
            page_number=page.page_number,
            payload=jsonl_bytes,
            suffix=".jsonl",
            asset_type="provider_raw_json",
            api_version=self.api_version,
            model=model,
            task_type=task_type,
        )
        links = _paddle_image_links(jsonl_bytes, self.provider_name)
        too_many_asset_links = len(links) > _MAX_PADDLE_ASSET_LINKS
        if too_many_asset_links:
            links = links[:_MAX_PADDLE_ASSET_LINKS]
        assets, asset_path_map, asset_warnings = self._download_images(links, page)
        if raw_asset is not None:
            assets.append(raw_asset)
        if too_many_asset_links:
            asset_warnings.insert(0, "PaddleOCR image asset count exceeded the configured local limit")
        context = page_context_from_input(
            page,
            payload_asset_id=raw_asset["asset_id"] if raw_asset is not None else None,
            asset_path_map=asset_path_map,
        )
        try:
            adapter_result = PaddleAIStudioJobsV2Adapter(provider_name=self.provider_name).parse(
                jsonl_bytes, context
            )
        except ProviderError as exc:
            if raw_asset is not None:
                exc.attach_raw_payload(
                    raw_asset.get("asset_id"), raw_asset.get("sha256"), raw_asset.get("bytes")
                )
            raise
        adapter_result.raw_payload_sha256 = raw_hash
        adapter_result.raw_payload_bytes = len(jsonl_bytes)
        result_blocks = adapter_result.blocks
        warnings = list(adapter_result.warnings)
        warnings.extend(raw_warnings)
        warnings.extend(asset_warnings)
        return ProviderResult(
            provider=self.provider_name,
            model_sku=model,
            api_version=self.api_version,
            blocks=result_blocks,
            raw_response_sha256=raw_hash,
            warnings=warnings,
            status="success" if result_blocks else "partial",
            assets=assets,
            regions=[region.to_dict() for region in adapter_result.regions],
            adapter_metadata=adapter_result.to_metadata(),
            provider_internal_scores=adapter_result.provider_internal_scores,
            adapter_extra=dict(adapter_result.extra),
        )

    def _submit_job(
        self, page: PageInput, headers: dict[str, str], payload: dict[str, str]
    ) -> dict[str, Any]:
        """Submit the page image through the unified network safety policy.

        Every outbound provider request has to pass the same DNS, address and
        redirect checks.  Submitting a job used to bypass them, which left the
        job endpoint free to be redirected at an internal address.
        """

        try:
            with page.image_path.open("rb") as file_handle:
                with request_gate(
                    self.provider_name,
                    self.settings.min_request_interval_seconds,
                    self.settings.max_provider_concurrency,
                ).request():
                    response = request_public_https(
                        "POST",
                        self.settings.paddle_job_url,
                        headers=headers,
                        data=payload,
                        files={"file": (page.image_path.name, file_handle, "image/png")},
                        timeout=self.settings.request_timeout,
                        blocked_networks=self.settings.blocked_provider_ip_networks,
                        allowed_networks=self.settings.allowed_provider_ip_networks,
                    )
        except UnsafeProviderURL as exc:
            raise ProviderError(
                self.provider_name,
                "unsafe_provider_url",
                "PaddleOCR job endpoint failed the network safety policy",
            ) from exc
        except requests.Timeout as exc:
            raise ProviderError(self.provider_name, "submission_ambiguous", "PaddleOCR submission outcome is unknown; automatic resubmission was stopped") from exc
        except requests.RequestException as exc:
            raise ProviderError(self.provider_name, "submission_ambiguous", "PaddleOCR submission outcome is unknown; automatic resubmission was stopped") from exc
        return _decode_response(response, self.provider_name, retryable=False)

    def _download_images(
        self, links: list[tuple[str, str]], page: PageInput
    ) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
        if not links:
            return [], {}, []
        if page.assets_dir is None:
            return [], {}, ["PaddleOCR returned image links but no asset directory was configured"]

        assets: list[dict[str, Any]] = []
        path_map: dict[str, str] = {}
        by_url: dict[str, str] = {}
        warnings: list[str] = []
        downloaded_bytes = 0
        attempted_urls: set[str] = set()
        for source_name, url in links:
            if downloaded_bytes >= self.settings.max_result_bytes:
                warnings.append("PaddleOCR image assets reached the configured aggregate byte limit")
                break
            if not isinstance(url, str) or not url:
                continue
            if url in by_url:
                path_map[source_name] = by_url[url]
                path_map[PurePosixPath(source_name).name] = by_url[url]
                continue
            if url in attempted_urls:
                continue
            attempted_urls.add(url)
            try:
                with request_gate(
                    self.provider_name,
                    self.settings.min_request_interval_seconds,
                    self.settings.max_provider_concurrency,
                ).request():
                    response = request_public_https(
                        "GET",
                        url,
                        timeout=self.settings.request_timeout,
                        blocked_networks=self.settings.blocked_provider_ip_networks,
                        allowed_networks=self.settings.allowed_provider_ip_networks,
                    )
            except UnsafeProviderURL:
                warnings.append("PaddleOCR returned an unsafe image asset host")
                continue
            except requests.Timeout:
                warnings.append("PaddleOCR image asset download timed out")
                continue
            except requests.RequestException:
                warnings.append("PaddleOCR image asset download failed at the network layer")
                continue
            try:
                if response.status_code == 429 or response.status_code >= 500:
                    warnings.append("PaddleOCR image asset service was throttled or unavailable")
                    continue
                if 300 <= response.status_code < 400:
                    warnings.append("PaddleOCR image asset URL redirected unexpectedly")
                    continue
                if response.status_code >= 400:
                    warnings.append("PaddleOCR image asset download was rejected")
                    continue
                try:
                    image_bytes = read_limited_response(
                        response,
                        self.settings.max_result_bytes - downloaded_bytes,
                        self.provider_name,
                    )
                except ProviderError as exc:
                    warnings.append(f"PaddleOCR image asset skipped: {exc.code}")
                    break
                downloaded_bytes += len(image_bytes)
                suffix = _image_suffix(url, response.headers.get("Content-Type", ""))
                if not suffix:
                    warnings.append("PaddleOCR image asset had an unsupported format")
                    continue
                digest = sha256_bytes(image_bytes)
                filename = f"p{page.page_number:04d}_{digest[:16]}{suffix}"
                relative_path = f"assets/{filename}"
                atomic_write(page.assets_dir / filename, image_bytes)
                asset = {
                    "asset_id": relative_path,
                    "type": "figure",
                    "kind": "figure",
                    "path": relative_path,
                    "sha256": digest,
                }
                assets.append(asset)
                by_url[url] = relative_path
                path_map[source_name] = relative_path
                path_map[PurePosixPath(source_name).name] = relative_path
                path_map[url] = relative_path
            finally:
                response.close()
        return assets, path_map, warnings

    def _task_settings(self, task_type: str) -> tuple[str, dict[str, Any]]:
        if task_type == "text_ocr":
            return self.settings.paddle_text_model, {
                "useDocOrientationClassify": False,
                "useDocUnwarping": False,
                "useTextlineOrientation": False,
            }
        if task_type == "document_structure":
            return self.settings.paddle_structure_model, {
                "useDocOrientationClassify": False,
                "useDocUnwarping": False,
                "useChartRecognition": False,
            }
        if task_type == "document_structure_vl":
            return self.settings.paddle_vl_model, {
                "useDocOrientationClassify": False,
                "useDocUnwarping": False,
                "useChartRecognition": False,
            }
        raise ProviderError(self.provider_name, "unsupported_task_type", "Unsupported PaddleOCR task type")

    def _poll_result_url(self, job_id: str, headers: dict[str, str]) -> str:
        try:
            job_segment = safe_url_path_segment(job_id, name="job id")
        except UnsafeProviderURL as exc:
            raise ProviderError(
                self.provider_name,
                "invalid_job_id",
                "PaddleOCR returned a job id that cannot be used as a URL path segment",
            ) from exc
        poll_url = f"{self.settings.paddle_job_url.rstrip('/')}/{job_segment}"
        deadline = time.monotonic() + self.settings.poll_timeout
        while time.monotonic() < deadline:
            try:
                with request_gate(
                    self.provider_name,
                    self.settings.min_request_interval_seconds,
                    self.settings.max_provider_concurrency,
                ).request():
                    response = request_public_https(
                        "GET",
                        poll_url,
                        headers=headers,
                        timeout=self.settings.request_timeout,
                        blocked_networks=self.settings.blocked_provider_ip_networks,
                        allowed_networks=self.settings.allowed_provider_ip_networks,
                    )
            except UnsafeProviderURL as exc:
                raise ProviderError(
                    self.provider_name,
                    "unsafe_provider_url",
                    "PaddleOCR job endpoint failed the network safety policy",
                ) from exc
            except requests.Timeout:
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                continue
            except requests.RequestException:
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                continue
            try:
                body = _decode_response(response, self.provider_name, retryable=True)
            except ProviderError as exc:
                if exc.retryable:
                    time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                    continue
                raise
            data = body.get("data") or {}
            state = str(data.get("state", "")).lower()
            if state in {"done", "completed", "success"}:
                result_url = data.get("resultUrl", {}).get("jsonUrl") or data.get("result_url", {}).get("json_url")
                if not result_url:
                    raise ProviderError(self.provider_name, "missing_result_url", "Completed PaddleOCR job has no JSONL result URL")
                return str(result_url)
            if state == "failed":
                raise ProviderError(self.provider_name, "job_failed", "PaddleOCR job failed")
            if state not in {"pending", "running", "queued", ""}:
                raise ProviderError(self.provider_name, "unknown_job_state", "PaddleOCR returned an unknown job state")
            time.sleep(min(5.0, max(0.0, deadline - time.monotonic())))
        raise ProviderError(self.provider_name, "poll_timeout", "PaddleOCR job exceeded the configured polling timeout")

    def _download_result(self, result_url: str) -> bytes:
        try:
            with request_gate(
                self.provider_name,
                self.settings.min_request_interval_seconds,
                self.settings.max_provider_concurrency,
            ).request():
                response = request_public_https(
                    "GET",
                    result_url,
                    timeout=self.settings.request_timeout,
                    blocked_networks=self.settings.blocked_provider_ip_networks,
                    allowed_networks=self.settings.allowed_provider_ip_networks,
                )
        except UnsafeProviderURL as exc:
            raise ProviderError(self.provider_name, "unsafe_result_url", "PaddleOCR returned an unsafe result host") from exc
        except requests.Timeout as exc:
            raise ProviderError(self.provider_name, "result_timeout", "PaddleOCR result download timed out") from exc
        except requests.RequestException as exc:
            raise ProviderError(self.provider_name, "network_error", "PaddleOCR result download failed") from exc
        try:
            if response.status_code == 429 or response.status_code >= 500:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "PaddleOCR result download was throttled or unavailable")
            if 300 <= response.status_code < 400:
                raise ProviderError(self.provider_name, "unexpected_redirect", "PaddleOCR result URL redirected unexpectedly")
            if response.status_code >= 400:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "PaddleOCR result download was rejected")
            return read_limited_response(
                response, self.settings.max_result_bytes, self.provider_name, retryable=False
            )
        finally:
            response.close()


def normalize_paddle_jsonl(
    raw: bytes,
    page: PageInput,
    provider_name: str = "paddleocr",
    *,
    asset_path_map: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """V1.0-compatible wrapper over PaddleAIStudioJobsV2Adapter."""

    from dataclasses import replace

    from ..adapters.base import page_context_from_input
    from ..adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter

    context = replace(
        page_context_from_input(page),
        asset_path_map=dict(asset_path_map or {}),
    )
    result = PaddleAIStudioJobsV2Adapter(provider_name=provider_name).parse(raw, context)
    return result.blocks, result.warnings


def _paddle_image_links(raw: bytes, provider_name: str) -> list[tuple[str, str]]:
    try:
        records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderError(provider_name, "invalid_result_jsonl", "PaddleOCR result was not valid JSONL") from exc
    links: list[tuple[str, str]] = []
    for record in records:
        result = record.get("result", record) if isinstance(record, dict) else {}
        if not isinstance(result, dict):
            continue
        layouts = result.get("layoutParsingResults", result.get("layout_parsing_results", [])) or []
        for page_result in layouts:
            if not isinstance(page_result, dict):
                continue
            markdown = page_result.get("markdown") or {}
            image_map = markdown.get("images", {}) if isinstance(markdown, dict) else {}
            if isinstance(image_map, dict):
                links.extend((str(name), str(url)) for name, url in image_map.items() if isinstance(url, str))
            output_images = page_result.get("outputImages") or page_result.get("output_images") or {}
            if isinstance(output_images, dict):
                links.extend((str(name), str(url)) for name, url in output_images.items() if isinstance(url, str))
    return links


def _image_suffix(url: str, content_type: str) -> str | None:
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    allowed = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
    if suffix in allowed:
        return suffix
    content_suffixes = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
    }
    return content_suffixes.get(content_type.split(";", 1)[0].strip().lower())


# PaddleOCR AI Studio returns HTTP 400 with this business code when the shared
# job submission queue is full (observed in real benchmark runs: HTTP 400,
# {"code": 10010, "msg": "任务提交队列已满，请稍后重试"}).  It is a transient
# capacity signal, not a malformed request, so it must stay retryable.
_PADDLE_RETRYABLE_BUSINESS_CODES = {10010}


def _business_error_code(response: requests.Response) -> Any:
    try:
        payload = response.json()
    except ValueError:
        return None
    if isinstance(payload, dict):
        return payload.get("code")
    return None


def _decode_response(response: requests.Response, provider: str, retryable: bool = False) -> dict[str, Any]:
    try:
        if response.status_code == 429:
            raise ProviderError(provider, f"http_{response.status_code}", "Provider request was throttled or unavailable", True)
        if response.status_code >= 500:
            raise ProviderError(provider, f"http_{response.status_code}", "Provider request was throttled or unavailable", retryable)
        if response.status_code in {401, 403}:
            raise ProviderError(provider, f"http_{response.status_code}", "Provider authentication was rejected")
        if 300 <= response.status_code < 400:
            raise ProviderError(provider, "unexpected_redirect", "Provider API redirected unexpectedly")
        if response.status_code >= 400:
            if _business_error_code(response) in _PADDLE_RETRYABLE_BUSINESS_CODES:
                raise ProviderError(
                    provider,
                    "provider_queue_full",
                    "Provider rejected the request because its job queue is full; retry later",
                    True,
                )
            raise ProviderError(provider, f"http_{response.status_code}", "Provider rejected the request")
        try:
            body = json.loads(
                read_limited_response(
                    response, 8 * 1024 * 1024, provider, retryable=retryable
                ).decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError(provider, "invalid_json_response", "Provider returned invalid JSON") from exc
        if not isinstance(body, dict):
            raise ProviderError(provider, "invalid_response_shape", "Provider returned an unexpected response shape")
        return body
    finally:
        response.close()
