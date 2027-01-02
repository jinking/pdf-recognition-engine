"""The engine, the artifact contract and the adapters version independently.

Three version axes exist and must not collapse into one number:

* the engine version, which moves when the code moves;
* the schema and manifest versions, which move when the artifact contract
  moves;
* the adapter versions, which move when the meaning of the regions an
  adapter produces moves.

This module is the single source of truth.  The tests below make sure the
packaging metadata, the artifact defaults and the adapter classes cannot
drift away from it.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from pdf_recognition_engine import (
    ADAPTER_VERSIONS,
    ENGINE_VERSION,
    MANIFEST_VERSION,
    SCHEMA_VERSION,
    __version__,
)
from pdf_recognition_engine.adapters.mineru_middle import MinerUMiddleJsonAdapter
from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.adapters.paddle_v2 import PaddleAIStudioJobsV2Adapter
from pdf_recognition_engine.output import DEFAULT_SCHEMA_VERSION
from pdf_recognition_engine.validation import DEFAULT_SCHEMA_VERSION as VALIDATION_DEFAULT
from pdf_recognition_engine.version import SUPPORTED_SCHEMA_VERSIONS

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "pyproject.toml"


def test_package_metadata_version_matches_the_engine_version() -> None:
    metadata = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))

    assert metadata["project"]["name"] == "pdf-recognition-engine"
    assert metadata["project"].get("version") in (None, ENGINE_VERSION)
    assert metadata["tool"]["hatch"]["version"]["path"].endswith("version.py")
    assert __version__ == ENGINE_VERSION


def test_artifact_defaults_are_driven_by_the_version_module() -> None:
    assert DEFAULT_SCHEMA_VERSION == SCHEMA_VERSION
    assert VALIDATION_DEFAULT == SCHEMA_VERSION
    assert SCHEMA_VERSION in SUPPORTED_SCHEMA_VERSIONS
    assert "1.0.0" in SUPPORTED_SCHEMA_VERSIONS


def test_adapter_classes_report_the_versions_declared_in_the_module() -> None:
    adapters = (
        PaddleAIStudioJobsV2Adapter,
        MinerUCloudV4Adapter,
        MinerUMiddleJsonAdapter,
    )

    for adapter in adapters:
        assert adapter.adapter_version == ADAPTER_VERSIONS[adapter.adapter_name]


def test_the_three_version_axes_are_declared_separately() -> None:
    assert ENGINE_VERSION == "1.2.0"
    assert SCHEMA_VERSION == "1.2.0"
    assert MANIFEST_VERSION == "1.2.0"
    assert "1.1.0" in SUPPORTED_SCHEMA_VERSIONS
    # The optional middle-json adapter is not on the main line and its
    # parsing contract did not change, so it keeps its own version.
    assert ADAPTER_VERSIONS["mineru_middle_json"] == "1.0.0"
    assert ADAPTER_VERSIONS["paddle_ai_studio_jobs_v2"] == "1.1.0"
    assert ADAPTER_VERSIONS["mineru_cloud_v4"] == "1.1.0"