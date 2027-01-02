"""JSON Schema validation for canonical output artifacts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .models.document import migrate_document_to_v12, validate_document_model
from .version import SCHEMA_VERSION

SCHEMA_FILES = {
    "1.0.0": "document.schema.json",
    "1.1.0": "document.v1.1.schema.json",
    "1.2.0": "document.v1.2.schema.json",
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
    problems = [
        f"{'/'.join(str(part) for part in error.absolute_path) or '$'}: {error.message}"
        for error in errors
    ]
    if not schema_path and version == "1.2.0":
        problems.extend(validate_document_model(document))
    return problems


def validate_document_file(
    path: str | Path,
    schema_path: str | Path | None = None,
    *,
    schema_version: str | None = None,
) -> list[str]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"Could not read JSON: {type(exc).__name__}"]
    return validate_document(document, schema_path, schema_version=schema_version)


def load_document_compatible(
    path: str | Path, *, target_version: str | None = None
) -> dict[str, Any]:
    """Read a V1.0/V1.1/V1.2 document and optionally migrate it to V1.2.

    Raw provider evidence is never rewritten; migration only reorganizes the
    document model (legacy embedded regions become Page.regions + region_ids).
    """

    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if target_version is None:
        return document
    if target_version != "1.2.0":
        raise ValueError(f"Unsupported migration target version: {target_version!r}")
    return migrate_document_to_v12(document)
