"""Provider raw payload evidence archive (V1.1 P1.1).

The byte-for-byte provider response is archived before any parsing happens.
Downstream TextRegions, scores and coordinates always reference this archive so
that evidence never depends on an in-memory parse result.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .utils import atomic_write, sha256_bytes, sha256_file

RAW_PROVIDER_ASSET_TYPES = ("provider_raw_json", "provider_raw_zip")
PROVIDER_ARCHIVE_DIRNAME = "provider"
PROVIDER_INDEX_FILENAME = "index.json"
PROVIDER_INDEX_VERSION = "1.0.0"

_PROVIDER_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SUFFIX_PATTERN = re.compile(r"^\.[a-z0-9]+$")


def archive_provider_payload(
    document_dir: Path | None,
    *,
    provider: str,
    page_number: int,
    payload: bytes,
    suffix: str,
    asset_type: str,
    api_version: str | None = None,
    model: str | None = None,
    task_type: str | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Persist one raw provider response and register it in the provider index.

    Returns ``(asset_record, warnings)``.  The archive is immutable: an existing
    canonical file is reused when its bytes match, and a content-suffixed file
    is written when a rerun produced different bytes for the same page.
    """

    if asset_type not in RAW_PROVIDER_ASSET_TYPES:
        raise ValueError(f"Unsupported raw provider asset type: {asset_type}")
    if not _PROVIDER_NAME_PATTERN.match(provider):
        raise ValueError(f"Unsupported provider archive name: {provider}")
    if page_number < 1:
        raise ValueError("page_number must be >= 1")
    normalized_suffix = suffix if suffix.startswith(".") else f".{suffix}"
    if not _SUFFIX_PATTERN.match(normalized_suffix):
        raise ValueError(f"Unsupported raw provider payload suffix: {suffix}")
    if document_dir is None:
        return None, ["Raw provider payload was not archived: no document directory was configured"]

    digest = sha256_bytes(payload)
    archive_dir = Path(document_dir) / PROVIDER_ARCHIVE_DIRNAME / provider
    canonical_name = f"page-{page_number:04d}{normalized_suffix}"
    canonical_path = archive_dir / canonical_name
    reused = False
    if canonical_path.exists():
        if canonical_path.is_file() and sha256_file(canonical_path) == digest:
            target_path = canonical_path
            reused = True
        else:
            target_path = archive_dir / f"page-{page_number:04d}-{digest[:12]}{normalized_suffix}"
    else:
        target_path = canonical_path

    if not target_path.exists():
        atomic_write(target_path, payload)
    elif not reused and sha256_file(target_path) != digest:
        target_path = archive_dir / f"page-{page_number:04d}-{digest[:12]}-{digest[12:16]}{normalized_suffix}"
        atomic_write(target_path, payload)
    else:
        reused = True

    root = Path(document_dir)
    relative_path = target_path.relative_to(root).as_posix()
    index_path = root / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME
    existing_entries, index_warnings = _load_provider_index(index_path)
    previous = next(
        (
            item
            for item in existing_entries
            if item.get("asset_id") == relative_path and item.get("sha256") == digest
        ),
        None,
    )
    asset = {
        "asset_id": relative_path,
        "type": asset_type,
        # V1.0 asset schema compatibility: `kind` mirrors `type`.
        "kind": asset_type,
        "path": relative_path,
        "sha256": digest,
        "bytes": len(payload),
        "page_number": page_number,
        "provider": provider,
        "api_version": api_version,
        "model": model,
        "task_type": task_type,
        "archived_at": previous.get("archived_at") if previous else _timestamp(),
    }
    warnings: list[str] = list(index_warnings)
    if not reused:
        warnings.extend(_update_provider_index(index_path, existing_entries, asset))
    return asset, warnings


def load_provider_index(document_dir: Path | None) -> list[dict[str, Any]]:
    """Return every raw provider payload archived for this document.

    The index is the process level registry of provider evidence: it keeps
    entries for successful, partial, failed and escalated attempts alike, so a
    payload is never lost when a later provider supersedes an earlier one.
    """

    if document_dir is None:
        return []
    index_path = Path(document_dir) / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME
    entries, _ = _load_provider_index(index_path)
    return entries


def verify_asset_consistency(
    document_dir: Path | None, assets: list[dict[str, Any]]
) -> list[str]:
    """Cross-check document assets, the provider index and the files on disk.

    Returns one message per inconsistency.  An empty list means the asset
    chain is complete and consistent.
    """

    problems: list[str] = []
    if document_dir is None:
        return problems
    root = Path(document_dir)
    seen_ids: set[str] = set()
    index_entries = {
        str(entry.get("asset_id")): entry for entry in load_provider_index(root)
    }
    for asset in assets:
        asset_id = str(asset.get("asset_id") or "")
        path_value = str(asset.get("path") or "")
        if not asset_id or not path_value:
            problems.append("asset record is missing asset_id or path")
            continue
        if asset_id in seen_ids:
            problems.append(f"duplicate asset_id: {asset_id}")
        seen_ids.add(asset_id)
        relative = Path(path_value)
        if relative.is_absolute() or ".." in relative.parts:
            problems.append(f"asset path escapes the document directory: {path_value}")
            continue
        target = root / relative
        if not target.is_file():
            problems.append(f"asset file is missing: {path_value}")
            continue
        digest = asset.get("sha256")
        if digest and sha256_file(target) != digest:
            problems.append(f"asset sha256 does not match the file on disk: {path_value}")
        size = asset.get("bytes")
        if size is not None and target.stat().st_size != int(size):
            problems.append(f"asset byte size does not match the file on disk: {path_value}")
    for asset_id in index_entries:
        if asset_id not in seen_ids:
            problems.append(
                f"archived provider payload is missing from the document assets: {asset_id}"
            )
    return problems


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _load_provider_index(index_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if not index_path.exists():
        return [], []
    try:
        existing = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], [f"Provider raw payload index could not be read and was rebuilt: {index_path.name}"]
    raw_entries = existing.get("entries") if isinstance(existing, dict) else None
    if not isinstance(raw_entries, list):
        return [], [f"Provider raw payload index could not be read and was rebuilt: {index_path.name}"]
    return [item for item in raw_entries if isinstance(item, dict)], []


def _update_provider_index(
    index_path: Path, entries: list[dict[str, Any]], entry: dict[str, Any]
) -> list[str]:
    entries = [item for item in entries if item.get("asset_id") != entry["asset_id"]]
    entries.append(dict(entry))
    entries.sort(key=lambda item: (str(item.get("provider") or ""), int(item.get("page_number") or 0), str(item.get("asset_id") or "")))
    index = {
        "index_version": PROVIDER_INDEX_VERSION,
        "document_dir": ".",
        "note": "Immutable archive of raw provider responses; entries are registered per archived file.",
        "entries": entries,
    }
    try:
        atomic_write(
            index_path,
            (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    except OSError:
        return [f"Provider raw payload was archived but the index could not be updated: {index_path.name}"]
    return []
