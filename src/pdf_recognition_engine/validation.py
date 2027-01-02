"""JSON Schema validation for canonical output artifacts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .utils import loads_strict_json
from .version import SCHEMA_VERSION

SCHEMA_FILES = {
    "1.0.0": "document.schema.json",
    "1.1.0": "document.v1.1.schema.json",
}
DEFAULT_SCHEMA_VERSION = SCHEMA_VERSION


def _schema_filename(schema_version: str) -> str:
    return SCHEMA_FILES.get(str(schema_version), SCHEMA_FILES["1.0.0"])


def _resolve_schema_path(schema_version: str) -> Path:
    filename = _schema_filename(schema_version)
    source_tree_schema = Path(__file__).parents[2] / "schemas" / filename
    packaged_schema = Path(__file__).parent / "schemas" / filename
    return source_tree_schema if source_tree_schema.exists() else packaged_schema


def load_validator(
    schema_path: str | Path | None = None,
    *,
    schema_version: str = DEFAULT_SCHEMA_VERSION,
) -> Draft202012Validator:
    if schema_path:
        path = Path(schema_path)
    else:
        path = _resolve_schema_path(schema_version)
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_document(
    document: dict[str, Any],
    schema_path: str | Path | None = None,
    *,
    schema_version: str | None = None,
) -> list[str]:
    version = schema_version or str(document.get("schema_version") or "1.0.0")
    validator = load_validator(schema_path, schema_version=version)
    errors = sorted(validator.iter_errors(document), key=lambda error: list(error.absolute_path))
    return [f"{'/'.join(str(part) for part in error.absolute_path) or '$'}: {error.message}" for error in errors]


def validate_document_file(
    path: str | Path,
    schema_path: str | Path | None = None,
    *,
    schema_version: str | None = None,
) -> list[str]:
    try:
        document = loads_strict_json(
            Path(path).read_text(encoding="utf-8"), label="Canonical document"
        )
    except (OSError, ValueError) as exc:
        return [f"Could not read strict JSON: {type(exc).__name__}"]
    return validate_document(document, schema_path, schema_version=schema_version)
