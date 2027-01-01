"""Non-OCR page feature analysis with explicit provenance."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PIL import Image

FEATURE_VERSION = "1.3.0"
_FORMULA_RE = re.compile(r"(?:\\(?:frac|sqrt|sum|int)|[∑∫√≤≥≠≈±]|\b\w+\s*[=<>]\s*[-+\w])")


def analyze_pdf_page(page: Any) -> dict[str, Any]:
    """Calculate text, image, layout, and quality signals without OCR."""
    page_width = float(page.cropbox.width)
    page_height = float(page.cropbox.height)
    page_area = max(page_width * page_height, 1.0)
    page_dict = page.get_text("dict", sort=True)
    text_blocks: list[dict[str, Any]] = []
    texts: list[str] = []
    text_line_boxes: list[list[float]] = []
    chars = 0
    for block in page_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        spans = [span for line in block.get("lines", []) for span in line.get("spans", [])]
        text = "\n".join("".join(span.get("text", "") for span in line.get("spans", [])) for line in block.get("lines", []))
        if not text.strip():
            continue
        bbox = _clip_bbox(block.get("bbox"), page_width, page_height)
        chars += len(text)
        texts.append(text.strip())
        text_blocks.append({"text": text, "bbox": bbox, "spans": spans})
        for line in block.get("lines", []):
            line_bbox = _clip_bbox(line.get("bbox"), page_width, page_height)
            if line_bbox:
                text_line_boxes.append(line_bbox)

    all_text = "\n".join(texts)
    replacement_count = all_text.count("\ufffd")
    invalid_count = sum(1 for char in all_text if char == "\ufffd" or (ord(char) < 32 and char not in "\n\r\t"))
    replacement_ratio = replacement_count / max(chars, 1)
    decode_error_ratio = invalid_count / max(chars, 1)
    valid_bbox_count = sum(1 for item in text_blocks if item["bbox"] is not None)
    valid_text_block_ratio = valid_bbox_count / max(len(text_blocks), 1)
    out_of_page_bbox_ratio = sum(1 for item in text_blocks if item["bbox"] is None) / max(len(text_blocks), 1)
    duplicate_text_ratio = _duplicate_ratio(texts)
    overlap_ratio = _overlap_ratio([item["bbox"] for item in text_blocks if item["bbox"]])

    image_boxes = _image_boxes(page, page_width, page_height)
    image_coverage = min(1.0, _union_area(image_boxes) / page_area)
    text_density = chars / page_area * 1000.0
    columns = _column_count(text_line_boxes, page_width)
    table_count, table_complexity = _table_candidates(page)
    formula_match_count = len(_FORMULA_RE.findall(all_text))
    formula_density = formula_match_count / max(chars, 1)
    image_text_overlap_count = sum(
        1 for text_block in text_blocks if any(_intersection(text_block["bbox"], box) > 0 for box in image_boxes)
    )
    mixed_layout = bool(image_boxes and text_blocks and image_text_overlap_count)
    hidden_text = bool(image_coverage >= 0.45 and chars >= 30)

    quality_components = {
        "character_support": min(1.0, chars / 80.0),
        "replacement_characters": max(0.0, 1.0 - replacement_ratio * 5.0),
        "decode_errors": max(0.0, 1.0 - decode_error_ratio * 5.0),
        "valid_bboxes": valid_text_block_ratio,
        "nonduplicate_text": max(0.0, 1.0 - duplicate_text_ratio),
    }
    native_quality = (
        0.20 * quality_components["character_support"]
        + 0.20 * quality_components["replacement_characters"]
        + 0.20 * quality_components["decode_errors"]
        + 0.25 * quality_components["valid_bboxes"]
        + 0.15 * quality_components["nonduplicate_text"]
    )
    native_passes = (
        chars >= 20
        and native_quality >= 0.80
        and replacement_ratio <= 0.02
        and valid_text_block_ratio >= 0.90
        and duplicate_text_ratio <= 0.15
        and image_coverage < 0.80
    )
    source_type = _source_type(chars, image_coverage, mixed_layout)

    score_parts = {
        "multi_column": 20 if columns >= 2 else 0,
        "complex_table": 25 if table_complexity >= 2 else (10 if table_count else 0),
        "formula_dense": 20 if formula_density >= 0.04 and formula_match_count >= 3 else 0,
        "image_text_mix": 15 if mixed_layout else 0,
        "reading_order_ambiguous": 20 if columns >= 2 or overlap_ratio > 0.20 else 0,
    }
    complexity = min(100, sum(score_parts.values()))
    return {
        "feature_version": FEATURE_VERSION,
        "source_type": source_type,
        "extractable_char_count": chars,
        "replacement_char_ratio": replacement_ratio,
        "decode_error_ratio": decode_error_ratio,
        "valid_text_block_ratio": valid_text_block_ratio,
        "out_of_page_bbox_ratio": out_of_page_bbox_ratio,
        "overlapping_text_ratio": overlap_ratio,
        "duplicate_text_ratio": duplicate_text_ratio,
        "image_coverage_ratio": image_coverage,
        "image_count": len(image_boxes),
        "text_density": text_density,
        "text_block_count": len(text_blocks),
        "native_text_quality": native_quality,
        "native_text_quality_components": quality_components,
        "native_text_passes": native_passes,
        "hidden_text_layer_suspected": hidden_text,
        "column_count_candidate": columns,
        "table_candidate_count": table_count,
        "table_complexity_candidate": table_complexity,
        "formula_candidate_count": formula_match_count,
        "formula_density": formula_density,
        "image_text_overlap_count": image_text_overlap_count,
        "mixed_layout_candidate": mixed_layout,
        "reading_order_risk": columns >= 2 or overlap_ratio > 0.20,
        "layout_complexity_score": complexity,
        "layout_score_components": score_parts,
        "feature_sources": {
            "text": "PyMuPDF page.get_text('dict', sort=True); Unicode and bbox checks",
            "images": "PyMuPDF page.get_images() and page.get_image_rects(); rectangle union area",
            "columns": "text-line horizontal-center clustering heuristic",
            "tables": "PyMuPDF page.find_tables() candidate count and extracted row/column counts",
            "formula": "regex over native text symbols and common operator patterns; not formula recognition",
            "mixed_layout": "intersection of native text block boxes and embedded image boxes",
            "quality": "uncalibrated engineering heuristic; not an accuracy score",
        },
        "unimplemented_features": [
            "cross_page_table_linking",
            "image_only_column_detection",
            "image_only_formula_detection",
            "semantic_reading_order_ground_truth",
        ],
    }


def analyze_image_page(
    width_px: int,
    height_px: int,
    image_path: str | Path | None = None,
    *,
    source_type: str = "image",
) -> dict[str, Any]:
    """Measure coarse raster layout and fraction-like visual cues without OCR."""
    raster = _analyze_raster(Path(image_path)) if image_path is not None else None
    ink_coverage = raster["ink_coverage_ratio"] if raster else None
    line_bands = raster["line_band_count"] if raster else None
    fraction_candidates = raster["fraction_visual_candidate_count"] if raster else None
    columns = raster["column_count_candidate"] if raster else None
    tall_regions = raster["tall_region_band_count"] if raster else None
    score_parts = {
        "fraction_visual_candidates": (
            30 if fraction_candidates is not None and fraction_candidates >= 3
            else 0
        ),
        "multiple_visual_columns": 20 if columns is not None and columns >= 2 else 0,
        "dense_raster_content": (
            15 if ink_coverage is not None and ink_coverage >= 0.045
            else 8 if ink_coverage is not None and ink_coverage >= 0.025
            else 0
        ),
        "many_text_line_bands": (
            10 if line_bands is not None and line_bands >= 18
            else 5 if line_bands is not None and line_bands >= 10
            else 0
        ),
        "irregular_vertical_regions": 10 if tall_regions is not None and tall_regions >= 3 else 0,
    }
    complexity = min(100, sum(score_parts.values()))
    return {
        "feature_version": FEATURE_VERSION,
        "source_type": source_type,
        "extractable_char_count": 0,
        "replacement_char_ratio": 0.0,
        "decode_error_ratio": 0.0,
        "valid_text_block_ratio": 0.0,
        "out_of_page_bbox_ratio": 0.0,
        "overlapping_text_ratio": 0.0,
        "duplicate_text_ratio": 0.0,
        "image_coverage_ratio": 1.0,
        "image_count": 1,
        "text_density": 0.0,
        "text_block_count": 0,
        "native_text_quality": 0.0,
        "native_text_quality_components": {},
        "native_text_passes": False,
        "hidden_text_layer_suspected": False,
        "column_count_candidate": columns,
        "table_candidate_count": None,
        "table_complexity_candidate": None,
        "formula_candidate_count": None,
        "formula_visual_candidate_count": fraction_candidates,
        "formula_density": None,
        "image_text_overlap_count": None,
        "mixed_layout_candidate": None,
        "reading_order_risk": None,
        "layout_complexity_score": complexity,
        "layout_score_components": score_parts,
        "visual_ink_coverage_ratio": ink_coverage,
        "visual_line_band_count": line_bands,
        "visual_tall_region_band_count": tall_regions,
        "feature_sources": {
            "image": (
                f"normalized input bitmap dimensions {width_px}x{height_px}; "
                "Pillow grayscale projections and run-length component heuristics; no OCR"
                if raster
                else f"normalized input bitmap dimensions {width_px}x{height_px}; raster path unavailable"
            )
        },
        "unimplemented_features": [
            "image_only_table_detection",
            "image_only_reading_order_detection",
            "semantic_formula_recognition",
        ],
    }


def merge_scanned_pdf_features(
    pdf_features: dict[str, Any], image_features: dict[str, Any]
) -> dict[str, Any]:
    """Combine native PDF checks with raster-only layout cues for scanned pages."""
    merged = dict(pdf_features)
    for key in (
        "column_count_candidate",
        "formula_visual_candidate_count",
        "layout_complexity_score",
        "layout_score_components",
        "visual_ink_coverage_ratio",
        "visual_line_band_count",
        "visual_tall_region_band_count",
    ):
        merged[key] = image_features.get(key)
    merged["feature_version"] = image_features["feature_version"]
    merged["feature_sources"] = {
        **pdf_features.get("feature_sources", {}),
        **image_features.get("feature_sources", {}),
    }
    merged["unimplemented_features"] = list(
        dict.fromkeys(
            [
                item
                for item in pdf_features.get("unimplemented_features", [])
                if item not in {"image_only_column_detection", "image_only_formula_detection"}
            ]
            + image_features.get("unimplemented_features", [])
        )
    )
    return merged


def _analyze_raster(image_path: Path) -> dict[str, Any]:
    with Image.open(image_path) as source:
        image = source.convert("L")
        image.thumbnail((960, 1400))
        width, height = image.size
        pixels = image.load()

        row_ink: list[int] = []
        column_ink = [0] * width
        parent: list[int] = []
        component_stats: list[list[int]] = []
        previous_runs: list[tuple[int, int, int]] = []
        total_ink = 0
        threshold = 205

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left: int, right: int) -> None:
            left_root, right_root = find(left), find(right)
            if left_root == right_root:
                return
            parent[right_root] = left_root
            left_stats, right_stats = component_stats[left_root], component_stats[right_root]
            left_stats[0] = min(left_stats[0], right_stats[0])
            left_stats[1] = max(left_stats[1], right_stats[1])
            left_stats[2] = min(left_stats[2], right_stats[2])
            left_stats[3] = max(left_stats[3], right_stats[3])
            left_stats[4] += right_stats[4]

        for y in range(height):
            runs: list[tuple[int, int, int]] = []
            x = 0
            row_count = 0
            while x < width:
                if pixels[x, y] >= threshold:
                    x += 1
                    continue
                x0 = x
                while x < width and pixels[x, y] < threshold:
                    total_ink += 1
                    row_count += 1
                    if int(height * 0.08) <= y < int(height * 0.92):
                        column_ink[x] += 1
                    x += 1
                index = len(parent)
                parent.append(index)
                component_stats.append([x0, x - 1, y, y, x - x0])
                runs.append((x0, x - 1, index))
            for x0, x1, index in runs:
                for previous_x0, previous_x1, previous_index in previous_runs:
                    if previous_x1 < x0 - 1:
                        continue
                    if previous_x0 > x1 + 1:
                        break
                    union(index, previous_index)
            row_ink.append(row_count)
            previous_runs = runs

        active_rows = [count >= max(3, int(width * 0.002)) for count in row_ink]
        bands = _active_bands(active_rows, allowed_gap=2)
        typical_band_height = _median(
            [end - start + 1 for start, end in bands if end - start + 1 <= max(8, height * 0.08)]
        )
        tall_region_count = (
            sum(1 for start, end in bands if end - start + 1 >= typical_band_height * 1.5)
            if typical_band_height
            else 0
        )
        columns = _raster_column_count(column_ink, height)

        components: dict[int, list[int]] = {}
        for index, stats in enumerate(component_stats):
            root = find(index)
            if root not in components:
                components[root] = stats.copy()
        fraction_candidates = _fraction_visual_candidates(
            pixels, width, height, components.values(), threshold
        )

        return {
            "ink_coverage_ratio": total_ink / max(width * height, 1),
            "line_band_count": len(bands),
            "column_count_candidate": columns,
            "tall_region_band_count": tall_region_count,
            "fraction_visual_candidate_count": fraction_candidates,
        }


def _active_bands(active: list[bool], allowed_gap: int) -> list[tuple[int, int]]:
    bands: list[tuple[int, int]] = []
    start: int | None = None
    last_active: int | None = None
    for index, value in enumerate(active):
        if value:
            if start is None:
                start = index
            last_active = index
        elif start is not None and last_active is not None and index - last_active > allowed_gap:
            bands.append((start, last_active))
            start = last_active = None
    if start is not None and last_active is not None:
        bands.append((start, last_active))
    return bands


def _median(values: list[int]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _raster_column_count(column_ink: list[int], height: int) -> int | None:
    if not column_ink:
        return None
    width = len(column_ink)
    threshold = max(3, int(height * 0.84 * 0.0025))
    active = [value >= threshold for value in column_ink]
    bands = _active_bands(active, allowed_gap=3)
    broad_bands = [band for band in bands if band[1] - band[0] + 1 >= width * 0.12]
    return max(1, len(broad_bands)) if broad_bands else None


def _fraction_visual_candidates(
    pixels: Any,
    width: int,
    height: int,
    components: Any,
    threshold: int,
) -> int:
    possible: list[tuple[int, int, int]] = []
    # Ordinary printed glyphs contain many short horizontal strokes. Requiring
    # a fraction bar to span a larger share of the page avoids promoting those
    # strokes to formula evidence on dense Chinese text scans.
    minimum_width = max(8, int(width * 0.025))
    maximum_width = int(width * 0.14)
    for x0, x1, y0, y1, area in components:
        component_width = x1 - x0 + 1
        component_height = y1 - y0 + 1
        if not (
            minimum_width <= component_width <= maximum_width
            and component_height <= 2
            and area >= component_width * 0.75
        ):
            continue
        window_x0, window_x1 = max(0, x0 - 3), min(width, x1 + 4)
        above = sum(
            pixels[x, y] < threshold
            for y in range(max(0, y0 - 16), max(0, y0 - 2))
            for x in range(window_x0, window_x1)
        )
        below = sum(
            pixels[x, y] < threshold
            for y in range(min(height, y1 + 3), min(height, y1 + 17))
            for x in range(window_x0, window_x1)
        )
        if above >= 8 and below >= 8:
            possible.append((x0, x1, y0))

    unique: list[tuple[int, int, int]] = []
    for candidate in sorted(possible, key=lambda item: (item[2], item[0])):
        if any(
            abs(existing_y - candidate[2]) <= 2
            and candidate[0] <= existing_x1 + 3
            and existing_x0 <= candidate[1] + 3
            for existing_x0, existing_x1, existing_y in unique[-8:]
        ):
            continue
        unique.append(candidate)
    return len(unique)


def _source_type(chars: int, image_coverage: float, mixed_layout: bool) -> str:
    if chars >= 20 and mixed_layout:
        return "hybrid"
    if chars >= 20 and image_coverage < 0.45:
        return "native_pdf"
    if chars >= 20:
        return "hybrid"
    return "scanned_pdf"


def _clip_bbox(bbox: Any, width: float, height: float) -> list[float] | None:
    if not bbox or len(bbox) < 4:
        return None
    x0, y0, x1, y1 = (float(value) for value in bbox[:4])
    clipped = [max(0.0, x0), max(0.0, y0), min(width, x1), min(height, y1)]
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return None
    return clipped


def _image_boxes(page: Any, width: float, height: float) -> list[list[float]]:
    boxes = []
    for image in page.get_images(full=True):
        xref = image[0]
        try:
            rectangles = page.get_image_rects(xref)
        except Exception:
            continue
        for rect in rectangles:
            box = _clip_bbox((rect.x0, rect.y0, rect.x1, rect.y1), width, height)
            if box:
                boxes.append(box)
    return boxes


def _union_area(boxes: list[list[float]]) -> float:
    if not boxes:
        return 0.0
    x_edges = sorted({edge for box in boxes for edge in (box[0], box[2])})
    area = 0.0
    for x0, x1 in zip(x_edges, x_edges[1:]):
        if x1 <= x0:
            continue
        mid = (x0 + x1) / 2.0
        intervals = sorted((box[1], box[3]) for box in boxes if box[0] < mid < box[2])
        if not intervals:
            continue
        covered = 0.0
        low, high = intervals[0]
        for start, end in intervals[1:]:
            if start <= high:
                high = max(high, end)
            else:
                covered += max(0.0, high - low)
                low, high = start, end
        covered += max(0.0, high - low)
        area += (x1 - x0) * covered
    return area


def _duplicate_ratio(texts: list[str]) -> float:
    normalized = [" ".join(text.split()) for text in texts if text.strip()]
    if not normalized:
        return 0.0
    return 1.0 - len(set(normalized)) / len(normalized)


def _intersection(left: list[float], right: list[float]) -> float:
    width = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    height = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    return width * height


def _overlap_ratio(boxes: list[list[float]]) -> float:
    if len(boxes) < 2:
        return 0.0
    overlapped = 0
    compared = 0
    for index, box in enumerate(boxes):
        for other in boxes[index + 1 :]:
            compared += 1
            min_area = min((box[2] - box[0]) * (box[3] - box[1]), (other[2] - other[0]) * (other[3] - other[1]))
            if min_area > 0 and _intersection(box, other) / min_area > 0.10:
                overlapped += 1
    return overlapped / max(compared, 1)


def _column_count(boxes: list[list[float]], page_width: float) -> int:
    centers = sorted((box[0] + box[2]) / 2.0 for box in boxes)
    clusters: list[list[float]] = []
    for center in centers:
        if not clusters or center - sum(clusters[-1]) / len(clusters[-1]) > page_width * 0.16:
            clusters.append([center])
        else:
            clusters[-1].append(center)
    robust = [cluster for cluster in clusters if len(cluster) >= 3]
    return len(robust) if robust else (1 if boxes else 0)


def _table_candidates(page: Any) -> tuple[int, int]:
    try:
        found = page.find_tables()
        tables = list(found.tables)
    except Exception:
        return 0, 0
    complexity = 0
    for table in tables:
        try:
            rows = table.extract()
            row_count = len(rows)
            column_count = max((len(row) for row in rows), default=0)
            if row_count > 1 and column_count > 1:
                complexity = max(complexity, int(row_count >= 8) + int(column_count >= 5))
        except Exception:
            continue
    return len(tables), complexity
