"""Provider raw payload evidence archive (V1.1 P1.1).

The byte-for-byte provider response is archived before any parsing happens.
Downstream TextRegions, scores and coordinates always reference this archive so
that evidence never depends on an in-memory parse result.

P1.7 post-merge review hardening:

* the provider index is always repaired when the payload file is reused, so a
  crash between writing the file and updating the index can no longer leave an
  unindexed raw payload;
* consistency is checked bidirectionally (index <-> document assets <-> disk)
  including metadata fields, duplicates, missing files, tampering, path
  escape and symlinks;
* a corrupt index is never silently treated as empty: it either fails
  explicitly or is recovered from trusted document assets and verified disk
  files with a recorded recovery event.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .utils import atomic_write, loads_strict_json, sha256_bytes, sha256_file

RAW_PROVIDER_ASSET_TYPES = ("provider_raw_json", "provider_raw_zip")
PROVIDER_ARCHIVE_DIRNAME = "provider"
PROVIDER_INDEX_FILENAME = "index.json"
PROVIDER_INDEX_VERSION = "1.0.0"

_PROVIDER_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SUFFIX_PATTERN = re.compile(r"^\.[a-z0-9]+$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_ARCHIVE_FILENAME_PATTERN = re.compile(
    r"^page-\d{4}(?:-[0-9a-f]{12,64})?\.(?:json|jsonl|zip)$"
)

_REQUIRED_ENTRY_FIELDS = (
    "asset_id",
    "type",
    "path",
    "sha256",
    "bytes",
    "page_number",
    "provider",
)
_COMPARED_ENTRY_FIELDS = (
    "asset_id",
    "type",
    "kind",
    "path",
    "sha256",
    "bytes",
    "page_number",
    "provider",
    "api_version",
    "model",
    "task_type",
)


class ProviderEvidenceError(ValueError):
    """Raised when provider evidence is corrupt or cannot be safely updated.

    When the raw payload file was already written before the failure (for
    example a corrupt provider index prevented the index update), the exception
    carries the archived payload identity so the caller can still attach the
    raw evidence to the failed attempt.
    """

    def __init__(
        self,
        message: str,
        *,
        raw_payload_asset_id: str | None = None,
        raw_payload_sha256: str | None = None,
        raw_payload_bytes: int | None = None,
    ) -> None:
        super().__init__(message)
        self.raw_payload_asset_id = raw_payload_asset_id
        self.raw_payload_sha256 = raw_payload_sha256
        self.raw_payload_bytes = raw_payload_bytes


@dataclass
class ProviderIndexState:
    state: str  # "missing" | "ok" | "corrupt"
    entries: list[dict[str, Any]] = field(default_factory=list)
    repair_log: list[dict[str, Any]] = field(default_factory=list)
    recovery: dict[str, Any] | None = None
    error: str | None = None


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
    Regardless of whether the file is new or reused, its index record is
    guaranteed to exist and match the archived bytes.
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

    root = Path(document_dir)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = sha256_bytes(payload)
    archive_dir = root / PROVIDER_ARCHIVE_DIRNAME / provider
    archive_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    canonical_name = f"page-{page_number:04d}{normalized_suffix}"
    canonical_path = archive_dir / canonical_name
    _ensure_within_root(root, canonical_path)

    target_path: Path
    if canonical_path.exists():
        if canonical_path.is_file() and _path_is_plain_file(root, canonical_path) and sha256_file(canonical_path) == digest:
            target_path = canonical_path
        else:
            target_path = archive_dir / (
                f"page-{page_number:04d}-{digest[:12]}{normalized_suffix}"
            )
    else:
        target_path = canonical_path

    _ensure_within_root(root, target_path)
    if not target_path.exists():
        atomic_write(target_path, payload)
    elif target_path.is_file() and sha256_file(target_path) == digest:
        pass
    else:
        # Extremely unlikely digest-prefix collision: keep extending the suffix.
        for length in (16, 20, 24, 32, 64):
            alternative = archive_dir / (
                f"page-{page_number:04d}-{digest[: length]}{normalized_suffix}"
            )
            _ensure_within_root(root, alternative)
            if alternative.exists() and sha256_file(alternative) != digest:
                continue
            if not alternative.exists():
                atomic_write(alternative, payload)
            target_path = alternative
            break
        else:  # pragma: no cover - SHA-256 collision guard
            raise ProviderEvidenceError("Could not allocate a unique archive file name")

    relative_path = target_path.relative_to(root).as_posix()
    if sha256_file(target_path) != digest:
        raise ProviderEvidenceError(
            "Archived provider payload bytes do not match the archive digest",
            raw_payload_asset_id=relative_path,
            raw_payload_sha256=digest,
            raw_payload_bytes=len(payload),
        )

    index_path = root / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME
    index_state = _read_provider_index(index_path)
    if index_state.state == "corrupt":
        raise ProviderEvidenceError(
            "Provider raw payload index is corrupt and cannot be safely updated: "
            f"{index_state.error}",
            raw_payload_asset_id=relative_path,
            raw_payload_sha256=digest,
            raw_payload_bytes=len(payload),
        )
    warnings: list[str] = []
    repairs = list(index_state.repair_log)
    entries = list(index_state.entries)

    previous_entries = [
        item for item in entries if item.get("asset_id") == relative_path
    ]
    previous = previous_entries[0] if previous_entries else None
    asset: dict[str, Any] = {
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
    if len(previous_entries) > 1:
        warnings.append(
            f"Provider index contained duplicate entries for {relative_path}; they were consolidated"
        )
        repairs.append(
            _repair_event("duplicate_entry_removed", relative_path, "duplicate entries consolidated")
        )
    if previous is not None and _entry_core(previous) != _entry_core(asset):
        warnings.append(
            f"Provider index entry for {relative_path} did not match the archived payload and was repaired"
        )
        repairs.append(
            _repair_event(
                "entry_repaired",
                relative_path,
                "index fields did not match the archived payload on disk",
            )
        )

    needs_update = (
        previous is None
        or len(previous_entries) != 1
        or _entry_core(previous) != _entry_core(asset)
    )
    if needs_update:
        warnings.extend(
            _update_provider_index(index_path, entries, asset, repair_log=repairs)
        )
    return asset, warnings


def load_provider_index_for_run(
    document_dir: Path | None, assets: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return provider index entries for an ongoing document run.

    A corrupt index is recovered **only** from trusted document assets whose
    corresponding on-disk file exists and matches the recorded SHA-256/size,
    with safe provider-archive paths.  If the index is corrupt and cannot be
    recovered that way, this raises :class:`ProviderEvidenceError` explicitly:
    it never returns an empty list or silently overwrites the index.
    """

    if document_dir is None:
        return [], []
    root = Path(document_dir)
    index_path = root / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME
    state = _read_provider_index(index_path)
    if state.state != "corrupt":
        return state.entries, []
    recovered, problems = _recover_provider_index_with_problems(root, assets, state)
    if recovered is None:
        detail = "; ".join(problems) if problems else str(state.error)
        raise ProviderEvidenceError(
            "Provider raw payload index is corrupt and could not be recovered from "
            f"trusted document assets and verified files: {detail}"
        )
    warning = (
        "Provider raw payload index was corrupt and was recovered from trusted "
        f"document assets and verified files ({len(recovered.entries)} entries)"
    )
    return recovered.entries, [warning]


def load_provider_index(
    document_dir: Path | None, *, strict: bool = True
) -> list[dict[str, Any]]:
    """Return every raw provider payload archived for this document.

    The index is the process level registry of provider evidence: it keeps
    entries for successful, partial, failed and escalated attempts alike, so a
    payload is never lost when a later provider supersedes an earlier one.

    A corrupt index is never silently treated as empty.  With ``strict=True``
    it raises :class:`ProviderEvidenceError`; with ``strict=False`` it returns
    an empty list for introspection only.
    """

    if document_dir is None:
        return []
    index_path = Path(document_dir) / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME
    state = _read_provider_index(index_path)
    if state.state == "corrupt":
        if strict:
            raise ProviderEvidenceError(
                "Provider raw payload index is corrupt: " f"{state.error}"
            )
        return []
    return state.entries


def verify_asset_consistency(
    document_dir: Path | None, assets: list[dict[str, Any]]
) -> list[str]:
    """Cross-check document assets, the provider index and the files on disk.

    Returns one message per inconsistency.  An empty list means the asset
    chain is complete and consistent.  Checks are bidirectional:

    * document assets -> disk, provider index (all metadata fields);
    * provider index -> document assets and disk;
    * duplicate entries / duplicate asset ids;
    * missing files, tampered files, path escapes and symlinks;
    * orphan provider files on disk;
    * corrupt index recovery from trusted document assets + verified files.
    """

    problems: list[str] = []
    if document_dir is None:
        return problems
    root = Path(document_dir)
    index_path = root / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME

    assets_by_id: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    for asset in assets:
        asset_id = str(asset.get("asset_id") or "")
        path_value = str(asset.get("path") or "")
        if not asset_id or not path_value:
            problems.append("asset record is missing asset_id or path")
            continue
        if asset_id in seen_ids:
            problems.append(f"duplicate asset_id: {asset_id}")
        seen_ids.add(asset_id)
        assets_by_id[asset_id] = asset
        target, path_problem = _resolve_asset_path(root, path_value)
        if path_problem:
            problems.append(f"{path_problem}: {path_value}")
            continue
        assert target is not None
        if not target.exists() or not target.is_file():
            problems.append(f"asset file is missing: {path_value}")
            continue
        digest = asset.get("sha256")
        if digest and sha256_file(target) != digest:
            problems.append(f"asset sha256 does not match the file on disk: {path_value}")
        size = asset.get("bytes")
        if size is not None and target.stat().st_size != int(size):
            problems.append(f"asset byte size does not match the file on disk: {path_value}")

    state = _read_provider_index(index_path)
    if state.state == "corrupt":
        recovered, recovery_problems = _recover_provider_index_with_problems(
            root, assets, state
        )
        if recovered is None:
            detail = "; ".join(recovery_problems) if recovery_problems else state.error
            problems.append(
                "provider index is corrupt and could not be recovered: "
                f"{detail}"
            )
            return problems
        state = recovered

    existing_entries = state.entries
    index_by_id: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for entry in existing_entries:
        entry_id = str(entry.get("asset_id") or "")
        if entry_id in index_by_id:
            duplicates.add(entry_id)
            continue
        index_by_id[entry_id] = entry
    for asset_id in sorted(duplicates):
        problems.append(f"duplicate provider index entry: {asset_id}")

    if state.state == "missing":
        raw_assets = [
            item
            for item in assets
            if item.get("type") in RAW_PROVIDER_ASSET_TYPES
            or item.get("kind") in RAW_PROVIDER_ASSET_TYPES
        ]
        disk_files = _list_provider_files(root)
        if raw_assets or disk_files:
            problems.append(
                "provider index is missing for archived provider payloads: "
                f"{len(raw_assets)} raw asset(s), {len(disk_files)} file(s) on disk"
            )
        return problems

    # Provider index -> document assets; also verify metadata fields and files.
    for entry_id, entry in index_by_id.items():
        asset = assets_by_id.get(entry_id)
        if asset is None:
            problems.append(
                f"archived provider payload is missing from the document assets: {entry_id}"
            )
        else:
            problems.extend(_compare_entry_with_asset(entry, asset))
        entry_path = str(entry.get("path") or entry_id)
        target, path_problem = _resolve_asset_path(root, entry_path)
        if path_problem:
            problems.append(f"{path_problem}: {entry_path}")
            continue
        assert target is not None
        if not target.exists() or not target.is_file():
            problems.append(f"archived provider file is missing: {entry_path}")
            continue
        if sha256_file(target) != entry.get("sha256"):
            problems.append(f"provider index sha256 does not match the file on disk: {entry_id}")
        size = entry.get("bytes")
        if size is not None and target.stat().st_size != int(size):
            problems.append(
                f"provider index byte size does not match the file on disk: {entry_id}"
            )

    # Document assets -> provider index (raw provider assets must be indexed).
    for asset_id, asset in assets_by_id.items():
        asset_type = asset.get("type") or asset.get("kind")
        if asset_type not in RAW_PROVIDER_ASSET_TYPES:
            continue
        if asset_id not in index_by_id:
            problems.append(
                f"document asset is missing from the provider index: {asset_id}"
            )
        else:
            problems.extend(_compare_entry_with_asset(index_by_id[asset_id], asset))

    # Any raw file on disk must be registered in the index.
    for relative_path in _list_provider_files(root):
        if relative_path not in index_by_id and relative_path not in {
            str(entry.get("path")) for entry in index_by_id.values()
        }:
            problems.append(
                f"archived provider file is not registered in the provider index: {relative_path}"
            )
    return list(dict.fromkeys(problems))


def _recover_provider_index(
    root: Path, assets: list[dict[str, Any]], state: ProviderIndexState
) -> ProviderIndexState | None:
    recovered, _problems = _recover_provider_index_with_problems(root, assets, state)
    return recovered


def _recover_provider_index_with_problems(
    root: Path, assets: list[dict[str, Any]], state: ProviderIndexState
) -> tuple[ProviderIndexState | None, list[str]]:
    """Rebuild a corrupt index only from trusted assets and verified files.

    Every recovered entry must come from a document asset record of a raw
    provider type, point inside ``provider/<provider>/`` with a canonical
    archive file name, exist as a regular non-symlink file, and match both the
    recorded SHA-256 and size.  Duplicate records, unregistered files on disk
    or any unsafe path make recovery fail: scanning arbitrary directory files
    to infer a provider identity is explicitly not allowed.
    """

    problems: list[str] = []
    raw_assets = [
        item
        for item in assets
        if (item.get("type") or item.get("kind")) in RAW_PROVIDER_ASSET_TYPES
    ]
    if not raw_assets:
        return None, ["document assets contain no trusted raw provider evidence"]
    entries: list[dict[str, Any]] = []
    covered_files: set[str] = set()
    seen_asset_ids: set[str] = set()
    seen_paths: set[str] = set()
    for asset in raw_assets:
        asset_id = str(asset.get("asset_id") or "")
        path_value = str(asset.get("path") or "")
        if not asset_id or not path_value:
            problems.append("trusted raw provider asset record is missing asset_id or path")
            continue
        if asset_id != path_value:
            problems.append(
                f"trusted raw provider asset_id {asset_id!r} does not match its path {path_value!r}"
            )
            continue
        if asset_id in seen_asset_ids or path_value in seen_paths:
            problems.append(f"duplicate raw provider asset record: {asset_id}")
            continue
        seen_asset_ids.add(asset_id)
        seen_paths.add(path_value)
        provider = asset.get("provider")
        asset_type = asset.get("type") or asset.get("kind")
        if not isinstance(provider, str) or not _PROVIDER_NAME_PATTERN.match(provider):
            problems.append(f"trusted raw provider asset has an invalid provider: {asset_id}")
            continue
        if asset_type not in RAW_PROVIDER_ASSET_TYPES:
            problems.append(f"unexpected raw provider asset type for {asset_id}")
            continue
        path_parts = PurePosixPath(path_value).parts
        if (
            len(path_parts) != 3
            or path_parts[0] != PROVIDER_ARCHIVE_DIRNAME
            or path_parts[1] != provider
            or "\\" in path_value
            or not _ARCHIVE_FILENAME_PATTERN.match(path_parts[2])
        ):
            problems.append(
                f"trusted raw provider asset path is not a canonical provider archive path: {path_value}"
            )
            continue
        expected_type = (
            "provider_raw_zip"
            if path_parts[2].endswith(".zip")
            else "provider_raw_json"
        )
        if asset_type != expected_type:
            problems.append(
                f"raw provider asset type {asset_type!r} does not match its archive suffix: {path_value}"
            )
            continue
        target, path_problem = _resolve_asset_path(root, path_value)
        if path_problem or target is None:
            problems.append(
                f"trusted raw provider asset path is unsafe: {path_value} ({path_problem})"
            )
            continue
        if not target.exists() or not target.is_file():
            problems.append(f"trusted provider file is missing: {path_value}")
            continue
        digest = asset.get("sha256")
        if not isinstance(digest, str) or not _SHA256_PATTERN.match(digest):
            problems.append(f"trusted provider asset has an invalid sha256: {path_value}")
            continue
        if sha256_file(target) != digest:
            problems.append(
                f"trusted provider file sha256 does not match the document asset: {path_value}"
            )
            continue
        size = asset.get("bytes")
        if size is not None:
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                problems.append(f"trusted provider asset has an invalid byte size: {path_value}")
                continue
            if target.stat().st_size != size:
                problems.append(
                    f"trusted provider file size does not match the document asset: {path_value}"
                )
                continue
        required = {
            "asset_id": asset_id,
            "type": asset_type,
            "path": path_value,
            "sha256": digest,
            "bytes": int(size) if size is not None else target.stat().st_size,
            "page_number": asset.get("page_number"),
            "provider": provider,
        }
        if not _entry_structurally_valid(required):
            problems.append(f"trusted raw provider asset record is malformed: {asset_id}")
            continue
        entry = dict(required)
        entry["kind"] = required["type"]
        for optional_key in ("api_version", "model", "task_type", "archived_at"):
            if optional_key in asset:
                entry[optional_key] = asset.get(optional_key)
        entry.setdefault("archived_at", _timestamp())
        entries.append(entry)
        covered_files.add(Path(path_value).as_posix())
    if problems:
        return None, problems
    disk_files = set(_list_provider_files(root))
    unregistered = sorted(disk_files - covered_files)
    if unregistered:
        return None, [
            f"unregistered provider file exists on disk: {path_value}"
            for path_value in unregistered
        ]
    if not entries:
        return None, ["no trusted raw provider evidence could be recovered"]
    recovery = {
        "recovered_at": _timestamp(),
        "reason": f"corrupt provider index ({state.error})",
        "source": "trusted document assets + verified files on disk",
        "recovered_entries": len(entries),
    }
    entries.sort(key=_entry_sort_key)
    index_path = root / PROVIDER_ARCHIVE_DIRNAME / PROVIDER_INDEX_FILENAME
    try:
        _write_index(index_path, entries, repair_log=[], recovery=recovery)
    except OSError as exc:
        return None, [f"provider index could not be rewritten ({type(exc).__name__})"]
    return (
        ProviderIndexState(
            state="ok", entries=entries, repair_log=[], recovery=recovery
        ),
        [],
    )



def _compare_entry_with_asset(
    entry: dict[str, Any], asset: dict[str, Any]
) -> list[str]:
    problems: list[str] = []
    entry_id = str(entry.get("asset_id") or asset.get("asset_id") or "")
    for field_name in _COMPARED_ENTRY_FIELDS:
        if field_name not in entry:
            continue
        if field_name == "kind" and "kind" not in asset:
            continue
        if field_name not in asset:
            problems.append(
                f"document asset is missing field {field_name} required by the provider index for {entry_id}"
            )
            continue
        if entry.get(field_name) != asset.get(field_name):
            problems.append(
                f"provider index field {field_name} does not match the document asset for {entry_id}"
            )
    return problems


def _entry_sort_key(entry: dict[str, Any]) -> tuple[str, int, str]:
    try:
        page_number = int(entry.get("page_number") or 0)
    except (TypeError, ValueError):
        page_number = 0
    return (
        str(entry.get("provider") or ""),
        page_number,
        str(entry.get("asset_id") or ""),
    )


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _repair_event(action: str, asset_id: str, detail: str) -> dict[str, Any]:
    return {
        "at": _timestamp(),
        "action": action,
        "asset_id": asset_id,
        "detail": detail,
    }


def _entry_core(entry: dict[str, Any]) -> dict[str, Any]:
    return {field_name: entry.get(field_name) for field_name in _COMPARED_ENTRY_FIELDS}


def _entry_structurally_valid(entry: dict[str, Any]) -> bool:
    for field_name in _REQUIRED_ENTRY_FIELDS:
        if field_name not in entry:
            return False
    asset_id = entry.get("asset_id")
    path_value = entry.get("path")
    digest = entry.get("sha256")
    size = entry.get("bytes")
    page_number = entry.get("page_number")
    provider = entry.get("provider")
    asset_type = entry.get("type")
    if not isinstance(asset_id, str) or not asset_id:
        return False
    if not isinstance(path_value, str) or not path_value:
        return False
    if not isinstance(digest, str) or not _SHA256_PATTERN.match(digest):
        return False
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        return False
    if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
        return False
    if not isinstance(provider, str) or not provider:
        return False
    if asset_type not in RAW_PROVIDER_ASSET_TYPES:
        return False
    return True


def _read_provider_index(index_path: Path) -> ProviderIndexState:
    if not index_path.exists():
        return ProviderIndexState(state="missing")
    try:
        raw = loads_strict_json(index_path.read_text(encoding="utf-8"), label="Provider index")
    except (OSError, ValueError) as exc:
        return ProviderIndexState(state="corrupt", error=f"index JSON is unreadable ({type(exc).__name__})")
    if not isinstance(raw, dict):
        return ProviderIndexState(state="corrupt", error="index root is not an object")
    raw_entries = raw.get("entries")
    if not isinstance(raw_entries, list):
        return ProviderIndexState(state="corrupt", error="index entries is not a list")
    entries: list[dict[str, Any]] = []
    for item in raw_entries:
        if not isinstance(item, dict) or not _entry_structurally_valid(item):
            return ProviderIndexState(
                state="corrupt", error="index contains a malformed entry"
            )
        entries.append(dict(item))
    repair_log = raw.get("repair_log")
    if not isinstance(repair_log, list):
        repair_log = []
    recovery = raw.get("recovery") if isinstance(raw.get("recovery"), dict) else None
    return ProviderIndexState(
        state="ok",
        entries=entries,
        repair_log=[item for item in repair_log if isinstance(item, dict)],
        recovery=recovery,
    )


def _write_index(
    index_path: Path,
    entries: list[dict[str, Any]],
    *,
    repair_log: list[dict[str, Any]] | None = None,
    recovery: dict[str, Any] | None = None,
) -> None:
    sorted_entries = sorted((dict(entry) for entry in entries), key=_entry_sort_key)
    index: dict[str, Any] = {
        "index_version": PROVIDER_INDEX_VERSION,
        "document_dir": ".",
        "note": "Immutable archive of raw provider responses; entries are registered per archived file.",
        "entries": sorted_entries,
    }
    if repair_log:
        index["repair_log"] = list(repair_log)
    if recovery:
        index["recovery"] = dict(recovery)
    atomic_write(
        index_path,
        (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )


def _update_provider_index(
    index_path: Path,
    entries: list[dict[str, Any]],
    entry: dict[str, Any],
    *,
    repair_log: list[dict[str, Any]] | None = None,
) -> list[str]:
    merged = [item for item in entries if item.get("asset_id") != entry["asset_id"]]
    merged.append(dict(entry))
    try:
        _write_index(index_path, merged, repair_log=repair_log)
    except OSError:
        return [
            f"Provider raw payload was archived but the index could not be updated: {index_path.name}"
        ]
    return []


def _ensure_within_root(root: Path, target: Path) -> None:
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ProviderEvidenceError("Provider archive path escapes the document directory") from exc


def _path_is_plain_file(root: Path, target: Path) -> bool:
    resolved_root = root.resolve()
    try:
        relative = target.resolve(strict=True).relative_to(resolved_root)
    except (OSError, ValueError):
        return False
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return False
    return target.is_file()


def _resolve_asset_path(
    root: Path, path_value: str
) -> tuple[Path | None, str | None]:
    if not path_value:
        return None, "asset path is empty"
    relative = Path(path_value)
    if relative.is_absolute() or ".." in relative.parts:
        return None, "asset path escapes the document directory"
    try:
        root_resolved = root.resolve()
    except OSError:
        return None, "document directory cannot be resolved"
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return None, "asset path contains a symbolic link or escapes the document directory"
    try:
        resolved = (root / relative).resolve(strict=False)
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return None, "asset path resolves outside the document directory"
    return root / relative, None


def _list_provider_files(root: Path) -> list[str]:
    archive_root = root / PROVIDER_ARCHIVE_DIRNAME
    if not archive_root.exists():
        return []
    files: list[str] = []
    for path in sorted(archive_root.rglob("*")):
        if not path.is_file():
            continue
        if path.name == PROVIDER_INDEX_FILENAME and path.parent == archive_root:
            continue
        files.append(path.relative_to(root).as_posix())
    return files
