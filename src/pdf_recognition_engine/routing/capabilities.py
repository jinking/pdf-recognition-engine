"""Declared provider capabilities used by capability-aware routing.

Every declaration is backed by an adapter code path and/or real benchmark
evidence.  Capabilities are never inferred from a provider's name and an
unknown route declares nothing (the router therefore never escalates to it).

Route names are the engine's execution routes; the vendor name is the provider
adapter that implements them.  ``paddle_text_ocr`` and ``paddle_structure`` are
two task modes of the same PaddleOCR adapter with different, separately
verified outputs.
"""

from __future__ import annotations

from dataclasses import dataclass

TEXT_RECOGNITION = "text_recognition"
TABLE_STRUCTURE = "table_structure"
FORMULA_RECOGNITION = "formula_recognition"
READING_ORDER = "reading_order"
LAYOUT_DETECTION = "layout_detection"
COORDINATE_EXTRACTION = "coordinate_extraction"

CAPABILITIES: tuple[str, ...] = (
    TEXT_RECOGNITION,
    TABLE_STRUCTURE,
    FORMULA_RECOGNITION,
    READING_ORDER,
    LAYOUT_DETECTION,
    COORDINATE_EXTRACTION,
)


@dataclass(frozen=True)
class CapabilityDeclaration:
    route: str
    vendor: str
    capabilities: frozenset[str]
    evidence: tuple[str, ...]
    limitations: tuple[str, ...] = ()


CAPABILITY_DECLARATIONS: dict[str, CapabilityDeclaration] = {
    "native_pdf": CapabilityDeclaration(
        route="native_pdf",
        vendor="pymupdf",
        capabilities=frozenset(
            {TEXT_RECOGNITION, TABLE_STRUCTURE, READING_ORDER, COORDINATE_EXTRACTION}
        ),
        evidence=(
            "native_pdf.extract_native_page: PyMuPDF text extraction with page-point bboxes",
            "native_pdf.extract_native_page: page.find_tables() plus pdfplumber table fallback fills table cells",
            "native_pdf.extract_native_page: column-aware reading order assignment",
        ),
        limitations=(
            "No formula recognition; no layout detection beyond font-size heading heuristics",
        ),
    ),
    "pdfplumber": CapabilityDeclaration(
        route="pdfplumber",
        vendor="pdfplumber",
        capabilities=frozenset({TEXT_RECOGNITION, TABLE_STRUCTURE, COORDINATE_EXTRACTION}),
        evidence=(
            "native_pdf._extract_pdfplumber_tables: pdfplumber table extraction fallback",
        ),
        limitations=("Only reached as the native table fallback; no formula/layout capability",),
    ),
    "paddle_text_ocr": CapabilityDeclaration(
        route="paddle_text_ocr",
        vendor="paddleocr",
        capabilities=frozenset({TEXT_RECOGNITION, COORDINATE_EXTRACTION}),
        evidence=(
            "paddle_v2.PaddleAIStudioJobsV2Adapter: PP-OCR line output mapped to paragraph blocks with boxes",
            "V1.2 OCR_Test_Set_V1 paddle_only runs: 31 pages produced paragraph blocks with bboxes only",
        ),
        limitations=(
            "No table structure recovery; no formula blocks; no verified multi-column reading order",
        ),
    ),
    "paddle_structure": CapabilityDeclaration(
        route="paddle_structure",
        vendor="paddleocr",
        capabilities=frozenset({TEXT_RECOGNITION, LAYOUT_DETECTION, COORDINATE_EXTRACTION}),
        evidence=(
            "paddle_v2.PaddleAIStudioJobsV2Adapter: PP-StructureV3 layoutParsingResults mapped to typed blocks",
            "tests/unit/test_paddle_v2_adapter.py: layout labels -> heading/paragraph/figure blocks",
        ),
        limitations=(
            "table_structure is NOT declared: table_res_list cell geometry was never verified by any real response; "
            "table blocks carry empty cells (tests/unit/test_paddle_v2_adapter.py::test_structure_table_res_list_is_never_reported_as_supported)",
            "formula_recognition is NOT declared: formula_res_list is only registered as a region, never recovered as a formula block "
            "(tests/unit/test_paddle_v2_adapter.py::test_structure_formula_region_is_registered_without_becoming_a_block)",
            "reading_order is NOT declared: no verified column-major reading order",
        ),
    ),
    "mineru_vlm": CapabilityDeclaration(
        route="mineru_vlm",
        vendor="mineru",
        capabilities=frozenset(
            {
                TEXT_RECOGNITION,
                TABLE_STRUCTURE,
                FORMULA_RECOGNITION,
                READING_ORDER,
                LAYOUT_DETECTION,
                COORDINATE_EXTRACTION,
            }
        ),
        evidence=(
            "mineru_v4.MinerUCloudV4Adapter: content_list_v2 typed blocks (heading/paragraph/table/figure/formula) with bboxes",
            "mineru_v4: HTML table_body parsed into rows/cells; V1.2 mineru_only runs produced 22 table blocks with non-empty cells",
            "mineru_v4: formula blocks mapped with LaTeX payload",
            "mineru_v4: explicit reading_order assigned from middle-json/content-list order",
            "V1.2 OCR_Test_Set_V1 mineru_only runs: 31 pages with typed layout blocks",
        ),
        limitations=(
            "Formula support is adapter-verified, but real OCR_Test_Set_V1 runs returned 0 formula blocks; "
            "formula recovery by MinerU has no positive benchmark evidence yet",
            "Table cell geometry is NOT_VERIFIED; only block-level bbox is treated as coordinate evidence",
        ),
    ),
}

# Pseudo routes are not providers and declare no callable capability.
NON_PROVIDER_ROUTES = frozenset({"mixed"})


def capability_declaration(route: str) -> CapabilityDeclaration | None:
    return CAPABILITY_DECLARATIONS.get(route)


def provider_capabilities(route: str) -> frozenset[str]:
    """Return declared capabilities for a route; unknown routes declare none."""

    declaration = CAPABILITY_DECLARATIONS.get(route)
    return declaration.capabilities if declaration else frozenset()


def missing_capabilities(route: str, required: frozenset[str] | set[str]) -> tuple[str, ...]:
    return tuple(sorted(set(required) - set(provider_capabilities(route))))


def route_supports_capabilities(route: str, required: frozenset[str] | set[str]) -> bool:
    required_set = set(required)
    if not required_set:
        return False
    return required_set <= set(provider_capabilities(route))


def capability_matrix() -> dict[str, dict[str, object]]:
    """JSON-serialisable declaration table for reports and documentation."""

    return {
        route: {
            "vendor": declaration.vendor,
            "capabilities": sorted(declaration.capabilities),
            "evidence": list(declaration.evidence),
            "limitations": list(declaration.limitations),
        }
        for route, declaration in CAPABILITY_DECLARATIONS.items()
    }
