"""Small deterministic helpers used by ingestion and cache code."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def stable_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    file_descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(file_descriptor, 0o600)
        with os.fdopen(file_descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON numeric constant {token!r}")


def loads_strict_json(text: str, *, label: str = "JSON document") -> Any:
    """Parse strict RFC 8259 JSON, rejecting NaN/Infinity constants."""

    try:
        return json.loads(text, parse_constant=_reject_json_constant)
    except ValueError as exc:
        raise ValueError(f"{label} is not strict JSON: {exc}") from None


def dumps_strict_json(value: Any, *, label: str = "JSON document", indent: int = 2) -> str:
    """Serialise strict RFC 8259 JSON; fail on any non-finite number.

    ``allow_nan=False`` guarantees that NaN/Infinity/-Infinity are never
    written to an artifact.  The serialised text is parsed again strictly as a
    final guard before the caller writes it to disk.
    """

    try:
        text = json.dumps(value, ensure_ascii=False, indent=indent, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{label} contains non-standard JSON numeric values (NaN/Infinity)"
        ) from exc
    loads_strict_json(text, label=label)
    return text


def json_safe_value(value: Any) -> Any:
    """Return a diagnostic copy where non-finite numbers become ``None``.

    This is for diagnostic metadata (provider config, internal scores), never
    for coordinates: coordinate metadata uses an explicit invalid status.
    """

    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        try:
            return value if math.isfinite(float(value)) else None
        except OverflowError:
            return None
    if isinstance(value, dict):
        return {str(key): json_safe_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe_value(item) for item in value]
    return value
