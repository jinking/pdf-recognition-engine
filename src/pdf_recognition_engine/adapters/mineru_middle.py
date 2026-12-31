"""Optional MinerU 4.5.6 MiddleJson 2.1 adapter (V1.1 P1.4).

The hosted Cloud API v4 archive never contained ``middle_json.json`` during the
P0 audit, so this adapter stays optional and is not part of the cloud provider
chain.  It follows the documented MiddleJson 2.1 contract:

* ``schema = "docvortex.middle"`` and ``schema_version = "2.1"``
* ``pages[].blocks[].bbox`` is normalized ``[0, 1]`` on the source page
* ``TextSpan`` has no bbox and no score: ``recognition_score`` /
  ``detection_score`` stay ``None`` and ``score_status = "not_provided"``
* ``extensions.mineru_source_transforms[page_idx]`` (when present) is applied
  to the four bbox corners before mapping to page pixels
"""

from __future__ import annotations

import json
from typing import Any

from ..providers.base import ProviderError
from ..regions import coords
from ..regions.models import AdapterResult, PageContext, TextRegion, provider_bbox_dict
from ..version import MINERU_MIDDLE_ADAPTER_VERSION
from .mineru_v4 import _block_type, _item_level

_PIXEL = "pixel_top_left"
_FRAME = "source_page"
_STAGE = "postprocessed_parser_output"
_NORMALIZED_0_1 = "normalized_0_1"
_SUPPORTED_SCHEMA = "docvortex.middle"
_SUPPORTED_SCHEMA_VERSION = "2.1"


class MinerUMiddleJsonAdapter:
    adapter_name = "mineru_middle_json"
    adapter_version = MINERU_MIDDLE_ADAPTER_VERSION

    def __init__(self, provider_name: str = "mineru") -> None:
        self.provider_name = provider_name

    def parse(self, raw_payload: bytes, context: PageContext) -> AdapterResult:
        try:
            payload = json.loads(raw_payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError(
                self.provider_name, "invalid_middle_json", "MinerU middle JSON could not be decoded"
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderError(
                self.provider_name,
                "invalid_middle_json",
                "MinerU middle JSON did not contain an object",
            )
        schema = payload.get("schema")
        schema_version = payload.get("schema_version")
        if schema != _SUPPORTED_SCHEMA or str(schema_version) != _SUPPORTED_SCHEMA_VERSION:
            raise ProviderError(
                self.provider_name,
                "unsupported_middle_schema",
                "MinerU middle JSON schema is not the supported docvortex.middle 2.1",
            )
        return _MiddleParser(self.provider_name, context, payload).build_result(
            self.adapter_name, self.adapter_version
        )


class _MiddleParser:
    def __init__(self, provider: str, context: PageContext, payload: dict[str, Any]) -> None:
        self.provider = provider
        self.context = context
        self.payload = payload
        self.warnings: list[str] = []
        self.config: dict[str, Any] = {}
        self.extra: dict[str, Any] = {
            "middle_json_schema": payload.get("schema"),
            "middle_json_schema_version": payload.get("schema_version"),
            "raw_ocr_text_available": False,
            "table_cell_geometry": "not_verified",
        }
        self.regions: list[TextRegion] = []
        self.blocks: list[dict[str, Any]] = []
        self.provider_texts: list[str] = []
        self.metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        self.extensions = (
            payload.get("extensions") if isinstance(payload.get("extensions"), dict) else {}
        )
        self.page_width_pt = context.page_width_pt
        self.page_height_pt = context.page_height_pt
        self._load_geometry()

    def _load_geometry(self) -> None:
        producer = self.metadata.get("producer") if isinstance(self.metadata, dict) else None
        if isinstance(producer, dict):
            self.config["producer_name"] = producer.get("name")
            self.config["producer_version"] = producer.get("version")
        mineru_ext = self.extensions.get("mineru")
        if isinstance(mineru_ext, dict):
            self.config["tier"] = mineru_ext.get("tier")
            self.config["parse_mode"] = mineru_ext.get("parse_mode")
        self.config["schema"] = self.payload.get("schema")
        self.config["schema_version"] = self.payload.get("schema_version")
        layout = self.extensions.get("docvortex_layout")
        pages = layout.get("pages") if isinstance(layout, dict) else None
        if isinstance(pages, list):
            target = self.context.page_number - 1
            for position, entry in enumerate(pages):
                if not isinstance(entry, dict):
                    continue
                page_index = entry.get("page_idx", entry.get("page_index", entry.get("index", position)))
                if page_index != target and not (len(pages) == 1 and position == 0):
                    continue
                width = entry.get("width_pt", entry.get("page_width", entry.get("width")))
                height = entry.get("height_pt", entry.get("page_height", entry.get("height")))
                size = entry.get("size")
                if width is None and isinstance(size, (list, tuple)) and len(size) >= 2:
                    width, height = size[0], size[1]
                try:
                    if width is not None and height is not None:
                        self.page_width_pt = float(width)
                        self.page_height_pt = float(height)
                except (TypeError, ValueError):
                    pass
                self.config["layout_rotation"] = entry.get("rotation")
                break
        self.config["page_width_pt"] = self.page_width_pt
        self.config["page_height_pt"] = self.page_height_pt

    def _source_transform(self, page_index: int) -> list[list[float]] | None:
        transforms = self.extensions.get("mineru_source_transforms")
        matrix: Any = None
        if isinstance(transforms, list) and 0 <= page_index < len(transforms):
            matrix = transforms[page_index]
        elif isinstance(transforms, dict):
            matrix = transforms.get(str(page_index), transforms.get(page_index))
        if matrix is None:
            return None
        try:
            values = [float(value) for value in matrix] if not isinstance(matrix[0], (list, tuple)) else None
        except (TypeError, ValueError, IndexError):
            return None
        if values is not None and len(values) == 9:
            return [values[0:3], values[3:6], values[6:9]]
        if isinstance(matrix, (list, tuple)) and len(matrix) == 3 and all(
            isinstance(row, (list, tuple)) and len(row) == 3 for row in matrix
        ):
            try:
                return [[float(value) for value in row] for row in matrix]
            except (TypeError, ValueError):
                return None
        return None

    def _map_bbox(
        self, raw_bbox: Any, transform: list[list[float]] | None
    ) -> tuple[list[float] | None, list[float] | None]:
        """Return (normalized xyxy in source page, raw xyxy) for a block bbox."""

        box = coords.parse_xyxy(raw_bbox) if isinstance(raw_bbox, (list, tuple)) else None
        if box is None:
            return None, None
        if transform is None:
            return box, box
        corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
        mapped: list[tuple[float, float]] = []
        for x, y in corners:
            denominator = transform[2][0] * x + transform[2][1] * y + transform[2][2]
            if denominator == 0:
                return None, box
            mapped.append(
                (
                    (transform[0][0] * x + transform[0][1] * y + transform[0][2]) / denominator,
                    (transform[1][0] * x + transform[1][1] * y + transform[1][2]) / denominator,
                )
            )
        xs = [point[0] for point in mapped]
        ys = [point[1] for point in mapped]
        mapped_box = [min(xs), min(ys), max(xs), max(ys)]
        if mapped_box[2] <= mapped_box[0] or mapped_box[3] <= mapped_box[1]:
            return None, box
        return mapped_box, box

    def build_result(self, adapter_name: str, adapter_version: str) -> AdapterResult:
        pages = self.payload.get("pages")
        page_entries = pages if isinstance(pages, list) else []
        target = self.context.page_number - 1
        selected: dict[str, Any] | None = None
        for position, entry in enumerate(page_entries):
            if not isinstance(entry, dict):
                continue
            page_index = entry.get("page_idx", position)
            if page_index == target:
                selected = entry
                break
        if selected is None and len(page_entries) == 1 and isinstance(page_entries[0], dict):
            page_index_value = page_entries[0].get("page_idx", 0)
            if page_index_value == target:
                selected = page_entries[0]
        if selected is None:
            self.warnings.append("MinerU middle JSON has no page entry for this page number")
        else:
            transform = self._source_transform(target)
            self.extra["source_transform_status"] = "applied" if transform else "not_present"
            blocks = selected.get("blocks")
            if isinstance(blocks, list):
                for index, item in enumerate(blocks):
                    if isinstance(item, dict):
                        self._append_block(item, index, transform)
        self.config["page_number_source"] = "provider_page_idx"
        return AdapterResult(
            provider=self.provider,
            adapter_name=adapter_name,
            adapter_version=adapter_version,
            provider_version=self.config.get("producer_version"),
            api_version=None,
            model=self.config.get("producer_name"),
            provider_stage=_STAGE,
            page_number=self.context.page_number,
            page_number_source="provider_page_idx",
            raw_text=None,
            provider_text=list(self.provider_texts),
            regions=list(self.regions),
            blocks=list(self.blocks),
            raw_payload_asset_id=self.context.provider_payload_asset_id,
            provider_config=dict(self.config),
            extra=dict(self.extra),
            warnings=list(self.warnings),
            status="success" if self.blocks else "partial",
        )

    def _append_block(
        self, item: dict[str, Any], index: int, transform: list[list[float]] | None
    ) -> None:
        text = _middle_text(item.get("content"))
        raw_type = str(item.get("type", "text")).lower()
        block_type = _block_type(raw_type, item)
        if not text and block_type not in {"table", "formula", "figure"}:
            return
        raw_bbox = item.get("bbox")
        normalized, raw_box = self._map_bbox(raw_bbox, transform)
        provider_bbox = None
        if isinstance(raw_bbox, (list, tuple)):
            provider_bbox = provider_bbox_dict(
                fmt="xyxy",
                coordinates=raw_bbox,
                coordinate_system=_NORMALIZED_0_1,
                coordinate_frame=_FRAME,
                source_field=f"pages[].blocks[{index}].bbox",
                page_width_pt=self.page_width_pt,
                page_height_pt=self.page_height_pt,
                source_transform_id=(
                    f"extensions.mineru_source_transforms[{self.context.page_number - 1}]"
                    if transform
                    else None
                ),
            )
        internal = None
        page_bbox = None
        if normalized is not None:
            pixel_box = [
                normalized[0] * self.context.pixel_width,
                normalized[1] * self.context.pixel_height,
                normalized[2] * self.context.pixel_width,
                normalized[3] * self.context.pixel_height,
            ]
            if pixel_box[2] > pixel_box[0] and pixel_box[3] > pixel_box[1]:
                internal = {
                    "format": "xyxy",
                    "coordinates": pixel_box,
                    "coordinate_system": _PIXEL,
                    "coordinate_frame": _FRAME,
                    "image_width": self.context.pixel_width,
                    "image_height": self.context.pixel_height,
                    "page_width_pt": self.page_width_pt,
                    "page_height_pt": self.page_height_pt,
                }
                if transform:
                    internal["source_transform_id"] = (
                        f"extensions.mineru_source_transforms[{self.context.page_number - 1}]"
                    )
                page_bbox = coords.pixel_box_to_page_points(
                    pixel_box,
                    pixel_width=self.context.pixel_width,
                    pixel_height=self.context.pixel_height,
                    page_width=self.context.page_width_pt,
                    page_height=self.context.page_height_pt,
                    rotation=self.context.rotation,
                )
        page_number = self.context.page_number
        source_fields = {
            "text": f"pages[].blocks[{index}].content",
            "bbox": f"pages[].blocks[{index}].bbox",
            "type": f"pages[].blocks[{index}].type",
        }
        sequence = len(self.regions) + 1
        region = TextRegion(
            region_id=f"p{page_number}_mineru_middle_block_{sequence:04d}",
            page_number=page_number,
            page_number_source="provider_page_idx",
            provider=self.provider,
            provider_version=self.config.get("producer_version"),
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
        order = len(self.blocks) + 1
        block: dict[str, Any] = {
            "block_id": f"p{page_number}_mineru_b{order}",
            "type": block_type,
            "text": None if block_type == "table" else (text or None),
            "bbox": page_bbox,
            "reading_order": order,
            "provider": self.provider,
            "warnings": [],
            "source_region": region.to_dict(),
            "recognition": {
                "provider": self.provider,
                "provider_stage": _STAGE,
                "source_kind": "unknown",
                "provider_text": region.text,
                "raw_text_available": False,
                "recognition_score": None,
                "detection_score": None,
                "score_status": "not_provided",
                "confidence": None,
            },
            "provider_bbox": provider_bbox,
            "source_fields": dict(source_fields),
            "alignment_status": region.alignment_status,
            "provider_block_index": item.get("index"),
        }
        if block_type == "heading":
            try:
                block["heading_level"] = max(1, min(6, int(_item_level(item) or 2)))
            except (TypeError, ValueError):
                block["heading_level"] = 2
        if block_type == "table":
            block["table"] = {
                "table_id": f"p{page_number}_mineru_table{order}",
                "bbox": page_bbox,
                "row_count": 0,
                "column_count": 0,
                "cells": [],
                "cell_geometry_status": "not_verified",
            }
            block["warnings"].append(
                "MinerU MiddleJson does not guarantee per-cell bbox; table cell geometry is NOT_VERIFIED"
            )
        if block_type == "formula":
            latex = item.get("latex") or text
            block["formula"] = {
                "raw_text": text or None,
                "latex": str(latex) if latex else None,
                "recognition_status": "recognized" if latex else "unrecognized",
                "bbox": page_bbox,
            }
        self.blocks.append(block)


def _middle_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "".join(_middle_text(item) for item in content).strip()
    if isinstance(content, dict):
        for key in ("content", "text", "spans", "lines"):
            if key in content:
                return _middle_text(content[key])
    return ""
