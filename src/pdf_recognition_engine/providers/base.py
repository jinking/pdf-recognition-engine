"""Provider-neutral interfaces shared by the router and provider adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class ProviderCapabilities:
    provider_name: str
    input_formats: tuple[str, ...]
    task_types: tuple[str, ...]
    supports_tables: bool
    supports_formulas: bool
    returns_coordinates: bool
    returns_confidence: bool
    model_version: str | None = None
    api_version: str | None = None
    supports_reading_order: bool = False
    returns_regions: bool = False


@dataclass(frozen=True)
class PageInput:
    page_number: int
    image_path: Path
    input_sha256: str
    page_width: float
    page_height: float
    pixel_width: int
    pixel_height: int
    source_type: str
    rotation: int = 0
    assets_dir: Path | None = None
    document_dir: Path | None = None
    render_dpi: float | None = None
    source_page_asset_id: str | None = None
    ocr_input_asset_id: str | None = None


@dataclass
class ProviderResult:
    provider: str
    model_sku: str | None
    api_version: str | None
    blocks: list[dict[str, Any]] = field(default_factory=list)
    raw_response_sha256: str | None = None
    usage: dict[str, Any] | None = None
    cost: float | None = None
    warnings: list[str] = field(default_factory=list)
    status: str = "success"
    assets: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    regions: list[dict[str, Any]] = field(default_factory=list)
    adapter_metadata: dict[str, Any] = field(default_factory=dict)
    provider_internal_scores: dict[str, Any] | None = None
    adapter_extra: dict[str, Any] = field(default_factory=dict)


class DocumentProvider(Protocol):
    provider_name: str

    def capabilities(self) -> ProviderCapabilities: ...

    def parse_page(self, page: PageInput, task_type: str) -> ProviderResult: ...


class ProviderError(RuntimeError):
    """Safe provider failure that never embeds request credentials or content."""

    def __init__(self, provider: str, code: str, message: str, retryable: bool = False):
        self.provider = provider
        self.code = code
        self.retryable = retryable
        # Set when a raw payload was archived before the failure happened, so the
        # evidence stays linked to the failed attempt.
        self.raw_payload_asset_id: str | None = None
        self.raw_payload_sha256: str | None = None
        self.raw_payload_bytes: int | None = None
        super().__init__(message)

    def attach_raw_payload(
        self,
        asset_id: str | None,
        sha256: str | None,
        size: int | None,
    ) -> None:
        self.raw_payload_asset_id = asset_id
        self.raw_payload_sha256 = sha256
        self.raw_payload_bytes = size
