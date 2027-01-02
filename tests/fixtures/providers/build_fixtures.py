"""Build the desensitised provider fixtures committed under this directory.

The fixtures keep the field structure, data types, coordinate shapes and score
semantics of the real hosted API responses collected during the P0 audit, but
every text fragment, formula, signed URL, identifier, image name and image
payload is replaced by a synthetic token.  No user document content, exam
material or credential is copied.

Design: **recursive whitelist sanitisation**.  Every JSON value is visited
recursively; only whitelisted structural keys, structural enum values in enum
fields, geometry numbers, whitelisted booleans/nulls and explicitly allowed
metadata survive unchanged.  Every other string is replaced by a deterministic
synthetic token (text, formula, URL, UUID or image name).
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
import math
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
SANITIZER_VERSION = "5.0.0"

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
# Structural keys that may pass through the sanitiser unchanged.  Any other
# key is treated as untrusted data: it is replaced by a synthetic key name
# instead of being copied into a public fixture.
_KNOWN_KEYS = {
    "_backend",
    "_effort",
    "_ocr_enable",
    "_version_name",
    "angle",
    "bbox",
    "block_bbox",
    "block_content",
    "block_id",
    "block_label",
    "block_order",
    "blocks",
    "box_thresh",
    "boxes",
    "cls_id",
    "content",
    "coordinate",
    "dataInfo",
    "discarded_blocks",
    "dt_polys",
    "errorCode",
    "errorMsg",
    "format_block_content",
    "formula_region_id",
    "formula_res_list",
    "height",
    "image_caption",
    "image_footnote",
    "image_path",
    "image_source",
    "images",
    "img_path",
    "index",
    "inputImage",
    "isEnd",
    "isStart",
    "label",
    "latex",
    "layoutParsingResults",
    "layout_det_res",
    "layout_order_res",
    "level",
    "limit_side_len",
    "limit_type",
    "lines",
    "logId",
    "markdown",
    "markdown_ignore_labels",
    "math_content",
    "math_type",
    "max_side_limit",
    "merge_prev",
    "model_settings",
    "ocrImage",
    "ocrResults",
    "outputImages",
    "overall_ocr_res",
    "page_count",
    "page_idx",
    "page_number_content",
    "page_size",
    "para_blocks",
    "paragraph_content",
    "parsing_res_list",
    "path",
    "pdf_info",
    "preproc_blocks",
    "preprocessedImages",
    "prunedResult",
    "rec_boxes",
    "rec_formula",
    "rec_polys",
    "rec_scores",
    "rec_texts",
    "region_det_res",
    "result",
    "return_word_box",
    "score",
    "spans",
    "text",
    "text_det_params",
    "text_format",
    "text_level",
    "text_rec_score_thresh",
    "text_type",
    "textline_orientation_angles",
    "thresh",
    "title_content",
    "type",
    "unclip_ratio",
    "use_chart_recognition",
    "use_doc_preprocessor",
    "use_formula_recognition",
    "use_region_detection",
    "use_seal_recognition",
    "use_table_recognition",
    "use_textline_orientation",
    "width",
}
# Numeric values are kept only under these structural geometry/score keys.
# Numbers under any other key (e.g. an unknown field such as identity_number)
# are replaced by zero by the sanitiser and flagged by the residue scanner.
_NUMBER_KEYS = {
    "angle",
    "bbox",
    "block_bbox",
    "block_id",
    "block_order",
    "box_thresh",
    "cls_id",
    "coordinate",
    "dt_polys",
    "errorCode",
    "formula_region_id",
    "height",
    "index",
    "level",
    "limit_side_len",
    "max_side_limit",
    "page_idx",
    "page_size",
    "rec_boxes",
    "rec_polys",
    "rec_scores",
    "score",
    "text_level",
    "text_rec_score_thresh",
    "textline_orientation_angles",
    "thresh",
    "unclip_ratio",
    "width",
}
# Booleans are kept only under these structural flag fields.  Booleans and
# nulls under any other key are dropped by the sanitiser and flagged by the
# residue scanner, so an unknown field cannot leak a sensitive flag or a
# nullable personal identifier through its value.
_BOOL_KEYS = {
    "_ocr_enable",
    "format_block_content",
    "isEnd",
    "isStart",
    "merge_prev",
    "return_word_box",
    "use_chart_recognition",
    "use_doc_preprocessor",
    "use_formula_recognition",
    "use_region_detection",
    "use_seal_recognition",
    "use_table_recognition",
    "use_textline_orientation",
}
_NULL_KEYS = {
    "block_order",
    "content",
    "page_count",
}
_REDACTED_KEY_RE = re.compile(r"^redacted_key_\d{3,}$")
_CANONICAL_DOCUMENT_MEMBERS = {
    "document_model.json",
    "document_content_list.json",
    "document_content_list_v2.json",
}
_SAFE_MEMBER_NAME_RE = re.compile(
    r"^(?:full\.md|layout\.json|"
    r"document_model\.json|document_content_list(?:_v2)?\.json|"
    r"member-[0-9a-f]{12}(?:\.[a-z0-9]{1,8})?|"
    r"images/synthetic-(?:figure|image)-\d{3}\.(?:jpg|png))$"
)


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


# ---------------------------------------------------------------------------
# Strict JSON parsing
# ---------------------------------------------------------------------------
class DuplicateJsonKeyError(ValueError):
    """Raised when a JSON object contains the same key more than once."""

    def __init__(self, key: str) -> None:
        super().__init__(f"duplicate JSON object key {key!r}")
        self.key = key


class NonFiniteJsonNumberError(ValueError):
    """Raised for JSON numeric tokens that are non-finite or not standard JSON."""


class _AnnotatedObject(dict):
    def __init__(self) -> None:
        super().__init__()
        self.duplicate_keys: list[str] = []


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: set[str] = set()
    for key, _value in pairs:
        if key in seen:
            # Reject before returning an object: the duplicate key must never
            # be silently resolved by last-wins overwriting.
            raise DuplicateJsonKeyError(key)
        seen.add(key)
    return dict(pairs)


def _annotated_object_pairs(pairs: list[tuple[str, Any]]) -> _AnnotatedObject:
    obj = _AnnotatedObject()
    for key, value in pairs:
        if key in obj:
            obj.duplicate_keys.append(key)
        else:
            obj[key] = value
    return obj


def _find_duplicate_path(node: Any, prefix: str = "") -> str | None:
    if isinstance(node, _AnnotatedObject):
        if node.duplicate_keys:
            key = node.duplicate_keys[0]
            return f"{prefix}.{key}" if prefix else str(key)
        for key, child in node.items():
            path = _find_duplicate_path(child, f"{prefix}.{key}" if prefix else str(key))
            if path:
                return path
    elif isinstance(node, list):
        for index, item in enumerate(node):
            path = _find_duplicate_path(item, f"{prefix}[{index}]")
            if path:
                return path
    return None


def _locate_duplicate_path(text: str) -> str | None:
    try:
        annotated = json.loads(text, object_pairs_hook=_annotated_object_pairs)
    except (TypeError, ValueError):
        return None
    return _find_duplicate_path(annotated)


def _reject_non_standard_constant(token: str) -> Any:
    raise NonFiniteJsonNumberError(f"non-standard JSON constant {token!r}")


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise NonFiniteJsonNumberError(f"numeric literal {token[:40]!r} is not finite")
    return value


def _parse_finite_int(token: str) -> int:
    value = int(token)
    try:
        finite = math.isfinite(float(value))
    except OverflowError:
        finite = False
    if not finite:
        raise NonFiniteJsonNumberError(f"integer literal {token[:40]!r} exceeds the finite float range")
    return value


def parse_json_strict(text: str, *, source: str) -> Any:
    """Parse JSON, rejecting duplicate keys and non-finite numbers.

    Duplicate keys are rejected inside ``object_pairs_hook`` before an object
    is returned, so a later value can never hide an earlier one.  NaN,
    Infinity, -Infinity and numeric literals that overflow to infinity are
    rejected as well.
    """

    try:
        return json.loads(
            text,
            object_pairs_hook=_strict_object_pairs,
            parse_constant=_reject_non_standard_constant,
            parse_float=_parse_finite_float,
            parse_int=_parse_finite_int,
        )
    except DuplicateJsonKeyError as exc:
        path = _locate_duplicate_path(text)
        suffix = f" at {path}" if path else ""
        raise ValueError(
            f"{source}: duplicate JSON object key {exc.key!r}{suffix}"
        ) from None
    except NonFiniteJsonNumberError as exc:
        raise ValueError(f"{source}: non-finite JSON number ({exc})") from None


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        try:
            return math.isfinite(float(value))
        except OverflowError:
            return False
    if isinstance(value, float):
        return math.isfinite(value)
    return False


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


def _token_is_safe(value: str, *, key: str | None = None) -> bool:
    """Return True when a string is a safe synthetic/structural token.

    This is the shared safety predicate used by the build script and by the
    fixture safety tests.  Enum words (``text``, ``image``, ``table`` ...) are
    only accepted under an explicit enum field; they are never accepted as
    arbitrary OCR text.  Anything not matching one of these exact patterns is
    treated as unexplained residual data and fails the safety check.
    """

    if value == "":
        return True
    if key in _ENUM_KEYS and value in _ALLOWED_ENUM_VALUES:
        return True
    if key == "logId" and value == PLACEHOLDER_LOG_ID:
        return True
    if value == PLACEHOLDER_UUID:
        return True
    if key == "errorMsg" and value == "Success":
        return True
    if key == "_version_name" and _VERSION_RE.match(value):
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


def _key_is_safe(key: str) -> bool:
    """Return True when a JSON object key is structural or synthetic."""

    if key in _KNOWN_KEYS:
        return True
    if _REDACTED_KEY_RE.fullmatch(key):
        return True
    if re.fullmatch(r"https://example\.invalid/[A-Za-z0-9._/-]+", key):
        return True
    if re.fullmatch(r"images/synthetic-(?:figure|image)-\d{3}\.jpg", key):
        return True
    return False


def _archive_member_name_is_safe(name: str) -> bool:
    """Return True only for canonical or explicitly synthetic ZIP member names."""

    if not name or "\\" in name or "\x00" in name:
        return False
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        return False
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return bool(_SAFE_MEMBER_NAME_RE.fullmatch(name))


_DROP = object()


class _Sanitizer:
    """Deterministic recursive sanitiser with default-deny handling.

    Unknown keys are renamed, unknown strings become synthetic tokens, unknown
    numbers become zero, and booleans/nulls outside their explicit whitelists
    are dropped from objects and arrays.
    """

    def __init__(self, image_map: dict[str, str] | None = None) -> None:
        self.text_counter = 0
        self.formula_counter = 0
        self.url_counter = 0
        self.table_counter = 0
        self.image_counter = 0
        self.image_map = dict(image_map or {})
        self.key_counter = 0
        self.key_map: dict[str, str] = {}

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
        if key in _KNOWN_KEYS:
            return key
        if _looks_like_url(key):
            return self._next_url()
        if _looks_like_image_path(key):
            return self._map_image_path(key)
        mapped = self.key_map.get(key)
        if mapped is None:
            mapped = f"redacted_key_{self.key_counter:03d}"
            self.key_counter += 1
            self.key_map[key] = mapped
        return mapped

    def sanitize_json(self, value: Any) -> Any:
        sanitized = self._walk(
            synthetic_value=None, value=value, key=None, parent_type="", container_key=""
        )
        return None if sanitized is _DROP else sanitized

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
                child_name = str(child_key)
                if isinstance(child_value, bool) and child_name not in _BOOL_KEYS:
                    continue
                if child_value is None and child_name not in _NULL_KEYS:
                    continue
                safe_key = self.sanitize_key(child_name)
                sanitized = self._walk(
                    synthetic_value=None,
                    value=child_value,
                    key=child_name,
                    parent_type=current_type or parent_type,
                    container_key=key or "",
                )
                if sanitized is _DROP:
                    continue
                output[safe_key] = sanitized
            return output
        if isinstance(value, list):
            output_items: list[Any] = []
            for item in value:
                if isinstance(item, bool) and key not in _BOOL_KEYS:
                    continue
                if item is None and key not in _NULL_KEYS:
                    continue
                sanitized = self._walk(
                    synthetic_value=None,
                    value=item,
                    key=key,
                    parent_type=parent_type,
                    container_key=container_key,
                )
                if sanitized is _DROP:
                    continue
                output_items.append(sanitized)
            return output_items
        if isinstance(value, str):
            return self._sanitize_string(
                value, key=key, parent_type=parent_type, container_key=container_key
            )
        if value is None:
            return None if key in _NULL_KEYS else _DROP
        if isinstance(value, bool):
            return value if key in _BOOL_KEYS else _DROP
        if isinstance(value, (int, float)):
            # Non-finite numbers are never preserved, even under a whitelisted
            # geometry/score key; they are replaced by a finite placeholder.
            if not _is_finite_number(value):
                return 0.0 if isinstance(value, float) else 0
            if key in _NUMBER_KEYS:
                return value
            return 0 if isinstance(value, int) else 0.0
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


def _validate_archive_member_path(name: str) -> None:
    """Reject absolute, traversal and otherwise unsafe archive member paths."""

    if not name or "\\" in name or "\x00" in name:
        raise ValueError(f"unsafe archive member path: {name!r}")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise ValueError(f"unsafe archive member path: {name!r}")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe archive member path: {name!r}")


def _sanitize_archive_member_name(name: str, image_map: dict[str, str]) -> str:
    _validate_archive_member_path(name)
    if name in image_map:
        return image_map[name]
    if name in {"full.md", "layout.json"}:
        return name
    cleaned = _UUID_RE.sub("document", name)
    if cleaned != name and cleaned in _CANONICAL_DOCUMENT_MEMBERS:
        return cleaned
    # Default deny: any unexpected member name is replaced by a deterministic
    # synthetic name instead of being copied into a public fixture.
    suffix = _member_suffix(name)
    safe_suffix = suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else ""
    return f"member-{sha256_bytes(name.encode('utf-8'))[:12]}{safe_suffix}"


def build_paddle_fixture(source: Path, target: Path) -> dict[str, Any]:
    lines = source.read_text(encoding="utf-8").splitlines()
    sanitized_records: list[str] = []
    for line_no, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        payload = parse_json_strict(line, source=f"{source.name}:line{line_no}")
        sanitized = sanitize_paddle_payload(payload)
        sanitized_records.append(
            json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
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
        members: dict[str, bytes] = {}
        for info in archive.infolist():
            if info.filename in members:
                raise ValueError(f"duplicate archive member name: {info.filename!r}")
            members[info.filename] = archive.read(info)

    for member_name in members:
        _validate_archive_member_path(member_name)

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
            try:
                text_payload = payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{source.name}:{name}: JSON is not valid UTF-8") from exc
            parsed = parse_json_strict(text_payload, source=f"{source.name}:{name}")
            parsed = _limit_to_first_page(basename, parsed)
            sanitized = sanitize_json_payload(parsed, image_map)
            output_members[synthetic_name] = json.dumps(
                sanitized, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        elif basename == "full.md" or suffix in {".md", ".txt", ".html"}:
            output_members[synthetic_name] = synthetic_markdown(0).encode("utf-8")
        else:
            # Unknown member type: do not carry original bytes into a public fixture.
            output_members[synthetic_name] = SYNTHETIC_IMAGE_BYTES if suffix in _IMAGE_SUFFIXES else b""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(output_members):
            # Fresh ZipInfo objects deliberately discard every source ZIP
            # comment/extra field; only canonical deterministic metadata remains.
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
    """Scan a fixture (JSONL or ZIP) and return every non-synthetic value.

    The scanner is default-deny and mirrors the sanitiser: strings must match a
    synthetic token or a structural enum in an enum field; object keys must be
    whitelisted structural names (or synthetic); numbers are only accepted
    under structural geometry/score keys and must be finite; booleans and nulls
    are accepted only under their explicit field whitelists; duplicate JSON
    object keys and non-standard JSON numbers are rejected; ZIP member comments,
    member extra fields, the archive comment and duplicate member names are
    rejected; every ZIP member is inspected regardless of suffix.
    """

    findings: list[str] = []

    def check_value(value: Any, path: str, key: str | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                check_key(child_key, f"{path}.{child_key}" if path else str(child_key))
                check_value(child, f"{path}.{child_key}" if path else str(child_key), str(child_key))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                check_value(item, f"{path}[{index}]", key)
        elif value is None:
            if key is not None and key not in _NULL_KEYS:
                findings.append(f"{name}:{path}: null under non-whitelisted field {key!r}")
        elif isinstance(value, bool):
            if key not in _BOOL_KEYS:
                findings.append(
                    f"{name}:{path}: boolean under non-whitelisted field {key!r}"
                )
        elif isinstance(value, (int, float)):
            if not _is_finite_number(value):
                findings.append(f"{name}:{path}: non-finite numeric value")
                return
            synthetic_zero = key is not None and bool(_REDACTED_KEY_RE.fullmatch(key)) and value == 0
            if key not in _NUMBER_KEYS and not synthetic_zero:
                findings.append(
                    f"{name}:{path}: numeric value under non-whitelisted field {key!r}"
                )
        elif isinstance(value, str):
            if not _token_is_safe(value, key=key):
                findings.append(f"{name}:{path}: {value[:120]!r}")

    def check_key(key: Any, path: str) -> None:
        if not isinstance(key, str):
            findings.append(f"{name}:{path}: non-string object key")
            return
        if not _key_is_safe(key):
            findings.append(f"{name}:{path}: non-whitelisted key {key[:120]!r}")

    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            # ZIP metadata policy: no archive comment, member comment or member
            # extra field is accepted.  The fixture builder writes fresh
            # ZipInfo objects, so any metadata here is unapproved residue.
            if archive.comment:
                findings.append(f"{name}: unexpected ZIP archive comment")
            seen_members: set[str] = set()
            for info in archive.infolist():
                member = info.filename
                if member in seen_members:
                    findings.append(
                        f"{name}:{member}: duplicate archive member name"
                    )
                    continue
                seen_members.add(member)
                if info.comment:
                    findings.append(f"{name}:{member}: unexpected ZIP member comment")
                if info.extra:
                    findings.append(f"{name}:{member}: unexpected ZIP member extra field")
                if not _archive_member_name_is_safe(member):
                    findings.append(
                        f"{name}:{member}: unsafe or non-whitelisted archive member name"
                    )
                    continue
                payload = archive.read(info)
                suffix = _member_suffix(member)
                if suffix == ".json":
                    try:
                        text_payload = payload.decode("utf-8")
                    except UnicodeDecodeError:
                        findings.append(f"{name}:{member}: invalid JSON")
                        continue
                    try:
                        parsed = parse_json_strict(text_payload, source=f"{name}:{member}")
                    except ValueError as exc:
                        findings.append(str(exc))
                        continue
                    check_value(parsed, member)
                elif member == "full.md" or suffix in {".md", ".txt", ".html"}:
                    text = payload.decode("utf-8", errors="replace")
                    if text != synthetic_markdown(0):
                        findings.append(f"{name}:{member}: non-synthetic document text")
                elif member.startswith("images/") or suffix in _IMAGE_SUFFIXES:
                    if payload != SYNTHETIC_IMAGE_BYTES:
                        findings.append(f"{name}:{member}: image bytes are not synthetic")
                elif payload != b"":
                    findings.append(
                        f"{name}:{member}: unsupported member carries non-empty payload"
                    )
    else:
        for line_no, line in enumerate(data.decode("utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                parsed = parse_json_strict(line, source=f"{name}:line{line_no}")
            except ValueError as exc:
                findings.append(str(exc))
                continue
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
                if (
                    len(stripped) >= 4
                    and stripped not in _ALLOWED_ENUM_VALUES
                    and not _VERSION_RE.match(stripped)
                    and not _token_is_safe(stripped)
                ):
                    if not _looks_like_url(stripped) and not _UUID_RE.fullmatch(stripped):
                        sensitive.add(stripped)

        for source_name in ("paddle_p0001_ocrv6.jsonl", "paddle_p0001_structurev3.jsonl"):
            source_path = audit / "paddle_raw" / source_name
            if source_path.exists():
                for line_no, line in enumerate(
                    source_path.read_text(encoding="utf-8").splitlines(), start=1
                ):
                    if line.strip():
                        collect_sensitive(
                            parse_json_strict(line, source=f"{source_name}:line{line_no}")
                        )
        raw_zip = audit / "mineru_raw" / "mineru_pdf6p.zip"
        if raw_zip.exists():
            with zipfile.ZipFile(raw_zip) as archive:
                for member in archive.namelist():
                    if member.endswith(".json"):
                        collect_sensitive(
                            parse_json_strict(
                                archive.read(member).decode("utf-8"),
                                source=f"mineru_pdf6p.zip:{member}",
                            )
                        )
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
                    for info in archive.infolist():
                        member = info.filename
                        if member.endswith(".json"):
                            collect_sanitized(
                                parse_json_strict(
                                    archive.read(info).decode("utf-8"),
                                    source=f"{entry['file']}:{member}",
                                )
                            )
                        elif member.endswith((".md", ".txt", ".html")):
                            sanitized_values.append(
                                archive.read(info).decode("utf-8", errors="replace")
                            )
            else:
                for line_no, line in enumerate(payload.decode("utf-8").splitlines(), start=1):
                    if line.strip():
                        collect_sanitized(
                            parse_json_strict(line, source=f"{entry['file']}:line{line_no}")
                        )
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
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
