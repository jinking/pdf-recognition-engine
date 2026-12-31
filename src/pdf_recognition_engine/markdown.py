"""Deterministic Markdown rendering from normalized Document JSON."""

from __future__ import annotations

import html
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote


def render_markdown(document: dict[str, Any], include_page_breaks: bool = True) -> str:
    sections: list[str] = []
    for page in document.get("pages", []):
        if include_page_breaks:
            sections.append(f"<!-- page: {page['page_number']} -->")
        for block in sorted(page.get("blocks", []), key=lambda item: item.get("reading_order", 0)):
            rendered = _render_block(block)
            if rendered:
                sections.append(rendered)
    return "\n\n".join(sections).rstrip() + "\n"


def _render_block(block: dict[str, Any]) -> str:
    block_type = block.get("type", "unknown")
    text = (block.get("text") or "").strip()
    if block_type == "table":
        return _render_table(block.get("table", {}))
    if block_type == "heading":
        level = min(6, max(1, int(block.get("heading_level", 2))))
        return f"{'#' * level} {_escape_markdown(text)}" if text else ""
    if block_type == "formula":
        formula = block.get("formula", {}) or {}
        latex = formula.get("latex")
        raw_text = formula.get("raw_text") or text
        if latex:
            return f"$${_escape_markdown(str(latex))}$$"
        if raw_text:
            return f"> [公式未可靠转换] {_escape_markdown(raw_text)}"
        return "> [公式未可靠识别]"
    if block_type == "list":
        return _escape_markdown(text)
    if block_type == "figure":
        asset_id = block.get("asset_id")
        safe_asset = _safe_asset_path(asset_id)
        if safe_asset:
            return f"![{_escape_markdown(text or 'figure')}]({safe_asset})"
        return f"> [图片区域] {_escape_markdown(text)}" if text else "> [图片区域]"
    if block_type in {"header", "footer", "footnote", "caption", "stamp", "handwriting", "unknown"}:
        if not text:
            return ""
        return _escape_markdown(text)
    return _escape_markdown(text)


def _render_table(table: dict[str, Any]) -> str:
    row_count = int(table.get("row_count", 0) or 0)
    column_count = int(table.get("column_count", 0) or 0)
    if not row_count or not column_count:
        return ""
    values = [["" for _ in range(column_count)] for _ in range(row_count)]
    for cell in table.get("cells", []):
        row = int(cell.get("row_index", -1))
        column = int(cell.get("column_index", -1))
        if 0 <= row < row_count and 0 <= column < column_count:
            values[row][column] = (
                _escape_markdown(str(cell.get("text", "")))
                .replace("|", "\\|")
                .replace("\n", "<br>")
            )
    lines = ["| " + " | ".join(values[0]) + " |", "| " + " | ".join("---" for _ in range(column_count)) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in values[1:])
    return "\n".join(lines)


def _escape_markdown(value: str) -> str:
    escaped = html.escape(value, quote=False)
    return escaped.replace("[", "&#91;").replace("]", "&#93;").replace("`", "&#96;")


def _safe_asset_path(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\n" in value or "\r" in value:
        return None
    return quote(value, safe="/._-")
