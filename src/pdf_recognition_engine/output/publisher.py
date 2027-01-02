"""Atomic publication of document artifacts and their manifest."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import Settings
from ..ingestion import IngestedDocument
from ..markdown import render_markdown
from ..utils import atomic_write
from .manifest import build_manifest


def write_artifacts(
    target: Path,
    document: dict[str, Any],
    ingested: IngestedDocument,
    settings: Settings,
) -> None:
    """Write ``document.json``, ``document.md`` and ``manifest.json`` atomically."""

    public_document = {key: value for key, value in document.items() if not key.startswith("_")}
    json_bytes = (json.dumps(public_document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    markdown_bytes = render_markdown(public_document).encode("utf-8")
    atomic_write(target / "document.json", json_bytes)
    atomic_write(target / "document.md", markdown_bytes)
    manifest = build_manifest(
        public_document=public_document,
        ingested=ingested,
        settings=settings,
        json_bytes=json_bytes,
        markdown_bytes=markdown_bytes,
    )
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(target / "manifest.json", manifest_bytes)
