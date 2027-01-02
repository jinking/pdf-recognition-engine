"""Stable public entry points for document recognition.

The orchestration was split into :mod:`~pdf_recognition_engine.orchestration`
and the artifact writers into :mod:`~pdf_recognition_engine.output`; this module
keeps the historical import surface (``run_document`` and the helpers tests or
callers patch on ``pdf_recognition_engine.engine``) intact.
"""

from __future__ import annotations

from .evidence import load_provider_index, verify_asset_consistency
from .native_pdf import extract_native_page
from .orchestration.document_runner import (
    _persist_page_render,
    _provider_signature,
    _route_signature,
    _stored_asset_is_valid,
    _unprocessed_fingerprint_stubs,
    _unprocessed_page_stubs,
    run_document,
)
from .orchestration.page_processor import (
    _merge_native_and_provider_blocks,
    _merge_reading_order,
    process_page,
)
from .output import (
    adapter_versions as _adapter_versions,
)
from .output import (
    build_document_json,
    page_quality,
    timestamp,
)
from .preflight import (
    FEATURE_VERSION,
    analyze_image_page,
    analyze_pdf_page,
    merge_scanned_pdf_features,
)
from .quality import evaluate_page_quality
from .routing import ROUTING_RULES_VERSION
from .version import ENGINE_VERSION, MANIFEST_VERSION, SCHEMA_VERSION

__all__ = [
    "ENGINE_VERSION",
    "FEATURE_VERSION",
    "MANIFEST_VERSION",
    "ROUTING_RULES_VERSION",
    "SCHEMA_VERSION",
    "_adapter_versions",
    "_merge_native_and_provider_blocks",
    "_merge_reading_order",
    "_persist_page_render",
    "_provider_signature",
    "_route_signature",
    "_stored_asset_is_valid",
    "_unprocessed_fingerprint_stubs",
    "_unprocessed_page_stubs",
    "analyze_image_page",
    "analyze_pdf_page",
    "build_document_json",
    "evaluate_page_quality",
    "extract_native_page",
    "load_provider_index",
    "merge_scanned_pdf_features",
    "page_quality",
    "process_page",
    "run_document",
    "timestamp",
    "verify_asset_consistency",
]
