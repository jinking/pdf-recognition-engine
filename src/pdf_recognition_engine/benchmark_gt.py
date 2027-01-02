"""Ground-truth loading for the V1.2 OCR_Test_Set_V1 benchmark.

The test set has heterogeneous annotations (block text, layout regions, table
HTML, formula LaTeX).  This module normalises them into one read-only view;
it never invents missing annotations and marks unavailable pages explicitly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

UNAVAILABLE_STATUSES = {"unavailable", "not_provided", "missing", "unknown"}


@dataclass
class GroundTruthBlock:
    block_type: str
    text: str | None = None
    bbox_pt: list[float] | None = None
    reading_order: int | None = None
    ignore: bool = False
    latex: str | None = None
    html: str | None = None


@dataclass
class GroundTruthPage:
    page_number: int
    annotation_status: str
    text_blocks: list[GroundTruthBlock] = field(default_factory=list)
    tables: list[GroundTruthBlock] = field(default_factory=list)
    formulas: list[GroundTruthBlock] = field(default_factory=list)
    page_size_pt: list[float] | None = None

    @property
    def usable(self) -> bool:
        return self.annotation_status not in UNAVAILABLE_STATUSES


@dataclass
class SampleGroundTruth:
    sample_id: str | None
    status: str
    coverage: str | None
    unavailable_reason: str | None
    pages: dict[int, GroundTruthPage] = field(default_factory=dict)
    raw_status: dict[str, Any] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.status not in UNAVAILABLE_STATUSES and bool(self.pages)

    @property
    def usable_pages(self) -> list[GroundTruthPage]:
        return [page for _, page in sorted(self.pages.items()) if page.usable]

    @property
    def gt_source(self) -> str | None:
        """Provenance of the annotation, reported alongside every metric."""

        value = self.raw_status.get("ground_truth_source")
        return str(value) if value else None

    @property
    def has_text_reference(self) -> bool:
        return any(
            block.text and not block.ignore
            for page in self.usable_pages
            for block in page.text_blocks
        )

    @property
    def has_table_reference(self) -> bool:
        return any(page.tables for page in self.usable_pages)

    @property
    def has_table_structure_reference(self) -> bool:
        return any(
            block.html and block.html.strip()
            for page in self.usable_pages
            for block in page.tables
        )

    @property
    def has_formula_reference(self) -> bool:
        return any(page.formulas for page in self.usable_pages)

    @property
    def has_formula_latex_reference(self) -> bool:
        return any(
            block.latex and block.latex.strip()
            for page in self.usable_pages
            for block in page.formulas
        )

    @property
    def has_reading_order_reference(self) -> bool:
        for page in self.usable_pages:
            if any(block.reading_order is not None for block in page.text_blocks):
                return True
        return False


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _bbox_pt(item: dict[str, Any]) -> list[float] | None:
    candidate = item.get("bbox_pt")
    if not isinstance(candidate, list) or len(candidate) < 4:
        candidate = item.get("bbox")
    if not isinstance(candidate, list) or len(candidate) < 4:
        return None
    try:
        values = [float(item_value) for item_value in candidate[:4]]
    except (TypeError, ValueError):
        return None
    return values


def _reading_order(item: dict[str, Any]) -> int | None:
    value = item.get("reading_order")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _block(item: dict[str, Any], default_type: str) -> GroundTruthBlock:
    text = item.get("text")
    latex = item.get("latex")
    html = item.get("html")
    return GroundTruthBlock(
        block_type=str(item.get("block_type") or default_type),
        text=text if isinstance(text, str) else None,
        bbox_pt=_bbox_pt(item),
        reading_order=_reading_order(item),
        ignore=bool(item.get("ignore", False)),
        latex=latex if isinstance(latex, str) else None,
        html=html if isinstance(html, str) else None,
    )


def _blocks(value: Any, default_type: str) -> list[GroundTruthBlock]:
    if not isinstance(value, list):
        return []
    return [_block(item, default_type) for item in value if isinstance(item, dict)]


def _page_size(page: dict[str, Any]) -> list[float] | None:
    space = page.get("coordinate_space")
    if isinstance(space, dict):
        page_pt = space.get("page_pt")
        if isinstance(page_pt, list) and len(page_pt) >= 2:
            try:
                return [float(page_pt[0]), float(page_pt[1])]
            except (TypeError, ValueError):
                pass
    direct = page.get("page_pt")
    if isinstance(direct, list) and len(direct) >= 2:
        try:
            return [float(direct[0]), float(direct[1])]
        except (TypeError, ValueError):
            pass
    return None


def _reference_pages(text_data: Any) -> list[dict[str, Any]]:
    if isinstance(text_data, list):
        return [item for item in text_data if isinstance(item, dict)]
    if isinstance(text_data, dict):
        if "pages" in text_data and isinstance(text_data["pages"], list):
            return [item for item in text_data["pages"] if isinstance(item, dict)]
        if "page_number" in text_data:
            return [text_data]
        # Some OmniDocBench-derived annotations are a single page object
        # without a ``page_number`` key; it is page 1 by construction.
        if any(key in text_data for key in ("text_blocks", "tables", "formulas")):
            return [{**text_data, "page_number": 1}]
    return []


def load_sample_ground_truth(ground_truth_dir: str | Path) -> SampleGroundTruth:
    """Load one ``ground_truth/NN`` directory without guessing missing data."""

    gt_dir = Path(ground_truth_dir)
    annotation = _read_json(gt_dir / "annotation_status.json") or {}
    status = str(annotation.get("ground_truth_status") or "not_provided")
    coverage = annotation.get("coverage") if isinstance(annotation.get("coverage"), str) else None
    unavailable_reason = None
    if status in UNAVAILABLE_STATUSES:
        unavailable_reason = coverage or "Ground truth annotations are unavailable for this sample"
    sample = SampleGroundTruth(
        sample_id=str(annotation.get("sample_id")) if annotation.get("sample_id") else None,
        status=status,
        coverage=coverage,
        unavailable_reason=unavailable_reason,
        raw_status=annotation,
    )
    if status in UNAVAILABLE_STATUSES:
        return sample

    pages_data = _reference_pages(_read_json(gt_dir / "text.json"))
    for page in pages_data:
        page_number = page.get("page_number")
        if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
            continue
        page_status = str(page.get("annotation_status") or status)
        sample.pages[page_number] = GroundTruthPage(
            page_number=page_number,
            annotation_status=page_status,
            text_blocks=_blocks(page.get("text_blocks"), "text_block"),
            tables=_blocks(page.get("tables"), "table"),
            formulas=_blocks(page.get("formulas"), "formula"),
            page_size_pt=_page_size(page),
        )
    if not sample.pages and sample.status not in UNAVAILABLE_STATUSES:
        sample.unavailable_reason = "No page-level reference data was found in text.json"
    return sample
