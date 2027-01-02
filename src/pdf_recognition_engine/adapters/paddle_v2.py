"""PaddleOCR AI Studio jobs API v2 adapter (V1.1 P1.3).

Covers both observed response branches of the hosted API:

* ``result.ocrResults[*].prunedResult`` - PP-OCRv6 line output
  (``rec_texts`` / ``rec_scores`` / ``rec_polys`` / ``rec_boxes`` / ``dt_polys``).
  The hosted API does not return ``dt_scores``; detection score stays ``None``.
* ``result.layoutParsingResults[*].prunedResult`` - PP-StructureV3 output
  (``parsing_res_list`` / ``overall_ocr_res`` / ``formula_res_list`` /
  ``layout_det_res``).  ``layout_det_res.boxes[].score`` is a layout
  classification score and is archived separately, never as an OCR score.

``table_res_list`` was not present in any real response collected during the P0
audit; table cell geometry remains ``NOT_VERIFIED`` and is never fabricated.
"""

from __future__ import annotations

import json
import math
from typing import Any

from ..providers.base import ProviderError
from ..regions import coords
from ..regions.models import (
    AdapterResult,
    PageContext,
    TextRegion,
    derive_score_status,
    provider_bbox_dict,
)
from ..utils import json_safe_value
from ..version import PADDLE_ADAPTER_VERSION
from .base import deduplicate_blocks
from .markdown_blocks import markdown_block, markdown_blocks

_PIXEL = "pixel_top_left"
_FRAME = "ocr_input_image"
_STAGE_OCR = "raw_ocr"
_STAGE_STRUCTURE = "postprocessed_parser_output"
_API_VERSION = "api/v2"

_CONFIG_KEYS = (
    "text_rec_score_thresh",
    "text_det_params",
    "model_settings",
    "text_type",
    "return_word_box",
)
_STRUCTURE_CONFIG_KEYS = ("model_settings", "width", "height", "page_count")

_LABEL_TYPES: dict[str, tuple[str, int | None]] = {
    "doc_title": ("heading", 1),
    "paragraph_title": ("heading", 2),
    "title": ("heading", 2),
    "text": ("paragraph", None),
    "number": ("paragraph", None),
    "content": ("paragraph", None),
    "abstract": ("paragraph", None),
    "reference": ("paragraph", None),
    "list": ("list", None),
    "table": ("table", None),
    "formula": ("formula", None),
    "equation": ("formula", None),
    "display_formula": ("formula", None),
    "image": ("figure", None),
    "figure": ("figure", None),
    "chart": ("figure", None),
    "header": ("header", None),
    "footer": ("footer", None),
    "page_number": ("footer", None),
    "footnote": ("footnote", None),
    "vision_footnote": ("footnote", None),
    "caption": ("caption", None),
    "figure_title": ("caption", None),
    "table_title": ("caption", None),
    "figure_caption": ("caption", None),
    "table_caption": ("caption", None),
    "stamp": ("stamp", None),
}


def _score_fraction(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if 0.0 <= number <= 1.0:
        return number
    if 1.0 < number <= 100.0:
        return number / 100.0
    return None


def _first_list(payload: dict[str, Any], *keys: str) -> list[Any] | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return None


class PaddleAIStudioJobsV2Adapter:
    adapter_name = "paddle_ai_studio_jobs_v2"
    adapter_version = PADDLE_ADAPTER_VERSION

    def __init__(self, provider_name: str = "paddleocr"):
        self.provider_name = provider_name

    def parse(self, raw_payload: bytes, context: PageContext) -> AdapterResult:
        parser = _PaddleV2Parser(self.provider_name, context)
        parser.parse(raw_payload)
        return parser.build_result(self.adapter_name, self.adapter_version)


class _PaddleV2Parser:
    def __init__(self, provider: str, context: PageContext) -> None:
        self.provider = provider
        self.context = context
        self.ocr_width = context.ocr_input_width or context.pixel_width
        self.ocr_height = context.ocr_input_height or context.pixel_height
        self.regions: list[TextRegion] = []
        self.blocks: list[dict[str, Any]] = []
        self.raw_text_parts: list[str] = []
        self.provider_texts: list[str] = []
        self.config: dict[str, Any] = {}
        self.internal_scores: dict[str, Any] = {}
        self.warnings: list[str] = []
        self.extra: dict[str, Any] = {}
        self.order = 1
        self.line_seq = 0
        self.block_seq = 0
        self.formula_seq = 0
        self.markdown_seq = 0
        self.structure_seen = False
        self._mismatch_warned = False
        self.geometry = coords.assess_page_geometry(context)
        self._record_geometry()

    # ------------------------------------------------------------------ parse
    def _record_geometry(self) -> None:
        self.extra["page_geometry"] = self.geometry.as_dict()
        self.extra["coordinate_frames"] = {
            "source_page": {
                "coordinate_system": "pdf_point",
                "page_width_pt": self.context.page_width_pt,
                "page_height_pt": self.context.page_height_pt,
                "origin": "unrotated_cropbox_top_left",
            },
            "rendered_page": {
                "coordinate_system": _PIXEL,
                "pixel_width": self.context.pixel_width,
                "pixel_height": self.context.pixel_height,
                "rotation": self.context.rotation,
                "frame": "provider_rendered_page",
            },
            "ocr_input_image": {
                "coordinate_system": _PIXEL,
                "pixel_width": self.ocr_width,
                "pixel_height": self.ocr_height,
                "frame": _FRAME,
                "matches_render": self.context.ocr_input_matches_render,
            },
            "provider_coordinate_frame": {
                "coordinate_system": _PIXEL,
                "coordinate_frame": _FRAME,
                "source_fields": "rec_polys/rec_boxes/block_bbox/dt_polys",
            },
        }

    def parse(self, raw_payload: bytes) -> None:
        self.warnings.extend(self.geometry.warnings)
        try:
            records = [
                json.loads(line)
                for line in raw_payload.decode("utf-8").splitlines()
                if line.strip()
            ]
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError(
                self.provider, "invalid_result_jsonl", "PaddleOCR result was not valid JSONL"
            ) from exc
        for record in records:
            if not isinstance(record, dict):
                self.warnings.append("PaddleOCR result record did not contain an object")
                continue
            error_code = record.get("errorCode", record.get("error_code"))
            if error_code not in (None, 0, "0"):
                self.warnings.append(f"PaddleOCR record reported error code {error_code}")
            result = record.get("result", record)
            if not isinstance(result, dict):
                self.warnings.append("PaddleOCR result record did not contain an object")
                continue
            self._apply_data_info(result)
            ocr_results = result.get("ocrResults") or result.get("ocr_results") or []
            layout_results = (
                result.get("layoutParsingResults") or result.get("layout_parsing_results") or []
            )
            # PP-StructureV3 returns the same OCR pass twice: top-level ocrResults
            # and layoutParsingResults[].prunedResult.overall_ocr_res.  Canonical
            # line regions come from overall_ocr_res; top-level duplications are
            # skipped so lines are not counted twice.
            structure_has_overall = any(
                isinstance(item, dict)
                and isinstance(item.get("prunedResult") or item.get("pruned_result"), dict)
                and isinstance(
                    (item.get("prunedResult") or item.get("pruned_result")).get("overall_ocr_res"),
                    dict,
                )
                for item in (layout_results if isinstance(layout_results, list) else [])
            )
            if isinstance(ocr_results, list) and not structure_has_overall:
                for index, page_result in enumerate(ocr_results):
                    self._handle_ocr_result(page_result, f"result.ocrResults[{index}]")
            if isinstance(layout_results, list):
                for index, page_result in enumerate(layout_results):
                    self._handle_layout_result(
                        page_result, f"result.layoutParsingResults[{index}]"
                    )
            if not ocr_results and not layout_results:
                self._append_ocr_payload(result, "result", emit_blocks=True)

    def _apply_data_info(self, result: dict[str, Any]) -> None:
        data_info = result.get("dataInfo") or result.get("data_info")
        if not isinstance(data_info, dict):
            return
        width, height = data_info.get("width"), data_info.get("height")
        if not (
            isinstance(width, int)
            and isinstance(height, int)
            and width > 0
            and height > 0
        ):
            return
        self.context = self.context.with_ocr_input_size(width, height)
        self.ocr_width, self.ocr_height = width, height
        self.geometry = coords.assess_page_geometry(self.context)
        self._record_geometry()
        if not self.context.ocr_input_matches_render and not self._mismatch_warned:
            self._mismatch_warned = True
            self.extra["ocr_input_mismatch"] = {
                "ocr_input": [width, height],
                "rendered": [self.context.pixel_width, self.context.pixel_height],
            }
            self.warnings.append(
                "PaddleOCR OCR input image size differs from the rendered source page; "
                "coordinates stay in the ocr_input_image frame and are mapped through "
                "the recorded known-scale transform"
            )
            visible_width, visible_height = coords._visible_points_size(
                self.context.page_width_pt,
                self.context.page_height_pt,
                self.context.rotation,
            )
            scale_x = visible_width / self.ocr_width if self.ocr_width else None
            scale_y = visible_height / self.ocr_height if self.ocr_height else None
            self.extra["coordinate_transform"] = {
                "from_frame": _FRAME,
                "to_frame": "source_page",
                "transform_id": "paddle-ocr-input-to-source-page",
                "ocr_input_size": [self.ocr_width, self.ocr_height],
                "rendered_size": [
                    self.context.pixel_width,
                    self.context.pixel_height,
                ],
                "visible_page_pt": [visible_width, visible_height],
                "source_page_pt": [
                    self.context.page_width_pt,
                    self.context.page_height_pt,
                ],
                "rotation": self.context.rotation,
                "scale_pt_per_px": [scale_x, scale_y],
                "basis": "provider dataInfo size vs rendered page size",
            }

    # -------------------------------------------------------------- handlers
    def _handle_ocr_result(self, page_result: Any, prefix: str) -> None:
        if not isinstance(page_result, dict):
            return
        for key in ("prunedResult", "ocrResult", "result"):
            if isinstance(page_result.get(key), dict):
                self._append_ocr_payload(page_result[key], f"{prefix}.{key}", emit_blocks=True)
                return
        self._append_ocr_payload(page_result, prefix, emit_blocks=True)

    def _handle_layout_result(self, page_result: Any, prefix: str) -> None:
        if not isinstance(page_result, dict):
            return
        pruned = page_result.get("prunedResult") or page_result.get("pruned_result")
        has_structure = isinstance(pruned, dict) and any(
            key in pruned
            for key in (
                "parsing_res_list",
                "overall_ocr_res",
                "formula_res_list",
                "layout_det_res",
            )
        )
        has_parsing = False
        if has_structure:
            pruned_prefix = f"{prefix}.prunedResult"
            self._capture_structure_config(pruned)
            parsing = pruned.get("parsing_res_list")
            has_parsing = isinstance(parsing, list) and len(parsing) > 0
            if isinstance(pruned.get("overall_ocr_res"), dict):
                self._append_ocr_payload(
                    pruned["overall_ocr_res"],
                    f"{pruned_prefix}.overall_ocr_res",
                    emit_blocks=not has_parsing,
                )
            if has_parsing:
                self._append_parsing_blocks(pruned, pruned_prefix)
            if isinstance(pruned.get("formula_res_list"), list):
                self._append_formula_regions(pruned["formula_res_list"], pruned_prefix)
            self._collect_layout_scores(pruned, pruned_prefix)
            if "table_res_list" in pruned:
                self.extra["table_res_list_present"] = True
                if pruned.get("table_res_list"):
                    self.extra["table_cells_status"] = "not_verified"
                    self.warnings.append(
                        "PaddleOCR table_res_list is present but cell geometry is NOT_VERIFIED "
                        "against real output; table cells were not built"
                    )

        markdown = page_result.get("markdown") or {}
        markdown_text = markdown.get("text") if isinstance(markdown, dict) else None
        if markdown_text and not (has_structure and has_parsing):
            parsed, next_order = markdown_blocks(
                str(markdown_text),
                self.context.page_number,
                self.provider,
                self.order,
                asset_path_map=self.context.asset_path_map,
            )
            for block in parsed:
                self._register_markdown_block(block, f"{prefix}.markdown.text")
            self.order = max(self.order, next_order)
        structured = page_result.get("blocks") or page_result.get("layout")
        if isinstance(structured, list):
            self._append_items(structured, f"{prefix}.blocks", emit_blocks=True)

    # ----------------------------------------------------------- OCR payloads
    def _append_ocr_payload(
        self, payload: dict[str, Any], prefix: str, *, emit_blocks: bool
    ) -> None:
        if not isinstance(payload, dict):
            return
        self._capture_config(payload)
        texts = _first_list(payload, "rec_texts", "recTexts", "texts")
        scores = _first_list(payload, "rec_scores", "recScores", "scores")
        polys = _first_list(payload, "rec_polys", "recPolys")
        boxes = _first_list(payload, "rec_boxes", "recBoxes")
        dt_polys = _first_list(payload, "dt_polys", "dtPolys")
        dt_scores = _first_list(payload, "dt_scores", "dtScores")
        if isinstance(dt_polys, list):
            self.extra["detection_boxes"] = {
                "coordinate_system": _PIXEL,
                "coordinate_frame": _FRAME,
                "source_field": f"{prefix}.dt_polys",
                "count": len(dt_polys),
                "note": "detection polygons without scores; never used as recognition boxes",
            }
        if not isinstance(texts, list):
            items = _first_list(payload, "lines", "items", "ocr_lines", "ocrLines")
            if items:
                self._append_items(items, prefix, emit_blocks=emit_blocks)
            return

        count = len(texts)
        scores_ok = isinstance(scores, list) and len(scores) == count
        polys_ok = isinstance(polys, list) and len(polys) == count
        boxes_ok = isinstance(boxes, list) and len(boxes) == count
        dt_scores_ok = isinstance(dt_scores, list) and len(dt_scores) == count
        array_problem = (
            (scores is not None and not scores_ok)
            or (polys is not None and not polys_ok)
            or (boxes is not None and not boxes_ok)
            or (dt_scores is not None and not dt_scores_ok)
        )
        if array_problem:
            self.warnings.append(
                "PaddleOCR OCR arrays have mismatched lengths; affected regions were marked unverified"
            )
        for index, raw_text in enumerate(texts):
            if isinstance(raw_text, dict):
                raw_text = raw_text.get("text")
            if raw_text is None or not str(raw_text).strip():
                continue
            text = str(raw_text).strip()
            fmt, raw_bbox, bbox_field, bbox_valid = self._pick_bbox(
                polys, boxes, polys_ok, boxes_ok, index
            )
            source_fields = {"text": f"{prefix}.rec_texts[{index}]"}
            if scores_ok:
                source_fields["recognition"] = f"{prefix}.rec_scores[{index}]"
            if dt_scores_ok:
                source_fields["detection"] = f"{prefix}.dt_scores[{index}]"
            if raw_bbox is not None and bbox_field:
                source_fields["bbox"] = f"{prefix}.{bbox_field}[{index}]"
            recognition_score = _score_fraction(scores[index]) if scores_ok else None
            detection_score = _score_fraction(dt_scores[index]) if dt_scores_ok else None
            self._emit_line(
                text=text,
                raw_text_value=str(raw_text).strip(),
                fmt=fmt,
                raw_bbox=raw_bbox if bbox_valid else (raw_bbox if fmt else None),
                bbox_valid=bbox_valid,
                source_fields=source_fields,
                recognition_score=recognition_score,
                detection_score=detection_score,
                array_problem=array_problem,
                emit_blocks=emit_blocks,
            )

    def _append_items(
        self, items: list[Any], prefix: str, *, emit_blocks: bool
    ) -> None:
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            text = item.get("text") or item.get("rec_text") or item.get("transcription")
            if isinstance(text, dict):
                text = text.get("text")
            if text is None or not str(text).strip():
                continue
            raw_bbox = (
                item.get("bbox")
                or item.get("box")
                or item.get("poly")
                or item.get("polygon")
                or item.get("points")
            )
            fmt: str | None = None
            bbox_valid = False
            if coords.parse_polygon(raw_bbox) is not None:
                fmt, bbox_valid = "polygon", True
            elif coords.parse_xyxy(raw_bbox) is not None:
                fmt, bbox_valid = "xyxy", True
            elif isinstance(raw_bbox, (list, tuple)):
                fmt = "polygon" if raw_bbox and isinstance(raw_bbox[0], (list, tuple)) else "xyxy"
            score = _score_fraction(
                item.get("confidence", item.get("score", item.get("rec_score")))
            )
            source_fields = {"text": f"{prefix}.items[{index}].text"}
            if raw_bbox is not None:
                source_fields["bbox"] = f"{prefix}.items[{index}].bbox"
            self._emit_line(
                text=str(text).strip(),
                raw_text_value=None,
                fmt=fmt,
                raw_bbox=raw_bbox if isinstance(raw_bbox, (list, tuple)) else None,
                bbox_valid=bbox_valid,
                source_fields=source_fields,
                recognition_score=score,
                detection_score=None,
                array_problem=False,
                emit_blocks=emit_blocks,
            )

    def _pick_bbox(
        self,
        polys: list[Any] | None,
        boxes: list[Any] | None,
        polys_ok: bool,
        boxes_ok: bool,
        index: int,
    ) -> tuple[str | None, Any, str | None, bool]:
        if polys_ok and polys is not None and index < len(polys):
            candidate = polys[index]
            if candidate is not None:
                valid = coords.parse_polygon(candidate) is not None
                if valid or boxes is None:
                    return "polygon", candidate, "rec_polys", valid
        if boxes_ok and boxes is not None and index < len(boxes):
            candidate = boxes[index]
            if candidate is not None:
                valid = coords.parse_xyxy(candidate) is not None
                return "xyxy", candidate, "rec_boxes", valid
        return None, None, None, False

    def _emit_line(
        self,
        *,
        text: str,
        raw_text_value: str | None,
        fmt: str | None,
        raw_bbox: Any,
        bbox_valid: bool,
        source_fields: dict[str, str],
        recognition_score: float | None,
        detection_score: float | None,
        array_problem: bool,
        emit_blocks: bool,
    ) -> None:
        internal: dict[str, Any] | None = None
        coordinate_problem: str | None = None
        if not fmt:
            coordinate_problem = "coordinate_missing"
        elif not bbox_valid:
            coordinate_problem = "coordinate_invalid"
        else:
            internal, coordinate_problem = self._internal_bbox(fmt, raw_bbox)
        if coordinate_problem:
            self.warnings.append(
                "PaddleOCR coordinate rejected: "
                + coordinate_problem
                + (f" ({source_fields['bbox']})" if source_fields.get("bbox") else "")
            )
        score_status = derive_score_status(recognition_score, detection_score)
        alignment = (
            "verified"
            if (internal is not None and not array_problem and self.geometry.trusted)
            else "unverified"
        )
        provider_bbox = None
        if fmt is not None and raw_bbox is not None:
            provider_bbox = provider_bbox_dict(
                fmt=fmt,
                coordinates=raw_bbox,
                coordinate_system=_PIXEL,
                coordinate_frame=_FRAME,
                source_field=source_fields.get("bbox"),
                image_width=self.ocr_width,
                image_height=self.ocr_height,
                source_transform_id=(
                    None
                    if self.context.ocr_input_matches_render
                    and self.context.rotation == 0
                    else "paddle-ocr-input-to-source-page"
                ),
            )
        self.line_seq += 1
        page_number = self.context.page_number
        region = TextRegion(
            region_id=f"p{page_number}_paddle_line_{self.line_seq:04d}",
            page_number=page_number,
            page_number_source="caller_assigned",
            provider=self.provider,
            api_version=_API_VERSION,
            provider_stage=_STAGE_OCR,
            granularity="line",
            text=text,
            bbox=internal,
            provider_bbox=provider_bbox,
            recognition_score=recognition_score,
            detection_score=detection_score,
            score_status=score_status,
            source_fields=source_fields,
            source_asset_id=self.context.source_page_asset_id,
            provider_payload_asset_id=self.context.provider_payload_asset_id,
            alignment_status=alignment,
        )
        self.regions.append(region)
        self.provider_texts.append(text)
        if raw_text_value is not None:
            self.raw_text_parts.append(raw_text_value)
        if not emit_blocks:
            return
        block_bbox = self._page_bbox(fmt, raw_bbox) if internal is not None else None
        block_warnings: list[str] = []
        if internal is None:
            block_warnings.append(
                "PaddleOCR line did not include a usable bbox; coordinate_unverified"
            )
        elif not self.geometry.trusted:
            block_warnings.append(
                "Page geometry verification failed; provider coordinates were not mapped to page points"
            )
        elif block_bbox is None:
            block_warnings.append(
                "Provider OCR coordinates could not be mapped to verified page points"
            )
        block = {
            "block_id": "",
            "type": "paragraph",
            "text": text,
            "bbox": block_bbox,
            "reading_order": self.order,
            "confidence": recognition_score,
            "provider": self.provider,
            "warnings": block_warnings,
            "source_region": region.to_dict(),
            "recognition": self._recognition(region, raw_text=raw_text_value),
            "provider_bbox": provider_bbox,
            "source_fields": dict(source_fields),
            "alignment_status": alignment,
        }
        self.blocks.append(block)
        self.order += 1

    # ------------------------------------------------------ structure blocks
    def _append_parsing_blocks(self, pruned: dict[str, Any], prefix: str) -> None:
        raw_items = pruned.get("parsing_res_list")
        if not isinstance(raw_items, list):
            return
        pairs = [
            (index, item)
            for index, item in enumerate(raw_items)
            if isinstance(item, dict)
        ]

        def sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[int, float, int]:
            index, item = pair
            block_order = item.get("block_order")
            if isinstance(block_order, (int, float)) and not isinstance(block_order, bool):
                return (0, float(block_order), index)
            return (1, 0.0, index)

        pairs.sort(key=sort_key)
        page_number = self.context.page_number
        for index, item in pairs:
            content = item.get("block_content")
            text = str(content).strip() if content is not None else ""
            label = str(item.get("block_label") or item.get("label") or "").lower()
            block_type, heading_level = _LABEL_TYPES.get(label, ("paragraph", None))
            if not text and block_type not in {"figure", "table", "formula"}:
                continue
            raw_bbox = item.get("block_bbox")
            provider_bbox = None
            if isinstance(raw_bbox, (list, tuple)):
                provider_bbox = provider_bbox_dict(
                    fmt="xyxy",
                    coordinates=raw_bbox,
                    coordinate_system=_PIXEL,
                    coordinate_frame=_FRAME,
                    source_field=f"{prefix}.parsing_res_list[{index}].block_bbox",
                    image_width=self.ocr_width,
                    image_height=self.ocr_height,
                )
            internal, coordinate_problem = self._internal_bbox("xyxy", raw_bbox)
            if coordinate_problem:
                self.warnings.append(
                    "PaddleOCR block coordinate rejected: "
                    + coordinate_problem
                    + f" ({prefix}.parsing_res_list[{index}].block_bbox)"
                )
            if internal is not None and not self.geometry.trusted:
                self.warnings.append(
                    "PaddleOCR block coordinate is unverified because page geometry verification failed"
                )
            page_bbox = (
                self._page_bbox("xyxy", internal["coordinates"]) if internal is not None else None
            )
            source_fields = {
                "text": f"{prefix}.parsing_res_list[{index}].block_content",
                "bbox": f"{prefix}.parsing_res_list[{index}].block_bbox",
                "label": f"{prefix}.parsing_res_list[{index}].block_label",
            }
            self.block_seq += 1
            region = TextRegion(
                region_id=f"p{page_number}_paddle_block_{self.block_seq:04d}",
                page_number=page_number,
                page_number_source="caller_assigned",
                provider=self.provider,
                api_version=_API_VERSION,
                provider_stage=_STAGE_STRUCTURE,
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
                alignment_status=(
                    "verified"
                    if internal is not None and self.geometry.trusted
                    else "unverified"
                ),
            )
            self.regions.append(region)
            if text:
                self.provider_texts.append(text)
            self.structure_seen = True
            block: dict[str, Any] = {
                "block_id": "",
                "type": block_type,
                "text": None if block_type == "table" else (text or None),
                "bbox": page_bbox,
                "reading_order": self.order,
                "confidence": None,
                "provider": self.provider,
                "warnings": [],
                "source_region": region.to_dict(),
                "recognition": self._recognition(region, raw_text=None, source_kind="ocr"),
                "provider_bbox": provider_bbox,
                "source_fields": dict(source_fields),
                "alignment_status": region.alignment_status,
            }
            if heading_level is not None:
                block["heading_level"] = heading_level
            if block_type == "table":
                block["table"] = {
                    "table_id": f"p{page_number}_paddle_table{self.order}",
                    "bbox": page_bbox,
                    "row_count": 0,
                    "column_count": 0,
                    "cells": [],
                }
                block["warnings"].append(
                    "PaddleOCR table cell geometry is NOT_VERIFIED for this provider response"
                )
            if block_type == "formula":
                block["formula"] = {
                    "raw_text": text or None,
                    "latex": text or None,
                    "recognition_status": "recognized" if text else "unrecognized",
                    "bbox": page_bbox,
                }
            self.blocks.append(block)
            self.order += 1

    def _append_formula_regions(self, formula_list: list[Any], prefix: str) -> None:
        page_number = self.context.page_number
        for index, item in enumerate(formula_list):
            if not isinstance(item, dict):
                continue
            latex = item.get("rec_formula") or item.get("latex") or item.get("text")
            if latex is None or not str(latex).strip():
                continue
            raw_bbox = item.get("dt_polys") or item.get("dt_poly") or item.get("bbox")
            fmt: str | None = None
            valid = False
            if coords.parse_polygon(raw_bbox) is not None:
                fmt, valid = "polygon", True
            elif coords.parse_xyxy(raw_bbox) is not None:
                fmt, valid = "xyxy", True
            elif isinstance(raw_bbox, (list, tuple)):
                fmt = "xyxy" if len(raw_bbox) == 4 else "polygon"
            internal: dict[str, Any] | None = None
            coordinate_problem: str | None = None
            if not fmt:
                coordinate_problem = "coordinate_missing"
            elif not valid:
                coordinate_problem = "coordinate_invalid"
            else:
                internal, coordinate_problem = self._internal_bbox(fmt, raw_bbox)
            if coordinate_problem:
                self.warnings.append(
                    "PaddleOCR formula coordinate rejected: "
                    + coordinate_problem
                    + f" ({prefix}.formula_res_list[{index}].dt_polys)"
                )
            provider_bbox = None
            if fmt is not None and isinstance(raw_bbox, (list, tuple)):
                provider_bbox = provider_bbox_dict(
                    fmt=fmt,
                    coordinates=raw_bbox,
                    coordinate_system=_PIXEL,
                    coordinate_frame=_FRAME,
                    source_field=f"{prefix}.formula_res_list[{index}].dt_polys",
                    image_width=self.ocr_width,
                    image_height=self.ocr_height,
                    source_transform_id=(
                        None
                        if self.context.ocr_input_matches_render
                        and self.context.rotation == 0
                        else "paddle-ocr-input-to-source-page"
                    ),
                )
            self.formula_seq += 1
            region = TextRegion(
                region_id=f"p{page_number}_paddle_formula_{self.formula_seq:04d}",
                page_number=page_number,
                page_number_source="caller_assigned",
                provider=self.provider,
                api_version=_API_VERSION,
                provider_stage=_STAGE_STRUCTURE,
                granularity="block",
                text=str(latex).strip(),
                bbox=internal,
                provider_bbox=provider_bbox,
                recognition_score=None,
                detection_score=None,
                score_status="not_provided",
                source_fields={
                    "text": f"{prefix}.formula_res_list[{index}].rec_formula",
                    "bbox": f"{prefix}.formula_res_list[{index}].dt_polys",
                },
                source_asset_id=self.context.source_page_asset_id,
                provider_payload_asset_id=self.context.provider_payload_asset_id,
                alignment_status=(
                    "verified"
                    if internal is not None and self.geometry.trusted
                    else "unverified"
                ),
            )
            self.regions.append(region)
            self.provider_texts.append(region.text)
            self.structure_seen = True
            self.extra["formula_region_count"] = self.formula_seq

    def _collect_layout_scores(self, pruned: dict[str, Any], prefix: str) -> None:
        layout = pruned.get("layout_det_res")
        if not isinstance(layout, dict):
            return
        boxes = layout.get("boxes")
        if not isinstance(boxes, list):
            return
        entries = [
            {
                "label": box.get("label"),
                "cls_id": box.get("cls_id"),
                "score": json_safe_value(box.get("score")),
                "bbox": json_safe_value(box.get("coordinate") or box.get("bbox")),
            }
            for box in boxes
            if isinstance(box, dict)
        ]
        stored = self.internal_scores.get("layout_classification_score")
        if isinstance(stored, dict):
            stored["boxes"].extend(entries)
            stored["box_count"] = len(stored["boxes"])
            return
        self.internal_scores["layout_classification_score"] = {
            "status": "not_verified_as_ocr_score",
            "note": (
                "layout_det_res.boxes[].score is a layout classification score, "
                "never an OCR recognition or detection score"
            ),
            "source_field": f"{prefix}.layout_det_res.boxes",
            "coordinate_system": _PIXEL,
            "coordinate_frame": _FRAME,
            "box_count": len(entries),
            "boxes": entries,
        }

    # ------------------------------------------------------ markdown helpers
    def _register_markdown_block(
        self,
        block: dict[str, Any],
        text_source_field: str,
        *,
        extra_source_fields: dict[str, str] | None = None,
    ) -> None:
        page_number = self.context.page_number
        raw_text = block.get("text")
        text = str(raw_text).strip() if raw_text is not None else ""
        self.markdown_seq += 1
        source_fields = {"text": text_source_field}
        if extra_source_fields:
            source_fields.update(extra_source_fields)
        region = TextRegion(
            region_id=f"p{page_number}_paddle_markdown_{self.markdown_seq:04d}",
            page_number=page_number,
            page_number_source="caller_assigned",
            provider=self.provider,
            api_version=_API_VERSION,
            provider_stage=_STAGE_STRUCTURE,
            granularity="block",
            text=text,
            bbox=None,
            provider_bbox=None,
            recognition_score=None,
            detection_score=None,
            score_status="not_provided",
            source_fields=source_fields,
            source_asset_id=self.context.source_page_asset_id,
            provider_payload_asset_id=self.context.provider_payload_asset_id,
            alignment_status="unverified",
        )
        self.regions.append(region)
        if text:
            self.provider_texts.append(text)
        self.structure_seen = True
        block["provider"] = self.provider
        block["confidence"] = None
        block["source_region"] = region.to_dict()
        block["recognition"] = self._recognition(region, raw_text=None, source_kind="ocr")
        block["provider_bbox"] = None
        block["source_fields"] = dict(source_fields)
        block["alignment_status"] = "unverified"
        self.blocks.append(block)

    # --------------------------------------------------------------- helpers
    def _recognition(
        self, region: TextRegion, *, raw_text: str | None, source_kind: str = "ocr"
    ) -> dict[str, Any]:
        recognition: dict[str, Any] = {
            "provider": self.provider,
            "provider_stage": region.provider_stage,
            "source_kind": source_kind,
            "provider_text": region.text,
            "raw_text_available": raw_text is not None,
            "recognition_score": region.recognition_score,
            "detection_score": region.detection_score,
            "score_status": region.score_status,
            "confidence": region.recognition_score,
        }
        if raw_text is not None:
            recognition["raw_text"] = raw_text
        if self.context.provider_payload_asset_id:
            recognition["provider_payload_asset_id"] = self.context.provider_payload_asset_id
        return recognition

    def _capture_config(self, payload: dict[str, Any]) -> None:
        for key in _CONFIG_KEYS:
            if key in payload and payload[key] is not None:
                self.config[key] = json_safe_value(payload[key])

    def _capture_structure_config(self, pruned: dict[str, Any]) -> None:
        for key in _STRUCTURE_CONFIG_KEYS:
            if key in pruned and pruned[key] is not None:
                self.config[f"structure_{key}"] = json_safe_value(pruned[key])

    def _internal_bbox(
        self, fmt: str | None, raw: Any
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return the internal bbox and the reason it was rejected.

        A provider box that is not inside the OCR input image must not become
        a verified internal coordinate: the raw provider box stays in the
        provider bbox and the region is marked unverified instead.
        """

        if fmt not in {"polygon", "xyxy"} or raw is None:
            return None, "coordinate_missing"
        if fmt == "polygon":
            points = coords.parse_polygon(raw)
            if points is None:
                return None, "coordinate_invalid"
            if not coords.polygon_within_bounds(points, self.ocr_width, self.ocr_height):
                return None, "coordinate_out_of_bounds"
            return {
                "format": "polygon",
                "coordinates": points,
                "coordinate_system": _PIXEL,
                "coordinate_frame": _FRAME,
                "image_width": self.ocr_width,
                "image_height": self.ocr_height,
            }, None
        box = coords.parse_xyxy(raw)
        if box is None:
            return None, "coordinate_invalid"
        if not coords.box_within_bounds(box, self.ocr_width, self.ocr_height):
            return None, "coordinate_out_of_bounds"
        return {
            "format": "xyxy",
            "coordinates": box,
            "coordinate_system": _PIXEL,
            "coordinate_frame": _FRAME,
            "image_width": self.ocr_width,
            "image_height": self.ocr_height,
        }, None

    def _page_bbox(self, fmt: str | None, raw: Any) -> list[float] | None:
        if fmt not in {"polygon", "xyxy"} or raw is None:
            return None
        if not self.geometry.trusted:
            return None
        xyxy = coords.bbox_coordinates(fmt, raw)
        if xyxy is None:
            return None
        return coords.pixel_box_to_page_points(
            xyxy,
            pixel_width=self.ocr_width,
            pixel_height=self.ocr_height,
            page_width=self.context.page_width_pt,
            page_height=self.context.page_height_pt,
            rotation=self.context.rotation,
        )

    # ----------------------------------------------------------------- output
    def build_result(self, adapter_name: str, adapter_version: str) -> AdapterResult:
        mapped_assets = set(self.context.asset_path_map.values())
        existing_assets = {block.get("asset_id") for block in self.blocks if block.get("asset_id")}
        for asset_id in sorted(mapped_assets - existing_assets):
            block = markdown_block(
                self.context.page_number,
                self.provider,
                self.order,
                "",
                "figure",
                asset_id=asset_id,
                warnings=["PaddleOCR output image does not include a mappable source coordinate"],
            )
            self._register_markdown_block(
                block,
                "result.layoutParsingResults[].markdown.images",
                extra_source_fields={"asset_id": "result.layoutParsingResults[].markdown.images"},
            )
            self.order += 1
        blocks = deduplicate_blocks(self.blocks)
        for index, block in enumerate(blocks, start=1):
            block["reading_order"] = index
            block["block_id"] = f"p{self.context.page_number}_paddle_b{index}"
        if not blocks:
            self.warnings.append(
                "PaddleOCR job completed but no text or structure blocks were recoverable"
            )
        stage = _STAGE_STRUCTURE if self.structure_seen else _STAGE_OCR
        raw_text = "\n".join(self.raw_text_parts) if self.raw_text_parts else None
        return AdapterResult(
            provider=self.provider,
            adapter_name=adapter_name,
            adapter_version=adapter_version,
            provider_version=None,
            api_version=_API_VERSION,
            model=None,
            provider_stage=stage,
            page_number=self.context.page_number,
            page_number_source="caller_assigned",
            raw_text=raw_text,
            provider_text=list(self.provider_texts),
            regions=list(self.regions),
            blocks=blocks,
            raw_payload_asset_id=self.context.provider_payload_asset_id,
            raw_payload_sha256=None,
            raw_payload_bytes=None,
            provider_config=dict(self.config),
            provider_internal_scores=dict(self.internal_scores) or None,
            extra=dict(self.extra),
            warnings=list(self.warnings),
            status="success" if blocks else "partial",
        )
