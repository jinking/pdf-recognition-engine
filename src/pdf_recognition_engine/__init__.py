"""PDF Recognition Engine - page-aware local-first PDF and image recognition."""

from __future__ import annotations

from .version import (
    ADAPTER_VERSIONS,
    ENGINE_VERSION,
    MANIFEST_VERSION,
    SCHEMA_VERSION,
)

__version__ = ENGINE_VERSION

__all__ = [
    "ADAPTER_VERSIONS",
    "ENGINE_VERSION",
    "MANIFEST_VERSION",
    "SCHEMA_VERSION",
    "__version__",
]