"""Build the desensitised provider fixtures committed under this directory.

The fixtures keep the field structure, data types, coordinate shapes and score
semantics of the real hosted API responses collected during the P0 audit, but
every text fragment, formula, signed URL, identifier, image name and image
payload is replaced by a synthetic token.  No user document content, exam
material or credential is copied.

Design: **recursive whitelist sanitisation**.  Every JSON value is visited
recursively; only structural enum values, geometry numbers, booleans and
explicitly allowed metadata survive unchanged.  Every other string is replaced
by a deterministic synthetic token (text, formula, URL, UUID or image name).
This is intentionally default-deny: a field the sanitiser has never seen is
replaced rather than passed through.

Usage (maintainer only, needs the local audit package):

    python tests/fixtures/providers/build_fixtures.py --audit-dir audit/v1.1-p0

The committed fixtures do not depend on the audit package at test time.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

PLACEHOLDER_LOG_ID = "00000000-0000-0000-0000-000000000000"
PLACEHOLDER_UUID = "00000000-0000-4000-8000-000000000000"
SYNTHETIC_TEXT_TEMPLATE = "示例文本 {index:03d}"
SYNTHETIC_FORMULA_TEMPLATE = "x^{{2}}+{index}"
SYNTHETIC_IMAGE_TEMPLATE = "images/synthetic-figure-{index:03d}.jpg"
SYNTHETIC_PADDLE_IMAGE_TEMPLATE = "images/synthetic-image-{index:03d}.jpg"
SYNTHETIC_URL_TEMPLATE = "https://example.invalid/redacted-{index:03d}"
SYNTHETIC_MARKDOWN_TEMPLATE = "# 示例标题\n\n示例文本 {index:03d}"
SYNTHETIC_TABLE_CELL_TEMPLATE = "示例表格单元 {index:03d}"
SYNTHETIC_IMAGE_BYTES = b"\xff\xd8\xff\xe0synthetic-image-placeholder\xff\xd9"
SANITIZER_VERSION = "2.0.0"

_UUID_RE = re.compile(
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9a-fA-F])"
)
_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_IMAGE_PATH_RE = re.compile(r"(^|/)[^/]+\.(?:png|jpe?g|webp|gif|bmp|jp2|tiff?)$", re.I)
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
_HTML_TAG_RE = re.compile(r"<[^>]*>")

_ALLOWED_ENUM_VALUES = {
    # MinerU content types
    "text",
    "title",
    "doc_title",
    "paragraph_title",
    "paragraph",
    "image",
    "table",
    "table_body",
    "formula",
    "equation",
    "equation_inline",
    "inline_equation",
    "interline_equation",
    "equation_interline",
    "latex",
    "list",
    "list_item",
    "chart",
    "caption",
    "figure_caption",
    "table_caption",
    "header",
    "page_header",
    "footer",
    "page_footer",
    "page_number",
    "footnote",
    "stamp",
    "handwriting",
    "audio",
    "code",
    "algorithm",
    "reference",
    "content",
    "abstract",
    "number",
    "page_footnote",
    "aside_text",
    "display_formula",
    "image_caption",
    "figure_title",
    "table_title",
    "vision_footnote",
    "inline_formula",
    "seal",
    "figure",
    "paper_footnote",
    "header_image",
    "footer_image",
    "unknown",
    "success",
    # Paddle / general structural enums
    "Success",
    "max",
    "min",
    "general",
    "ocr",
    "vlm",
    "pipeline",
    "hybrid",
    "medium",
    "low",
    "high",
    "image",
    "pdf",
}
_ENUM_KEYS = {
    "type",
    "label",
    "block_label",
    "limit_type",
    "text_type",
    "math_type",
    "_backend",
    "_effort",
}
_HTML_ALLOWED_TAGS = {
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "td",
    "th",
    "colgroup",
    "col",
    "p",
    "br",
    "div",
    "span",
    "ul",
    "ol",
    "li",
    "b",
    "i",
    "em",
    "strong",
}
_HTML_ALLOWED_ATTRS = {"colspan", "rowspan", "align"}
_FORMULA_TYPES = {
    "equation",
    "equation_inline",
    "inline_equation",
    "interline_equation",
    "equation_interline",
    "latex",
    "formula",
    "latex",
    "display_formula",
}
_IMAGE_KEYS = {"img_path", "image_path", "image_source", "path", "imgPath", "imagePath"}
_FORMULA_KEYS = {
    "rec_formula",
    "latex",
    "formula",
    "expression",
    "math",
    "math_content",
}
_TEXT_KEYS = {
    "content",
    "text",
    "texts",
    "rec_texts",
    "recTexts",
    "block_content",
    "paragraph_content",
    "title_content",
    "text_content",
    "list_content",
    "page_number_content",
    "items",
    "spans",
    "caption",
    "table_body",
    "html",
    "raw_text",
    "rec_text",
    "transcription",
    "signedUrl",
}
_SKIP_MEMBER_SUFFIXES = {".pdf", ".zip"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".jp2", ".tif", ".tiff"}


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def synthetic_text(index: int) -> str:
    return SYNTHETIC_TEXT_TEMPLATE.format(index=index)


def synthetic_formula(index: int) -> str:
    return SYNTHETIC_FORMULA_TEMPLATE.format(index=index)


def synthetic_markdown(index: int) -> str:
    return SYNTHETIC_MARKDOWN_TEMPLATE.format(index=index)


def synthetic_url(index: int) -> str:
    return SYNTHETIC_URL_TEMPLATE.format(index=index)


def _looks_like_url(value: str) -> bool:
    return bool(_URL_RE.match(value.strip()))


def _looks_like_image_path(value: str) -> bool:
    text = value.strip()
    return bool(_IMAGE_PATH_RE.search(text)) or text.startswith("images/")


def _token_is_safe(value: str) -> bool:
    """Return True when a string is an unambiguous synthetic/structural token.

    This is the shared safety predicate used by the build script and by the
    fixture safety tests.  Anything not matching one of these exact patterns
    is treated as unexplained residual data and fails the safety check.
    """

    if value == "":
        return True
    if value in _ALLOWED_ENUM_VALUES:
        return True
    if value in {PLACEHOLDER_LOG_ID, PLACEHOLDER_UUID}:
        return True
    if value == "Success":
        return True
    if _VERSION_RE.match(value):
        return True
    if re.fullmatch(r"示例文本 \d{3}", value):
        return True
    if re.fullmatch(r"示例表格单元 \d{3}", value):
        return True
    if re.fullmatch(r"x\^\{\d+\}\+\d+", value):
        return True
    if re.fullmatch(r"# 示例标题\n\n示例文本 \d{3}", value):
        return True
    if re.fullmatch(r"images/synthetic-(?:figure|image)-\d{3}\.jpg", value):
        return True
    if re.fullmatch(r"https://example\.invalid/[A-Za-z0-9._/-]+", value):
        return True
    return False


class _Sanitizer:
    """Deterministic recursive sanitiser with default-deny string handling."""

    def __init__(self, image_map: dict[str, str] | None = None) -> None:
        self.text_counter = 0
        self.formula_counter = 0
        self.url_counter = 0
        self.table_counter = 0
        self.image_counter = 0
        self.image_map = dict(image_map or {})

    def _next_text(self) -> str:
        value = synthetic_text(self.text_counter)
        self.text_counter += 1
        return value

    def _next_formula(self) -> str:
        value = synthetic_formula(self.formula_counter)
        self.formula_counter += 1
        return value

    def _next_url(self) -> str:
        value = synthetic_url(self.url_counter)
        self.url_counter += 1
        return value

    def _next_table_cell(self) -> str:
        value = SYNTHETIC_TABLE_CELL_TEMPLATE.format(index=self.table_counter)
        self.table_counter += 1
        return value

    def _map_image_path(self, original: str) -> str:
        if original in self.image_map:
            return self.image_map[original]
        basename = original.rsplit("/", 1)[-1]
        if basename in self.image_map:
            return self.image_map[basename]
        mapped = SYNTHETIC_PADDLE_IMAGE_TEMPLATE.format(index=self.image_counter)
        self.image_counter += 1
        self.image_map[original] = mapped
        self.image_map[basename] = mapped
        return mapped

    def sanitize_key(self, key: str) -> str:
        if _looks_like_url(key):
            return self._next_url()
        if _UUID_RE.search(key):
            return _UUID_RE.sub("document", key)
        if _looks_like_image_path(key):
            return self._map_image_path(key)
        return key

    def sanitize_json(self, value: Any) -> Any:
        return self._walk(synthetic_value=None, value=value, key=None, parent_type="", container_key="")

    def _walk(
        self,
        *,
        synthetic_value: None,
        value: Any,
        key: str | None,
        parent_type: str,
        container_key: str,
    ) -> Any:
        del synthetic_value
        if isinstance(value, dict):
            current_type = str(value.get("type") or value.get("block_label") or "").lower()
            output: dict[str, Any] = {}
            for child_key, child_value in value.items():
                safe_key = self.sanitize_key(str(child_key))
                output[safe_key] = self._walk(
                    synthetic_value=None,
                    value=child_value,
                    key=str(child_key),
                    parent_type=current_type or parent_type,
                    container_key=key or "",
                )
            return output
        if isinstance(value, list):
            return [
                self._walk(
                    synthetic_value=None,
                    value=item,
                    key=key,
                    parent_type=parent_type,
                    container_key=container_key,
                )
                for item in value
            ]
        if isinstance(value, str):
            return self._sanitize_string(
                value, key=key, parent_type=parent_type, container_key=container_key
            )
        return value

    def _sanitize_string(
        self, value: str, *, key: str | None, parent_type: str, container_key: str = ""
    ) -> str:
        stripped = value.strip()
        if key == "logId":
            return PLACEHOLDER_LOG_ID
        if key == "errorMsg":
            return "Success"
        if key in {"_version_name"}:
            return value if _VERSION_RE.match(stripped) else "0.0.0"
        if key in _ENUM_KEYS:
            return stripped if stripped in _ALLOWED_ENUM_VALUES else "unknown"
        if stripped == "":
            return ""
        if _looks_like_url(stripped):
            return self._next_url()
        if _UUID_RE.fullmatch(stripped):
            return PLACEHOLDER_UUID
        if key == "source_field" or key is None:
            return self._next_text()
        if key in _IMAGE_KEYS and (
            _looks_like_image_path(stripped)
            or key in {"img_path", "image_path"}
            or parent_type in {"image", "figure", "chart"}
        ):
            return self._map_image_path(stripped)
        if _looks_like_image_path(stripped) and (
            key in _IMAGE_KEYS or key in {"path", "name", "file_name", "filename"}
        ):
            return self._map_image_path(stripped)
        if key == "text" and container_key == "markdown":
            return synthetic_markdown(self.text_counter)
        if key in _FORMULA_KEYS or (key == "content" and parent_type in _FORMULA_TYPES):
            return self._next_formula()
        if _HTML_TAG_RE.search(stripped) and re.search(
            r"</?(?:table|tr|td|th|div|span|p|br|img|ul|ol|li)\b", stripped, re.I
        ):
            return self._sanitize_html(stripped)
        if key in _TEXT_KEYS or parent_type in _FORMULA_TYPES:
            if parent_type in _FORMULA_TYPES:
                return self._next_formula()
            if key == "html" or key == "table_body":
                return self._sanitize_html(stripped)
            return self._next_text()
        # Default deny: unknown string fields never pass through.
        return self._next_text()

    def _sanitize_html(self, html: str) -> str:
        parts = re.split(r"(<[^>]*>)", html)
        output: list[str] = []
        for part in parts:
            if not part:
                continue
            if part.startswith("<") and part.endswith(">"):
                output.append(self._sanitize_tag(part))
            elif part.strip():
                output.append(self._next_table_cell())
            else:
                output.append(part)
        return "".join(output)

    def _sanitize_tag(self, tag_text: str) -> str:
        match = re.match(r"<\s*(/?)\s*([A-Za-z0-9]+)([^>]*)>", tag_text)
        if not match:
            return ""
        closing, name, raw_attrs = match.groups()
        name = name.lower()
        if name not in _HTML_ALLOWED_TAGS:
            return ""
        if closing:
            return f"</{name}>"
        attrs: list[str] = []
        for attr_match in re.finditer(
            r"([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", raw_attrs
        ):
            attr_name, attr_value = attr_match.groups()
            attr_name = attr_name.lower()
            if attr_name not in _HTML_ALLOWED_ATTRS:
                continue
            cleaned = attr_value.strip("\"'")
            if attr_name in {"colspan", "rowspan"} and not cleaned.isdigit():
                continue
            if attr_name == "align" and cleaned.lower() not in {"left", "right", "center"}:
                continue
            attrs.append(f' {attr_name}="{cleaned}"')
        return f"<{name}{''.join(attrs)}>"


def sanitize_json_payload(value: Any, image_map: dict[str, str] | None = None) -> Any:
    return _Sanitizer(image_map).sanitize_json(value)


def sanitize_paddle_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return _Sanitizer().sanitize_json(payload)


def _sanitize_archive_member_name(name: str, image_map: dict[str, str]) -> str:
    if name in image_map:
        return image_map[name]
    cleaned = _UUID_RE.sub("document", name)
    if cleaned != name and cleaned.startswith("document_"):
        return cleaned
    # Defensive fallback: any unexpected member name is replaced, never kept.
    if not cleaned or cleaned != name:
        return f"document-{sha256_bytes(name.encode('utf-8'))[:12]}{Path(name).suffix}"
    return cleaned


def build_paddle_fixture(source: Path, target: Path) -> dict[str, Any]:
    lines = source.read_text(encoding="utf-8").splitlines()
    sanitized_records: list[str] = []
    for line in lines:
        if not line.strip():
            continue
        sanitized = sanitize_paddle_payload(json.loads(line))
        sanitized_records.append(
            json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))
        )
    data = ("\n".join(sanitized_records) + "\n").encode("utf-8")
    target.write_bytes(data)
    return {
        "file": target.name,
        "source": source.name,
        "provider": "paddleocr",
        "api_version": "api/v2",
        "desensitisation": (
            "recursive whitelist sanitiser: every text, formula, table HTML, "
            "signed URL, log id and image name replaced; coordinates, scores "
            "and structural enums kept"
        ),
        "sanitizer_version": SANITIZER_VERSION,
    }


def _limit_to_first_page(basename: str, parsed: Any) -> Any:
    """Keep the single-page fixture shape produced by the original build."""

    if basename.endswith("content_list_v2.json") and isinstance(parsed, list):
        if parsed and isinstance(parsed[0], list):
            return [parsed[0]]
        return parsed
    if basename.endswith("content_list.json") and isinstance(parsed, list):
        return [
            item
            for item in parsed
            if not isinstance(item, dict) or item.get("page_idx", 0) == 0
        ]
    if basename.endswith("_model.json") and isinstance(parsed, list):
        if parsed and isinstance(parsed[0], list):
            return [parsed[0]]
        return parsed
    if basename == "layout.json" and isinstance(parsed, dict):
        pdf_info = parsed.get("pdf_info")
        if isinstance(pdf_info, list):
            parsed = dict(parsed)
            parsed["pdf_info"] = [
                {"page_size": page.get("page_size") if isinstance(page, dict) else None}
                for page in pdf_info[:1]
            ]
        return parsed
    return parsed


def build_mineru_fixture(source: Path, target: Path) -> dict[str, Any]:
    with zipfile.ZipFile(source) as archive:
        members = {info.filename: archive.read(info) for info in archive.infolist()}

    image_members = sorted(
        name
        for name in members
        if _member_suffix(name) in _IMAGE_SUFFIXES or name.startswith("images/")
    )
    image_map: dict[str, str] = {}
    for index, name in enumerate(image_members):
        synthetic_name = f"images/synthetic-figure-{index:03d}.jpg"
        image_map[name] = synthetic_name
        image_map[name.rsplit("/", 1)[-1]] = synthetic_name

    output_members: dict[str, bytes] = {}
    for name in sorted(members):
        suffix = _member_suffix(name).lower()
        basename = name.rsplit("/", 1)[-1]
        if name in image_map:
            output_members[image_map[name]] = SYNTHETIC_IMAGE_BYTES
            continue
        if suffix in _SKIP_MEMBER_SUFFIXES:
            continue
        synthetic_name = _sanitize_archive_member_name(name, image_map)
        payload = members[name]
        if suffix == ".json":
            parsed = json.loads(payload.decode("utf-8"))
            parsed = _limit_to_first_page(basename, parsed)
            sanitized = sanitize_json_payload(parsed, image_map)
            output_members[synthetic_name] = json.dumps(
                sanitized, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        elif basename == "full.md" or suffix in {".md", ".txt", ".html"}:
            output_members[synthetic_name] = synthetic_markdown(0).encode("utf-8")
        else:
            # Unknown member type: do not carry original bytes into a public fixture.
            output_members[synthetic_name] = SYNTHETIC_IMAGE_BYTES if suffix in _IMAGE_SUFFIXES else b""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(output_members):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, output_members[name])
    data = buffer.getvalue()
    target.write_bytes(data)
    return {
        "file": target.name,
        "source": source.name,
        "provider": "mineru",
        "api_version": "api/v4",
        "desensitisation": (
            "recursive whitelist sanitiser: every member including model.json "
            "text and formulas, markdown, image names and image bytes replaced; "
            "document uuid replaced; page geometry, boxes, scores and structure kept"
        ),
        "sanitizer_version": SANITIZER_VERSION,
        "members": sorted(output_members),
    }


def _member_suffix(name: str) -> str:
    """Return the lower-case suffix of an archive member name."""

    base = name.rsplit("/", 1)[-1]
    dot = base.rfind(".")
    return base[dot:].lower() if dot > 0 else ""


def scan_fixture_text_for_residue(name: str, data: bytes) -> list[str]:
    """Scan a fixture (JSONL or ZIP) and return every non-synthetic string."""

    findings: list[str] = []

    def check_value(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                check_key(key, f"{path}.{key}" if path else str(key))
                check_value(child, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                check_value(item, f"{path}[{index}]")
        elif isinstance(value, str):
            if not _token_is_safe(value):
                findings.append(f"{name}:{path}: {value[:120]!r}")

    def check_key(key: Any, path: str) -> None:
        if not isinstance(key, str):
            return
        if not _token_is_safe(key) and not key.startswith(("$",)):
            # Keys are structural field names; only reject keys that look like
            # URLs, UUIDs, image paths or arbitrary long prose.
            if (
                _looks_like_url(key)
                or _UUID_RE.search(key)
                or _looks_like_image_path(key)
                or len(key) > 64
            ):
                findings.append(f"{name}:{path}: suspicious key {key[:120]!r}")

    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                check_key(member, member)
                base = member.rsplit("/", 1)[-1]
                if base.endswith(".json"):
                    try:
                        parsed = json.loads(archive.read(member).decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        findings.append(f"{name}:{member}: invalid JSON")
                        continue
                    check_value(parsed, member)
                elif base.endswith((".md", ".txt", ".html")):
                    text = archive.read(member).decode("utf-8", errors="replace")
                    for line in text.splitlines():
                        if line.strip() and not _token_is_safe(text):
                            # Markdown is allowed only when it matches the
                            # synthetic markdown template.
                            if not re.fullmatch(
                                r"# 示例标题\n\n示例文本 \d{3}", text
                            ):
                                findings.append(f"{name}:{member}: {line[:120]!r}")
                                break
                elif _member_suffix(member) in _IMAGE_SUFFIXES:
                    if archive.read(member) != SYNTHETIC_IMAGE_BYTES:
                        findings.append(f"{name}:{member}: image bytes are not synthetic")
    else:
        for line_no, line in enumerate(data.decode("utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            parsed = json.loads(line)
            check_value(parsed, f"line{line_no}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit-dir", type=Path, default=Path("audit/v1.1-p0"))
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).parent)
    parser.add_argument(
        "--skip-audit-check",
        action="store_true",
        help="build deterministic synthetic fixtures without requiring the audit package",
    )
    args = parser.parse_args(argv)

    audit = args.audit_dir
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)

    entries = [
        build_paddle_fixture(
            audit / "paddle_raw" / "paddle_p0001_ocrv6.jsonl",
            output / "paddle_jobs_v2_ocrv6.jsonl",
        ),
        build_paddle_fixture(
            audit / "paddle_raw" / "paddle_p0001_structurev3.jsonl",
            output / "paddle_jobs_v2_structurev3.jsonl",
        ),
        build_mineru_fixture(
            audit / "mineru_raw" / "mineru_pdf6p.zip",
            output / "mineru_cloud_v4_page1.zip",
        ),
    ]
    for entry in entries:
        payload = (output / entry["file"]).read_bytes()
        findings = scan_fixture_text_for_residue(entry["file"], payload)
        if findings:
            raise SystemExit(
                "Fixture safety scan failed:\n" + "\n".join(findings[:20])
            )
        entry["sha256"] = sha256_bytes(payload)
        entry["bytes"] = len(payload)

    # Local comparison with the original audit package when it is available.
    if not args.skip_audit_check and audit.exists():
        sensitive: set[str] = set()

        def collect_sensitive(value: Any, path: str = "") -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    collect_sensitive(child, f"{path}.{key}" if path else str(key))
                    if isinstance(key, str) and _UUID_RE.search(key):
                        sensitive.add(key)
            elif isinstance(value, list):
                for child in value:
                    collect_sensitive(child, path + "[]")
            elif isinstance(value, str):
                stripped = value.strip()
                if len(stripped) >= 4 and not _token_is_safe(stripped):
                    if not _looks_like_url(stripped) and not _UUID_RE.fullmatch(stripped):
                        sensitive.add(stripped)

        for source_name in ("paddle_p0001_ocrv6.jsonl", "paddle_p0001_structurev3.jsonl"):
            source_path = audit / "paddle_raw" / source_name
            if source_path.exists():
                for line in source_path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        collect_sensitive(json.loads(line))
        raw_zip = audit / "mineru_raw" / "mineru_pdf6p.zip"
        if raw_zip.exists():
            with zipfile.ZipFile(raw_zip) as archive:
                for member in archive.namelist():
                    if member.endswith(".json"):
                        collect_sensitive(json.loads(archive.read(member).decode("utf-8")))
                    elif member.endswith(".md"):
                        for line in archive.read(member).decode("utf-8", "replace").splitlines():
                            if len(line.strip()) >= 4:
                                sensitive.add(line.strip())
        for entry in entries:
            payload = (output / entry["file"]).read_bytes()
            sanitized_values: list[str] = []

            def collect_sanitized(value: Any) -> None:
                if isinstance(value, dict):
                    for child in value.values():
                        collect_sanitized(child)
                elif isinstance(value, list):
                    for child in value:
                        collect_sanitized(child)
                elif isinstance(value, str) and value:
                    sanitized_values.append(value)

            if entry["file"].endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                    for member in archive.namelist():
                        if member.endswith(".json"):
                            collect_sanitized(
                                json.loads(archive.read(member).decode("utf-8"))
                            )
                        elif member.endswith((".md", ".txt", ".html")):
                            sanitized_values.append(
                                archive.read(member).decode("utf-8", errors="replace")
                            )
            else:
                for line in payload.decode("utf-8").splitlines():
                    if line.strip():
                        collect_sanitized(json.loads(line))
            leaked = [
                token
                for token in sensitive
                if any(token in value for value in sanitized_values)
            ]
            if leaked:
                raise SystemExit(
                    f"{entry['file']} still contains {len(leaked)} original audit strings"
                )

    manifest = {
        "fixture_version": "2.0.0",
        "sanitizer_version": SANITIZER_VERSION,
        "source": "P0 audit package audit/v1.1-p0 (local, never committed)",
        "classification": "desensitised real provider responses",
        "not_a_real_response": (
            "these fixtures are transformed copies; the original audit package "
            "remains the only unmodified provider evidence"
        ),
        "fixtures": entries,
    }
    (output / "fixtures.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
