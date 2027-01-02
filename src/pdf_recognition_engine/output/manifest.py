"""Manifest assembly for canonical document artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..config import Settings
from ..ingestion import IngestedDocument
from ..preflight import FEATURE_VERSION
from ..routing import ROUTING_RULES_VERSION
from ..utils import sha256_bytes
from ..version import MANIFEST_VERSION


def adapter_versions(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect the adapter identities that actually produced page payloads."""

    seen: dict[tuple[str, str | None, str | None], dict[str, Any]] = {}
    for page in pages:
        for attempt in page.get("processing_attempts", []):
            adapter = attempt.get("adapter")
            if not isinstance(adapter, dict) or not adapter.get("adapter_name"):
                continue
            key = (
                str(adapter["adapter_name"]),
                adapter.get("adapter_version"),
                attempt.get("provider"),
            )
            if key in seen:
                continue
            seen[key] = {
                "adapter_name": adapter["adapter_name"],
                "adapter_version": adapter.get("adapter_version"),
                "provider": attempt.get("provider"),
                "provider_stage": adapter.get("provider_stage"),
                "api_version": adapter.get("api_version"),
            }
    return [seen[key] for key in sorted(seen)]


def build_manifest(
    *,
    public_document: Mapping[str, Any],
    ingested: IngestedDocument,
    settings: Settings,
    json_bytes: bytes,
    markdown_bytes: bytes,
) -> dict[str, Any]:
    """Build the manifest that describes one published document directory."""

    source_path = Path(ingested.path)
    return {
        "manifest_version": MANIFEST_VERSION,
        "schema_version": public_document.get("schema_version"),
        "document_id": public_document["document"]["document_id"],
        "source_name": source_path.name,
        "source_sha256": ingested.source_sha256,
        "source_size_bytes": source_path.stat().st_size,
        "source_mime_type": ingested.source_mime_type,
        "source_type": ingested.source_type,
        "source_metadata": ingested.source_metadata,
        "page_count": len(ingested.pages),
        "configuration": {
            "render_dpi": settings.render_dpi,
            "max_provider_attempts": settings.max_provider_retries,
            "retry_backoff_seconds": settings.retry_backoff_seconds,
            "min_request_interval_seconds": settings.min_request_interval_seconds,
            "max_provider_concurrency": settings.max_provider_concurrency,
            "provider_ip_allowlist": [
                str(network) for network in settings.allowed_provider_ip_networks
            ],
            "routing_rules_version": ROUTING_RULES_VERSION,
            "preflight_feature_version": FEATURE_VERSION,
            "providers": {
                "paddleocr": {
                    "job_url": settings.paddle_job_url,
                    "text_model": settings.paddle_text_model,
                    "structure_model": settings.paddle_structure_model,
                    "vl_model": settings.paddle_vl_model,
                    "credential_configured": bool(settings.paddle_access_token),
                },
                "mineru": {
                    "endpoint": settings.mineru_endpoint,
                    "mode": settings.mineru_mode,
                    "credential_configured": bool(settings.mineru_api_key),
                },
            },
        },
        "started_at": public_document["document"].get("created_at"),
        "completed_at": public_document["document"].get("completed_at"),
        "document_status": public_document["document"]["status"],
        "adapters": adapter_versions(public_document.get("pages", [])),
        "artifacts": {
            "document.json": sha256_bytes(json_bytes),
            "document.md": sha256_bytes(markdown_bytes),
            "assets": [
                {"path": asset["path"], "sha256": asset.get("sha256")}
                for asset in public_document.get("assets", [])
            ],
        },
    }
