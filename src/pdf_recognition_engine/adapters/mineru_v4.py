"""MinerU Cloud API v4 adapter (V1.1 P1.4).

Reads the real Cloud v4 result archive: ``*_content_list_v2.json`` (per-page
arrays), ``*_content_list.json`` (flat list with ``page_idx``), ``layout.json``
(pt geometry / page size), ``*_model.json`` (0-1 boxes with undocumented
``score``) and ``full.md`` (fallback only).

Facts verified in the P0 audit:

* The archive never contained ``middle_json.json``; this adapter does not assume it.
* ``content_list*.bbox`` is normalized to a 0-1000 page grid, not pixels.  The
  raw values stay in ``provider_bbox`` (``normalized_0_1000`` / ``source_page``)
  while the internal view is ``pixel_top_left`` pixels of the rendered page.
* There is no OCR recognition or detection score.  ``score_status`` is
  ``not_provided``; ``model.json.score`` is archived as ``provider_internal_scores``
  with status ``not_verified`` and never used as ``recognition_score``.
* ``provider_stage`` is ``postprocessed_parser_output``; ``raw_text`` is ``None``.
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from collections import Counter
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any

from ..providers.base import ProviderError
from ..regions import coords
from ..regions.models import AdapterResult, PageContext, TextRegion, provider_bbox_dict
from ..utils import json_safe_value
from ..version import MINERU_CLOUD_ADAPTER_VERSION
from .markdown_blocks import markdown_blocks

_PIXEL = "pixel_top_left"
_FRAME = "source_page"
_RENDERED_FRAME = "provider_rendered_page"
_STAGE = "postprocessed_parser_output"
_API_VERSION = "api/v4"
_NORMALIZED_1000 = "normalized_0_1000"

_MAX_ENTRIES = 2000
_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_MAX_ENTRY_BYTES = 128 * 1024 * 1024
_MAX_RATIO = 100

_CONTENT_PIECE_KEYS = (
    "paragraph_content",
    "title_content",
    "text_content",
    "list_content",
    "page_number_content",
    "content",
    "items",
    "spans",
    "children",
)
_EQUATION_TYPES = {
    "equation",
    "equation_inline",
    "inline_equation",
    "interline_equation",
    "formula",
    "latex",
}
_HEADING_TYPES = {"title", "heading"}
_LIST_TYPES = {"list", "list_item"}
_TABLE_TYPES = {"table", "table_body"}
_FIGURE_TYPES = {"image", "figure", "chart"}
_CAPTION_TYPES = {"caption", "figure_caption", "table_caption"}
_HEADER_TYPES = {"header", "page_header"}
_FOOTER_TYPES = {"footer", "page_footer", "page_number"}
_MISC_TYPES = {"footnote", "stamp", "handwriting"}


class MinerUCloudV4Adapter:
    adapter_name = "mineru_cloud_v4"
    adapter_version = MINERU_CLOUD_ADAPTER_VERSION

    def __init__(self, provider_name: str = "mineru"):
        self.provider_name = provider_name

    def parse(self, raw_payload: bytes, context: PageContext) -> AdapterResult:
        parser = _MinerUV4Parser(self.provider_name, context)
        parser.parse(raw_payload)
        return parser.build_result(self.adapter_name, self.adapter_version)


class _MinerUV4Parser:
    def __init__(self, provider: str, context: PageContext) -> None:
        self.provider = provider
        self.context = context
        self.page_width_pt = context.page_width_pt
        self.page_height_pt = context.page_height_pt
        self.regions: list[TextRegion] = []
        self.blocks: list[dict[str, Any]] = []
        self.provider_texts: list[str] = []
        self.config: dict[str, Any] = {}
        self.internal_scores: dict[str, Any] = {}
        self.warnings: list[str] = []
        self.extra: dict[str, Any] = {
            "middle_json_present": False,
            "raw_ocr_text_available": False,
            "table_cell_geometry": "not_verified",
        }
        self.order = 1
        self.block_seq = 0
        self.markdown_seq = 0
        self.page_number_source = "caller_assigned"
        self.content_list_source: str | None = None
        self.geometry_conflict = False
        self.geometry = coords.assess_page_geometry(context)
        self.warnings.extend(self.geometry.warnings)
        self.extra["page_geometry"] = self.geometry.as_dict()
        self.extra["coordinate_frames"] = {
            "source_page": {
                "coordinate_system": "pdf_point",
                "page_width_pt": context.page_width_pt,
                "page_height_pt": context.page_height_pt,
                "origin": "unrotated_cropbox_top_left",
            },
            "rendered_page": {
                "coordinate_system": _PIXEL,
                "pixel_width": context.pixel_width,
                "pixel_height": context.pixel_height,
                "rotation": context.rotation,
                "frame": _RENDERED_FRAME,
            },
            "provider_coordinate_frame": {
                "coordinate_system": _NORMALIZED_1000,
                "coordinate_frame": _FRAME,
                "source_fields": "content_list*.bbox",
            },
        }

    # ------------------------------------------------------------------ parse
    def parse(self, raw_payload: bytes) -> None:
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw_payload))
        except zipfile.BadZipFile as exc:
            raise ProviderError(
                self.provider, "invalid_result_archive", "MinerU result was not a valid ZIP archive"
            ) from exc
        with archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ENTRIES or sum(info.file_size for info in infos) > _MAX_TOTAL_BYTES:
                raise ProviderError(
                    self.provider,
                    "result_archive_too_large",
                    "MinerU result archive exceeds the local safety limits",
                )
            if any(
                info.file_size > _MAX_ENTRY_BYTES
                or (info.compress_size > 0 and info.file_size / info.compress_size > _MAX_RATIO)
                for info in infos
            ):
                raise ProviderError(
                    self.provider,
                    "result_archive_ratio_limit",
                    "MinerU result archive contains an oversized or highly compressed entry",
                )
            self.extra["zip_members"] = [info.filename for info in infos]
            by_name = {PurePosixPath(info.filename).name: info for info in infos}
            middle = next(
                (info for name, info in by_name.items() if name == "middle_json.json"), None
            )
            self.extra["middle_json_present"] = middle is not None
            layout_info = next(
                (info for name, info in by_name.items() if name.endswith("layout.json")), None
            )
            v2_info = next(
                (info for name, info in by_name.items() if name.endswith("content_list_v2.json")),
                None,
            )
            v1_info = next(
                (
                    info
                    for name, info in by_name.items()
                    if name.endswith("content_list.json")
                    and not name.endswith("content_list_v2.json")
                ),
                None,
            )
            model_info = next(
                (info for name, info in by_name.items() if name.endswith("_model.json")), None
            )
            markdown_info = next((info for name, info in by_name.items() if name == "full.md"), None)

            if layout_info is not None:
                self._load_layout(archive, layout_info)

            v2_items, v2_meta = self._select_content_list_v2(archive, v2_info)
            v1_items, v1_source = self._select_content_list_v1(archive, v1_info)
            if v2_items is not None and v1_items is not None and len(v2_items) != len(v1_items):
                self.warnings.append(
                    "MinerU content_list and content_list_v2 item counts differ for this page"
                )
                self.extra["content_list_cross_check"] = {
                    "content_list_v2_items": len(v2_items),
                    "content_list_items": len(v1_items),
                    "status": "mismatch",
                }
            elif v2_items is not None and v1_items is not None:
                self.extra["content_list_cross_check"] = {
                    "content_list_v2_items": len(v2_items),
                    "content_list_items": len(v1_items),
                    "status": "match",
                }

            items: list[dict[str, Any]] | None = None
            item_prefix = ""
            if v2_items:
                items = v2_items
                self.page_number_source = v2_meta.get("page_number_source", "caller_assigned")
                item_prefix = "content_list_v2"
                self.content_list_source = "content_list_v2"
                self.extra["content_list_v2_page_index"] = v2_meta.get("selected_page_index")
            elif v1_items:
                items = v1_items
                self.page_number_source = v1_source or "provider_page_idx"
                item_prefix = "content_list"
                self.content_list_source = "content_list"
            elif v2_items is not None and not v2_items:
                items = v2_items
                self.page_number_source = v2_meta.get("page_number_source", "caller_assigned")
                self.content_list_source = "content_list_v2"
                item_prefix = "content_list_v2"

            if items:
                for index, item in enumerate(items):
                    if isinstance(item, dict):
                        self._append_item(item, index, f"{item_prefix}[{index}]")
                if not any(
                    (block.get("text") or "").strip() or block.get("type") == "table"
                    for block in self.blocks
                ):
                    self.blocks = []
                    self.regions = []
                    self.provider_texts = []
                    self.order = 1
                    self.block_seq = 0
                    self.markdown_seq = 0
                    self.content_list_source = "full.md_fallback"
                    self.warnings.append(
                        "MinerU content list produced no readable text; Markdown fallback was used"
                    )

            if not self.blocks and markdown_info is not None:
                self._append_markdown_fallback(archive, markdown_info)

            if model_info is not None:
                self._load_model_scores(archive, model_info)

    # ------------------------------------------------------------------ layout
    def _load_layout(self, archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
        data = self._load_json(archive, info, "layout.json")
        if not isinstance(data, dict):
            return
        self.config["layout_version"] = data.get("_version_name")
        self.config["layout_backend"] = data.get("_backend")
        self.config["layout_effort"] = data.get("_effort")
        self.config["layout_ocr_enable"] = data.get("_ocr_enable")
        pdf_info = data.get("pdf_info")
        if not isinstance(pdf_info, list):
            return
        sizes: list[list[float] | None] = []
        size_problems: list[str] = []
        invalid_size_pages: set[int] = set()
        block_count = 0
        for page_index, page in enumerate(pdf_info):
            if not isinstance(page, dict):
                sizes.append(None)
                continue
            block_count += len(page.get("preproc_blocks") or [])
            raw_size = page.get("page_size")
            parsed_size = _parse_page_size(raw_size)
            if parsed_size is not None:
                sizes.append(parsed_size)
            else:
                sizes.append(None)
                if raw_size is not None:
                    invalid_size_pages.add(page_index)
                    size_problems.append(
                        f"pdf_info[{page_index}].page_size is not a finite positive number pair"
                    )
        self.extra["layout_present"] = True
        self.extra["layout_page_sizes_pt"] = sizes
        self.extra["layout_page_size_problems"] = size_problems
        self.extra["layout_preproc_block_count"] = block_count
        for problem in size_problems:
            self.warnings.append(
                f"MinerU layout.json {problem}; provider page geometry is not trusted"
            )
        selected: list[float] | None = None
        index = self.context.page_number - 1
        target_index: int | None = None
        if 0 <= index < len(sizes):
            target_index = index
        elif len(sizes) == 1:
            target_index = 0
        if target_index is not None:
            if sizes[target_index] is not None:
                selected = sizes[target_index]
            elif target_index in invalid_size_pages:
                # The provider explicitly supplied an invalid page_size for
                # this page: never fall back to local defaults and claim the
                # resulting coordinates are verified.
                self.geometry_conflict = True
                self.extra["layout_page_size_status"] = "invalid"
                self.warnings.append(
                    "MinerU layout.json page_size for the current page is invalid; "
                    "provider coordinates are not mapped to the local page"
                )
        if selected:
            self.page_width_pt, self.page_height_pt = selected
            expected_visible = coords._visible_points_size(
                self.context.page_width_pt,
                self.context.page_height_pt,
                self.context.rotation,
            )
            width_delta = abs(selected[0] - expected_visible[0])
            height_delta = abs(selected[1] - expected_visible[1])
            if width_delta > 1.0 or height_delta > 1.0:
                self.geometry_conflict = True
                self.warnings.append(
                    "MinerU layout.json page_size differs from the rendered page size "
                    f"(width delta {width_delta:.2f}pt, height delta {height_delta:.2f}pt); "
                    "provider coordinates are not mapped to the local page"
                )
        self.config["page_width_pt"] = self.page_width_pt
        self.config["page_height_pt"] = self.page_height_pt

    # ---------------------------------------------------------- content lists
    def _load_json(
        self, archive: zipfile.ZipFile, info: zipfile.ZipInfo, label: str
    ) -> Any:
        try:
            return json.loads(archive.read(info).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.warnings.append(
                f"MinerU {label} could not be decoded; alternate output was used when available"
            )
            return None

    def _select_content_list_v2(
        self, archive: zipfile.ZipFile, info: zipfile.ZipInfo | None
    ) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
        if info is None:
            return None, {}
        try:
            data = json.loads(archive.read(info).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.warnings.append(
                "MinerU content list JSON could not be decoded; Markdown fallback was used"
            )
            return None, {}
        if isinstance(data, list):
            if not data:
                return [], {"page_number_source": "caller_assigned", "selected_page_index": None}
            if isinstance(data[0], list):
                pages = [page if isinstance(page, list) else [] for page in data]
                if len(pages) == 1:
                    return [item for item in pages[0] if isinstance(item, dict)], {
                        "page_number_source": "caller_assigned",
                        "page_array_count": 1,
                        "selected_page_index": 0,
                    }
                index = self.context.page_number - 1
                if 0 <= index < len(pages):
                    return [item for item in pages[index] if isinstance(item, dict)], {
                        "page_number_source": "page_array_index",
                        "page_array_count": len(pages),
                        "selected_page_index": index,
                    }
                self.warnings.append(
                    "MinerU content_list_v2.json has no page entry for this page number"
                )
                return [], {
                    "page_number_source": "page_array_index",
                    "page_array_count": len(pages),
                    "selected_page_index": None,
                }
            return [item for item in data if isinstance(item, dict)], {
                "page_number_source": "caller_assigned",
                "selected_page_index": None,
            }
        if isinstance(data, dict):
            flattened = _flatten_content_items(data)
            return flattened, {"page_number_source": "caller_assigned", "selected_page_index": None}
        return [], {"page_number_source": "caller_assigned", "selected_page_index": None}

    def _select_content_list_v1(
        self, archive: zipfile.ZipFile, info: zipfile.ZipInfo | None
    ) -> tuple[list[dict[str, Any]] | None, str | None]:
        if info is None:
            return None, None
        try:
            data = json.loads(archive.read(info).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.warnings.append(
                "MinerU content list JSON could not be decoded; Markdown fallback was used"
            )
            return None, None
        if isinstance(data, dict):
            return _flatten_content_items(data), "caller_assigned"
        if not isinstance(data, list):
            return [], "caller_assigned"
        items = [item for item in data if isinstance(item, dict)]
        page_indices = {
            item.get("page_idx") for item in items if isinstance(item.get("page_idx"), int)
        }
        target = self.context.page_number - 1
        if not page_indices:
            return items, "caller_assigned"
        if target in page_indices:
            return [item for item in items if item.get("page_idx") == target], "provider_page_idx"
        if page_indices == {0}:
            # Single-page image upload: the provider only knows relative page 0.
            return items, "caller_assigned"
        return [], "provider_page_idx"

    # ------------------------------------------------------------------ items
    def _append_item(self, item: dict[str, Any], index: int, source_prefix: str) -> None:
        raw_type = str(item.get("type", "text")).lower()
        text, inline_equations = _compose_item_text(item)
        block_type = _block_type(raw_type, item)
        if not text and block_type not in {"table", "formula", "figure"}:
            return
        page_number = self.context.page_number
        raw_bbox = item.get("bbox") or item.get("box")
        box = coords.parse_xyxy(raw_bbox) if isinstance(raw_bbox, (list, tuple)) else None
        coordinate_problem: str | None = None
        if box is None:
            if isinstance(raw_bbox, (list, tuple)):
                coordinate_problem = "coordinate_invalid"
        elif not coords.box_within_bounds(box, 1000.0, 1000.0):
            coordinate_problem = "coordinate_out_of_bounds"
        elif not self.geometry.trusted:
            coordinate_problem = "page_geometry_untrusted"
        elif self.geometry_conflict:
            coordinate_problem = "page_geometry_mismatch"
        if coordinate_problem:
            box = None
            self.warnings.append(
                "MinerU content list coordinate rejected: "
                + coordinate_problem
                + f" ({source_prefix}.bbox)"
            )
        provider_bbox = None
        if isinstance(raw_bbox, (list, tuple)):
            provider_bbox = provider_bbox_dict(
                fmt="xyxy",
                coordinates=raw_bbox,
                coordinate_system=_NORMALIZED_1000,
                coordinate_frame=_FRAME,
                source_field=f"{source_prefix}.bbox",
                page_width_pt=self.page_width_pt,
                page_height_pt=self.page_height_pt,
            )
        internal = None
        page_bbox = None
        if box is not None:
            pixel_box = [
                box[0] / 1000.0 * self.context.pixel_width,
                box[1] / 1000.0 * self.context.pixel_height,
                box[2] / 1000.0 * self.context.pixel_width,
                box[3] / 1000.0 * self.context.pixel_height,
            ]
            if pixel_box[2] > pixel_box[0] and pixel_box[3] > pixel_box[1]:
                internal = {
                    "format": "xyxy",
                    "coordinates": pixel_box,
                    "coordinate_system": _PIXEL,
                    "coordinate_frame": _RENDERED_FRAME,
                    "image_width": self.context.pixel_width,
                    "image_height": self.context.pixel_height,
                    "page_width_pt": self.page_width_pt,
                    "page_height_pt": self.page_height_pt,
                }
                page_bbox = coords.pixel_box_to_page_points(
                    pixel_box,
                    pixel_width=self.context.pixel_width,
                    pixel_height=self.context.pixel_height,
                    page_width=self.context.page_width_pt,
                    page_height=self.context.page_height_pt,
                    rotation=self.context.rotation,
                )
        source_fields = {
            "text": f"{source_prefix}.content",
            "bbox": f"{source_prefix}.bbox",
            "type": f"{source_prefix}.type",
        }
        self.block_seq += 1
        region = TextRegion(
            region_id=f"p{page_number}_mineru_block_{self.block_seq:04d}",
            page_number=page_number,
            page_number_source=self.page_number_source,
            provider=self.provider,
            provider_version=self.config.get("layout_version"),
            api_version=_API_VERSION,
            provider_stage=_STAGE,
            granularity="block",
            text=text,
            bbox=internal,
            provider_bbox=provider_bbox,
            recognition_score=None,
            detection_score=None,
            score_status="not_provided",
            source_fields=source_fields,
            source_asset_id=self.context.source_page_asset_id,
            provider_payload_asset_id=self.context.provider_payload_asset_id,
            alignment_status="verified" if internal is not None else "unverified",
        )
        self.regions.append(region)
        if text:
            self.provider_texts.append(text)

        block: dict[str, Any] = {
            "block_id": "",
            "type": block_type,
            "text": text or None,
            "bbox": page_bbox,
            "reading_order": self.order,
            "confidence": None,
            "provider": self.provider,
            "warnings": [],
            "source_region": region.to_dict(),
            "recognition": self._recognition(region),
            "provider_bbox": provider_bbox,
            "source_fields": dict(source_fields),
            "alignment_status": region.alignment_status,
        }
        if block_type == "heading":
            try:
                block["heading_level"] = max(1, min(6, int(_item_level(item) or 2)))
            except (TypeError, ValueError):
                block["heading_level"] = 2
        if block_type == "table":
            html_value = item.get("table_body") or item.get("html")
            if not html_value and isinstance(item.get("content"), dict):
                html_value = item["content"].get("table_body") or item["content"].get("html")
            if not html_value and "<table" in text.lower():
                html_value = text
            rows = _html_table_rows(str(html_value)) if html_value else []
            if not rows and text:
                rows = [
                    [cell.strip() for cell in line.strip("|").split("|")]
                    for line in text.splitlines()
                    if "|" in line
                ]
            columns = max((len(row) for row in rows), default=0)
            block["text"] = None
            block["table"] = {
                "table_id": f"p{page_number}_mineru_table{self.order}",
                "bbox": page_bbox,
                "row_count": len(rows),
                "column_count": columns,
                "cells": [
                    {
                        "row_index": row_index,
                        "column_index": column_index,
                        "row_span": 1,
                        "column_span": 1,
                        "text": value,
                        "is_header": row_index == 0,
                    }
                    for row_index, row in enumerate(rows)
                    for column_index, value in enumerate(row)
                ],
                "html": str(html_value) if html_value else None,
                "cell_geometry_status": "not_verified",
            }
            block["warnings"].append(
                "MinerU table cell geometry is NOT_VERIFIED; only block-level bbox is available"
            )
            if not rows:
                block["warnings"].append("MinerU table block had no parseable rows")
        if block_type == "formula":
            latex = item.get("latex") or item.get("text")
            if not latex and inline_equations:
                latex = inline_equations[0]
            if not latex and text:
                latex = text
            block["formula"] = {
                "raw_text": text or None,
                "latex": str(latex) if latex else None,
                "recognition_status": "recognized" if latex else "unrecognized",
                "bbox": page_bbox,
            }
            if not latex:
                block["warnings"].append("Formula output did not include reliable LaTeX")
        if block_type == "figure":
            image_path = item.get("img_path") or item.get("image_path") or item.get("path")
            if not image_path and isinstance(item.get("content"), dict):
                source = item["content"].get("image_source")
                if isinstance(source, dict):
                    image_path = source.get("path") or source.get("img_path")
            relative_path = None
            if image_path and self.context.asset_path_map:
                relative_path = self.context.asset_path_map.get(
                    str(image_path)
                ) or self.context.asset_path_map.get(PurePosixPath(str(image_path)).name)
            if relative_path:
                block["asset_id"] = relative_path
            block["text"] = text or item.get("caption") or None
            if not image_path:
                block["warnings"].append("MinerU figure block did not identify a packaged image")
            elif not relative_path:
                block["warnings"].append("MinerU figure image was not present in the result archive")
        self.blocks.append(block)
        self.order += 1

    # --------------------------------------------------------------- fallback
    def _append_markdown_fallback(
        self, archive: zipfile.ZipFile, info: zipfile.ZipInfo
    ) -> None:
        try:
            markdown = archive.read(info).decode("utf-8")
        except UnicodeDecodeError:
            self.warnings.append("MinerU full.md is not valid UTF-8")
            return
        parsed, next_order = markdown_blocks(
            markdown,
            self.context.page_number,
            self.provider,
            self.order,
            asset_path_map=self.context.asset_path_map,
        )
        for block in parsed:
            raw_text = block.get("text")
            text = str(raw_text).strip() if raw_text is not None else ""
            self.markdown_seq += 1
            page_number = self.context.page_number
            region = TextRegion(
                region_id=f"p{page_number}_mineru_markdown_{self.markdown_seq:04d}",
                page_number=page_number,
                page_number_source=self.page_number_source,
                provider=self.provider,
                provider_version=self.config.get("layout_version"),
                api_version=_API_VERSION,
                provider_stage=_STAGE,
                granularity="block",
                text=text,
                bbox=None,
                provider_bbox=None,
                recognition_score=None,
                detection_score=None,
                score_status="not_provided",
                source_fields={"text": "full.md"},
                source_asset_id=self.context.source_page_asset_id,
                provider_payload_asset_id=self.context.provider_payload_asset_id,
                alignment_status="unverified",
            )
            self.regions.append(region)
            if text:
                self.provider_texts.append(text)
            block["provider"] = self.provider
            block["confidence"] = None
            block["source_region"] = region.to_dict()
            block["recognition"] = self._recognition(region)
            block["provider_bbox"] = None
            block["source_fields"] = {"text": "full.md"}
            block["alignment_status"] = "unverified"
            self.blocks.append(block)
        self.order = max(self.order, next_order)

    # -------------------------------------------------------------- model json
    def _load_model_scores(self, archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
        try:
            data = json.loads(archive.read(info).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.warnings.append("MinerU model.json could not be decoded; internal scores were skipped")
            return
        if not isinstance(data, list):
            return
        if data and isinstance(data[0], list):
            index = self.context.page_number - 1
            if len(data) == 1:
                page_items = data[0]
            elif 0 <= index < len(data):
                page_items = data[index]
            else:
                page_items = []
        else:
            page_items = data
        items = [item for item in page_items if isinstance(item, dict)]
        scored = []
        for item in items:
            raw_score = item.get("score")
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                continue
            try:
                score = float(raw_score)
            except (OverflowError, ValueError):
                continue
            if not math.isfinite(score):
                continue
            scored.append(
                {
                    "type": item.get("type"),
                    "score": score,
                    "bbox": json_safe_value(item.get("bbox")),
                }
            )
        scores = [entry["score"] for entry in scored]
        types = Counter(str(entry.get("type")) for entry in scored)
        self.internal_scores["model_json_score"] = {
            "status": "not_verified",
            "note": (
                "MinerU model.json score semantics are undocumented; never used as "
                "recognition_score, detection_score, or an automatic decision basis"
            ),
            "source_field": info.filename,
            "coordinate_system": "normalized_0_1",
            "coordinate_frame": _FRAME,
            "item_count": len(items),
            "scored_item_count": len(scored),
            "score_types": dict(types),
            "score_min": min(scores) if scores else None,
            "score_max": max(scores) if scores else None,
            "items": scored,
        }

    # ---------------------------------------------------------------- helpers
    def _recognition(self, region: TextRegion) -> dict[str, Any]:
        recognition: dict[str, Any] = {
            "provider": self.provider,
            "provider_stage": region.provider_stage,
            "source_kind": "unknown",
            "provider_text": region.text,
            "raw_text_available": False,
            "recognition_score": None,
            "detection_score": None,
            "score_status": "not_provided",
            "confidence": None,
        }
        if self.config.get("layout_version"):
            recognition["model"] = str(self.config["layout_version"])
        if self.context.provider_payload_asset_id:
            recognition["provider_payload_asset_id"] = self.context.provider_payload_asset_id
        return recognition

    def build_result(self, adapter_name: str, adapter_version: str) -> AdapterResult:
        for index, block in enumerate(self.blocks, start=1):
            block["reading_order"] = index
            block["block_id"] = f"p{self.context.page_number}_mineru_b{index}"
        if self.config.get("layout_version"):
            self.config["content_list_source"] = self.content_list_source
        return AdapterResult(
            provider=self.provider,
            adapter_name=adapter_name,
            adapter_version=adapter_version,
            provider_version=self.config.get("layout_version"),
            api_version=_API_VERSION,
            model=None,
            provider_stage=_STAGE,
            page_number=self.context.page_number,
            page_number_source=self.page_number_source,
            raw_text=None,
            provider_text=list(self.provider_texts),
            regions=list(self.regions),
            blocks=list(self.blocks),
            raw_payload_asset_id=self.context.provider_payload_asset_id,
            raw_payload_sha256=None,
            raw_payload_bytes=None,
            provider_config=dict(self.config),
            provider_internal_scores=dict(self.internal_scores) or None,
            extra=dict(self.extra),
            warnings=list(self.warnings),
            status="success" if self.blocks else "partial",
        )


# --------------------------------------------------------------------- helpers
def _parse_page_size(raw_size: Any) -> list[float] | None:
    """Return a finite positive ``[width, height]`` pair or ``None``.

    MinerU layout.json page_size values are provider data and may be missing,
    non-numeric, NaN, Infinity, zero or negative.  Only two finite positive
    numbers are accepted; anything else is invalid and must not be replaced
    by a default page size.
    """

    if not isinstance(raw_size, (list, tuple)) or len(raw_size) < 2:
        return None
    values: list[float] = []
    for value in raw_size[:2]:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except (OverflowError, ValueError):
            return None
        if not math.isfinite(number) or number <= 0:
            return None
        values.append(number)
    return values


def _block_type(raw_type: str, item: dict[str, Any]) -> str:
    if raw_type in _HEADING_TYPES:
        return "heading"
    if raw_type == "text" and _item_level(item) is not None:
        return "heading"
    if raw_type in _LIST_TYPES:
        return "list"
    if raw_type in _TABLE_TYPES:
        return "table"
    if raw_type in _EQUATION_TYPES:
        return "formula"
    if raw_type in _FIGURE_TYPES:
        return "figure"
    if raw_type in _CAPTION_TYPES:
        return "caption"
    if raw_type in _HEADER_TYPES:
        return "header"
    if raw_type in _FOOTER_TYPES:
        return "footer"
    if raw_type in _MISC_TYPES:
        return raw_type
    return "paragraph"


def _flatten_content_items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        if isinstance(value.get("blocks"), list):
            return [item for item in value["blocks"] if isinstance(item, dict)]
        output: list[dict[str, Any]] = []
        for key in ("content_list", "content_list_v2", "pages", "data"):
            if key in value:
                output.extend(_flatten_content_items(value[key]))
        if output:
            return output
        return [value] if value.get("type") or value.get("content") or value.get("text") else []
    if isinstance(value, list):
        output = []
        for item in value:
            if isinstance(item, dict) or isinstance(item, list):
                output.extend(_flatten_content_items(item))
        return output
    return []


def _content_pieces(content: Any) -> list[dict[str, Any]]:
    """Return the ordered child pieces of a MinerU content container."""

    if isinstance(content, list):
        return [item for item in content if isinstance(item, dict)]
    if isinstance(content, dict):
        for key in _CONTENT_PIECE_KEYS:
            value = content.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if isinstance(value, dict):
                nested = _content_pieces(value)
                if nested:
                    return nested
    return []


def _compose_item_text(item: dict[str, Any]) -> tuple[str, list[str]]:
    """Return the readable text of an item and the inline LaTeX it carries."""

    raw = item.get("text")
    if isinstance(raw, str) and raw.strip():
        return raw.strip(), []
    content = item.get("content")
    if isinstance(content, str):
        return content.strip(), []
    if isinstance(content, dict):
        math_content = content.get("math_content")
        if isinstance(math_content, str) and math_content.strip():
            return math_content.strip(), [math_content.strip()]
    text_parts: list[str] = []
    equations: list[str] = []
    for piece in _content_pieces(content):
        piece_type = str(piece.get("type", "text")).lower()
        piece_content = piece.get("content")
        if isinstance(piece_content, (dict, list)):
            nested_text, nested_equations = _compose_item_text(piece)
            if nested_text:
                text_parts.append(nested_text)
            equations.extend(nested_equations)
            continue
        if not isinstance(piece_content, str):
            continue
        if not piece_content.strip():
            continue
        if piece_type in _EQUATION_TYPES:
            equations.append(piece_content.strip())
            text_parts.append(f"${piece_content.strip()}$")
        elif piece_type in {"image", "figure", "chart"}:
            continue
        else:
            text_parts.append(piece_content)
    return "".join(text_parts).strip(), equations


def _item_level(item: dict[str, Any]) -> Any:
    level = item.get("text_level", item.get("level"))
    if level is None and isinstance(item.get("content"), dict):
        level = item["content"].get("level")
    return level


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self.current_row: list[str] | None = None
        self.current_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.current_row = []
        elif tag in {"td", "th"}:
            self.current_cell = []

    def handle_data(self, data: str) -> None:
        if self.current_cell is not None:
            self.current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self.current_cell is not None:
            value = " ".join("".join(self.current_cell).split())
            if self.current_row is None:
                self.current_row = []
            self.current_row.append(value)
            self.current_cell = None
        elif tag == "tr" and self.current_row is not None:
            if self.current_row:
                self.rows.append(self.current_row)
            self.current_row = None


def _html_table_rows(html_text: str) -> list[list[str]]:
    parser = _TableParser()
    try:
        parser.feed(html_text)
    except Exception:
        return []
    return parser.rows
