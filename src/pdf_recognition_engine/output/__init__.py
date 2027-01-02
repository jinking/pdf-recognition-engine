"""Document JSON assembly, page quality signals, manifest and artifact output.

The package replaces the former ``output.py`` module while keeping the same
public names re-exported here.
"""

from __future__ import annotations

from .document import (
    DEFAULT_SCHEMA_VERSION,
    build_document_json,
    document_status,
    normalize_asset,
    page_quality,
    timestamp,
)
from .manifest import adapter_versions, build_manifest
from .publisher import write_artifacts

__all__ = [
    "DEFAULT_SCHEMA_VERSION",
    "adapter_versions",
    "build_document_json",
    "build_manifest",
    "document_status",
    "normalize_asset",
    "page_quality",
    "timestamp",
    "write_artifacts",
]
