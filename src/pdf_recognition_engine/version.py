"""Three independent version axes for the engine, the artifacts and the adapters.

The engine deliberately ships three different version numbers.  Conflating
them is what made earlier releases ambiguous: a new engine release was
indistinguishable from a new output contract, and an adapter bug fix looked
like a document format change.

``ENGINE_VERSION``
    The installed engine package version.  It moves when the code moves.

``SCHEMA_VERSION`` / ``MANIFEST_VERSION``
    The version of the canonical ``document.json`` / ``manifest.json``
    contracts that newly produced artifacts are written against.  Reading
    older artifacts stays supported through
    :mod:`pdf_recognition_engine.validation`.

``ADAPTER_VERSIONS``
    The parsing-contract version of every provider adapter.  It moves only
    when the meaning of the regions that adapter produces moves.

Bumping one axis never implies bumping another.
``tests/unit/test_version_contract.py`` enforces that the packaging
metadata, the artifact defaults and the adapter contracts all agree with
this module.
"""

from __future__ import annotations

ENGINE_VERSION = "1.2.0"
SCHEMA_VERSION = "1.2.0"
MANIFEST_VERSION = "1.2.0"

PADDLE_ADAPTER_VERSION = "1.1.0"
MINERU_CLOUD_ADAPTER_VERSION = "1.1.0"
MINERU_MIDDLE_ADAPTER_VERSION = "1.0.0"

ADAPTER_VERSIONS: dict[str, str] = {
    "paddle_ai_studio_jobs_v2": PADDLE_ADAPTER_VERSION,
    "mineru_cloud_v4": MINERU_CLOUD_ADAPTER_VERSION,
    "mineru_middle_json": MINERU_MIDDLE_ADAPTER_VERSION,
}

SUPPORTED_SCHEMA_VERSIONS: tuple[str, ...] = ("1.0.0", "1.1.0", SCHEMA_VERSION)

__all__ = [
    "ADAPTER_VERSIONS",
    "ENGINE_VERSION",
    "MANIFEST_VERSION",
    "MINERU_CLOUD_ADAPTER_VERSION",
    "MINERU_MIDDLE_ADAPTER_VERSION",
    "PADDLE_ADAPTER_VERSION",
    "SCHEMA_VERSION",
    "SUPPORTED_SCHEMA_VERSIONS",
]