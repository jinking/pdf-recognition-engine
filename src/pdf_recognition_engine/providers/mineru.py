"""MinerU precise document parsing API v4 adapter."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import requests

from ..adapters.base import page_context_from_input
from ..adapters.mineru_v4 import MinerUCloudV4Adapter
from ..config import ConfigurationError, Settings
from ..evidence import ProviderEvidenceError, archive_provider_payload
from ..net_safety import (
    UnsafeProviderURL,
    read_limited_response,
    request_public_https,
    safe_url_path_segment,
)
from ..rate_limit import request_gate
from ..utils import atomic_write
from .base import PageInput, ProviderCapabilities, ProviderError, ProviderResult

logger = logging.getLogger("pdf_recognition_engine.providers.mineru")
_SUPPORTED_ASSET_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".jp2"}


class MinerUProvider:
    provider_name = "mineru"
    api_version = "api/v4"

    def __init__(self, settings: Settings):
        if not settings.mineru_api_key:
            raise ConfigurationError("MinerU", ("MINERU_API_KEY",))
        if not settings.mineru_endpoint or not settings.mineru_endpoint.startswith("https://"):
            raise ConfigurationError("MinerU", ("MINERU_ENDPOINT must use HTTPS",))
        self.settings = settings
        self.base_url = settings.mineru_endpoint.rstrip("/")

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_name=self.provider_name,
            input_formats=("pdf", "png", "jpg", "jpeg", "jp2", "webp", "gif", "bmp"),
            task_types=("document_structure",),
            supports_tables=True,
            supports_formulas=True,
            returns_coordinates=True,
            returns_confidence=False,
            model_version=self.settings.mineru_mode,
            api_version=self.api_version,
        )

    def parse_page(self, page: PageInput, task_type: str) -> ProviderResult:
        if task_type not in {"document_structure", "document_structure_vl", "text_ocr"}:
            raise ProviderError(self.provider_name, "unsupported_task_type", "Unsupported MinerU task type")
        if page.image_path.stat().st_size > 200 * 1024 * 1024:
            raise ProviderError(self.provider_name, "file_too_large", "Page image exceeds the documented 200 MiB limit")

        data_id = f"page-{page.page_number}-{page.input_sha256[:16]}"
        headers = {
            "Authorization": f"Bearer {self.settings.mineru_api_key}",
            "Content-Type": "application/json",
        }
        request_body = {
            "files": [
                {"name": page.image_path.name, "data_id": data_id, "is_ocr": True}
            ],
            "model_version": self.settings.mineru_mode,
            "enable_formula": True,
            "enable_table": True,
        }
        batch_data = self._request_json(
            "POST",
            f"{self.base_url}/file-urls/batch",
            headers=headers,
            json=request_body,
            safe_to_retry=False,
        )
        batch_id = (batch_data.get("data") or {}).get("batch_id")
        upload_urls = (batch_data.get("data") or {}).get("file_urls") or []
        if not batch_id or not upload_urls:
            raise ProviderError(self.provider_name, "invalid_upload_response", "MinerU did not return a batch id and upload URL")
        self._upload_file(str(upload_urls[0]), page.image_path)
        result_entry = self._poll_batch(str(batch_id), data_id, page.image_path.name)
        zip_url = result_entry.get("full_zip_url")
        if not zip_url:
            raise ProviderError(self.provider_name, "missing_result_url", "MinerU completed without a result archive URL")
        zip_bytes = self._download_zip(str(zip_url))
        try:
            raw_asset, raw_warnings = archive_provider_payload(
                page.document_dir,
                provider=self.provider_name,
                page_number=page.page_number,
                payload=zip_bytes,
                suffix=".zip",
                asset_type="provider_raw_zip",
                api_version=self.api_version,
                model=self.settings.mineru_mode,
                task_type=task_type,
            )
        except ProviderEvidenceError as exc:
            # The raw archive may already be on disk even though registering
            # it in the provider index failed (e.g. corrupt index).  Preserve
            # that evidence identity on the failed attempt.
            error = ProviderError(
                self.provider_name,
                "provider_evidence_error",
                "MinerU result archive was written but provider evidence could not be registered",
            )
            error.attach_raw_payload(
                getattr(exc, "raw_payload_asset_id", None),
                getattr(exc, "raw_payload_sha256", None),
                getattr(exc, "raw_payload_bytes", None),
            )
            raise error from exc

        def _attach_raw(exc: ProviderError) -> None:
            if raw_asset is not None:
                exc.attach_raw_payload(
                    raw_asset.get("asset_id"),
                    raw_asset.get("sha256"),
                    raw_asset.get("bytes"),
                )

        try:
            return self._parse_archived_zip(
                zip_bytes,
                raw_asset,
                raw_warnings,
                page,
                task_type,
                str(batch_id),
                result_entry,
                data_id,
            )
        except ProviderError as exc:
            # ZIP integrity checks, member checks, image extraction, JSON
            # parsing, adapter parsing and result conversion failures all keep
            # the original raw archive linked to the failed attempt.
            _attach_raw(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - preserve evidence on any failure
            error = ProviderError(
                self.provider_name,
                "post_download_processing_failed",
                "MinerU result archive was archived but post-download processing failed",
            )
            _attach_raw(error)
            raise error from exc

    def _parse_archived_zip(
        self,
        zip_bytes: bytes,
        raw_asset: dict[str, Any] | None,
        raw_warnings: list[str],
        page: PageInput,
        task_type: str,
        batch_id: str,
        result_entry: dict[str, Any],
        data_id: str,
    ) -> ProviderResult:
        assets, asset_path_map, asset_warnings = extract_mineru_assets(
            zip_bytes, page, page.assets_dir
        )
        context = page_context_from_input(
            page,
            payload_asset_id=raw_asset["asset_id"] if raw_asset is not None else None,
            asset_path_map=asset_path_map,
        )
        adapter_result = MinerUCloudV4Adapter().parse(zip_bytes, context)
        zip_hash = hashlib.sha256(zip_bytes).hexdigest()
        adapter_result.raw_payload_sha256 = zip_hash
        adapter_result.raw_payload_bytes = len(zip_bytes)
        blocks = adapter_result.blocks
        warnings = list(asset_warnings) + list(adapter_result.warnings) + list(raw_warnings)
        if raw_asset is not None:
            assets.append(raw_asset)
        if not blocks:
            warnings.append("MinerU job completed but no structured blocks were recoverable")
        return ProviderResult(
            provider=self.provider_name,
            model_sku=self.settings.mineru_mode,
            api_version=self.api_version,
            blocks=blocks,
            raw_response_sha256=zip_hash,
            usage={"page_units": 1},
            cost=None,
            warnings=warnings,
            status="success" if blocks else "partial",
            assets=assets,
            regions=[region.to_dict() for region in adapter_result.regions],
            adapter_metadata=adapter_result.to_metadata(),
            provider_internal_scores=adapter_result.provider_internal_scores,
            adapter_extra=dict(adapter_result.extra),
            metadata={
                "remote_batch_id": batch_id,
                "remote_task_id": str(result_entry.get("task_id") or data_id),
                "remote_cleanup_status": "not_documented_no_delete_endpoint",
            },
        )

    def _request_json(
        self, method: str, url: str, *, safe_to_retry: bool = True, **kwargs: Any
    ) -> dict[str, Any]:
        timeout = kwargs.pop("timeout", self.settings.request_timeout)
        try:
            with request_gate(
                self.provider_name,
                self.settings.min_request_interval_seconds,
                self.settings.max_provider_concurrency,
            ).request():
                kwargs.setdefault("allow_redirects", False)
                kwargs.setdefault("stream", True)
                response = request_public_https(
                    method,
                    url,
                    timeout=timeout,
                    blocked_networks=self.settings.blocked_provider_ip_networks,
                    allowed_networks=self.settings.allowed_provider_ip_networks,
                    **kwargs,
                )
        except UnsafeProviderURL as exc:
            raise ProviderError(
                self.provider_name,
                "unsafe_provider_url",
                "MinerU API endpoint failed the network safety policy",
            ) from exc
        except requests.Timeout as exc:
            raise ProviderError(self.provider_name, "request_timeout", "MinerU API request timed out", safe_to_retry) from exc
        except requests.RequestException as exc:
            raise ProviderError(self.provider_name, "network_error", "MinerU API request failed at the network layer", safe_to_retry) from exc
        try:
            if response.status_code == 429:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "MinerU service was throttled or unavailable", True)
            if response.status_code >= 500:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "MinerU service was throttled or unavailable", safe_to_retry)
            if response.status_code in {401, 403}:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "MinerU authentication was rejected")
            if 300 <= response.status_code < 400:
                raise ProviderError(self.provider_name, "unexpected_redirect", "MinerU API redirected unexpectedly")
            if response.status_code >= 400:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "MinerU rejected the request")
            try:
                body = json.loads(
                    read_limited_response(
                        response,
                        8 * 1024 * 1024,
                        self.provider_name,
                        retryable=safe_to_retry,
                    ).decode("utf-8")
                )
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProviderError(self.provider_name, "invalid_json_response", "MinerU returned invalid JSON") from exc
            if not isinstance(body, dict):
                raise ProviderError(self.provider_name, "invalid_response_shape", "MinerU returned an unexpected response shape")
            if body.get("code") not in (None, 0):
                code = str(body.get("code"))
                retryable = code in {"A0208", "-60001", "-60007", "-60009", "-10001"}
                raise ProviderError(self.provider_name, f"mineru_{code}", "MinerU rejected or failed the request", retryable)
            return body
        finally:
            response.close()

    def _upload_file(self, upload_url: str, page_path: Path) -> None:
        try:
            with page_path.open("rb") as file_handle:
                with request_gate(
                    self.provider_name,
                    self.settings.min_request_interval_seconds,
                    self.settings.max_provider_concurrency,
                ).request():
                    response = request_public_https(
                        "PUT",
                        upload_url,
                        data=file_handle,
                        timeout=self.settings.request_timeout,
                        stream=True,
                        blocked_networks=self.settings.blocked_provider_ip_networks,
                        allowed_networks=self.settings.allowed_provider_ip_networks,
                    )
        except UnsafeProviderURL as exc:
            raise ProviderError(self.provider_name, "unsafe_upload_url", "MinerU returned an unsafe signed upload host") from exc
        except requests.Timeout as exc:
            raise ProviderError(self.provider_name, "upload_ambiguous", "MinerU signed upload outcome is unknown; automatic batch resubmission was stopped") from exc
        except requests.RequestException as exc:
            raise ProviderError(self.provider_name, "upload_ambiguous", "MinerU signed upload outcome is unknown; automatic batch resubmission was stopped") from exc
        try:
            if response.status_code in {408, 425, 429} or response.status_code >= 500:
                raise ProviderError(self.provider_name, f"upload_http_{response.status_code}", "MinerU upload service was temporarily unavailable")
            if 300 <= response.status_code < 400:
                raise ProviderError(self.provider_name, "unexpected_redirect", "MinerU signed upload redirected unexpectedly")
            if response.status_code >= 400:
                raise ProviderError(self.provider_name, f"upload_http_{response.status_code}", "MinerU signed upload was rejected")
        finally:
            response.close()

    def _poll_batch(self, batch_id: str, data_id: str, filename: str) -> dict[str, Any]:
        try:
            batch_segment = safe_url_path_segment(batch_id, name="batch id")
        except UnsafeProviderURL as exc:
            raise ProviderError(
                self.provider_name,
                "invalid_batch_id",
                "MinerU returned a batch id that cannot be used as a URL path segment",
            ) from exc
        deadline = time.monotonic() + self.settings.poll_timeout
        headers = {"Authorization": f"Bearer {self.settings.mineru_api_key}"}
        while time.monotonic() < deadline:
            try:
                body = self._request_json(
                    "GET",
                    f"{self.base_url}/extract-results/batch/{batch_segment}",
                    headers=headers,
                )
            except ProviderError as exc:
                if exc.retryable:
                    time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                    continue
                raise
            results = (body.get("data") or {}).get("extract_result") or []
            if isinstance(results, dict):
                results = [results]
            matching = next(
                (
                    item
                    for item in results
                    if item.get("data_id") == data_id or item.get("file_name") == filename
                ),
                None,
            )
            if matching:
                state = str(matching.get("state", "")).lower()
                if state == "done":
                    return matching
                if state == "failed":
                    raise ProviderError(self.provider_name, "task_failed", "MinerU parsing task failed")
                if state not in {"waiting-file", "pending", "running", "converting", ""}:
                    raise ProviderError(self.provider_name, "unknown_task_state", "MinerU returned an unknown task state")
            time.sleep(min(3.0, max(0.0, deadline - time.monotonic())))
        raise ProviderError(self.provider_name, "poll_timeout", "MinerU job exceeded the configured polling timeout")

    def _download_zip(self, zip_url: str) -> bytes:
        try:
            with request_gate(
                self.provider_name,
                self.settings.min_request_interval_seconds,
                self.settings.max_provider_concurrency,
            ).request():
                response = request_public_https(
                    "GET",
                    zip_url,
                    timeout=self.settings.request_timeout,
                    blocked_networks=self.settings.blocked_provider_ip_networks,
                    allowed_networks=self.settings.allowed_provider_ip_networks,
                )
        except UnsafeProviderURL as exc:
            raise ProviderError(self.provider_name, "unsafe_result_url", "MinerU returned an unsafe result host") from exc
        except requests.Timeout as exc:
            raise ProviderError(self.provider_name, "result_timeout", "MinerU result download timed out") from exc
        except requests.RequestException as exc:
            raise ProviderError(self.provider_name, "network_error", "MinerU result download failed") from exc
        try:
            if response.status_code == 429 or response.status_code >= 500:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "MinerU result download was throttled or unavailable")
            if 300 <= response.status_code < 400:
                raise ProviderError(self.provider_name, "unexpected_redirect", "MinerU result URL redirected unexpectedly")
            if response.status_code >= 400:
                raise ProviderError(self.provider_name, f"http_{response.status_code}", "MinerU result download was rejected")
            return read_limited_response(
                response, self.settings.max_result_bytes, self.provider_name, retryable=False
            )
        finally:
            response.close()


def normalize_mineru_zip(
    archive_bytes: bytes,
    page: PageInput,
    assets_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """V1.0-compatible wrapper over MinerUCloudV4Adapter."""

    assets, asset_path_map, asset_warnings = extract_mineru_assets(archive_bytes, page, assets_dir)
    context = page_context_from_input(page, asset_path_map=asset_path_map)
    result = MinerUCloudV4Adapter().parse(archive_bytes, context)
    return result.blocks, assets, asset_warnings + result.warnings


def extract_mineru_assets(
    archive_bytes: bytes,
    page: PageInput,
    assets_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
    """Write packaged result images to private local paths and map them by name."""

    assets: list[dict[str, Any]] = []
    asset_path_map: dict[str, str] = {}
    warnings: list[str] = []
    try:
        archive = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise ProviderError("mineru", "invalid_result_archive", "MinerU result was not a valid ZIP archive") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > 2000 or sum(info.file_size for info in infos) > 512 * 1024 * 1024:
            raise ProviderError("mineru", "result_archive_too_large", "MinerU result archive exceeds the local safety limits")
        if any(
            info.file_size > 128 * 1024 * 1024
            or (info.compress_size > 0 and info.file_size / info.compress_size > 100)
            for info in infos
        ):
            raise ProviderError("mineru", "result_archive_ratio_limit", "MinerU result archive contains an oversized or highly compressed entry")
        if not assets_dir:
            return assets, asset_path_map, warnings
        for info in infos:
            suffix = PurePosixPath(info.filename).suffix.lower()
            if suffix not in _SUPPORTED_ASSET_SUFFIXES or info.file_size <= 0:
                continue
            basename = PurePosixPath(info.filename).name
            if basename in {"full.md", "layout.json"}:
                continue
            asset_bytes = archive.read(info)
            digest = hashlib.sha256(asset_bytes).hexdigest()
            filename = f"p{page.page_number:04d}_{digest[:16]}{suffix}"
            atomic_write(assets_dir / filename, asset_bytes)
            relative_path = f"assets/{filename}"
            assets.append(
                {
                    "asset_id": relative_path,
                    "type": "figure",
                    "kind": "figure",
                    "path": relative_path,
                    "sha256": digest,
                }
            )
            asset_path_map[info.filename] = relative_path
            asset_path_map[basename] = relative_path
    return assets, asset_path_map, warnings
