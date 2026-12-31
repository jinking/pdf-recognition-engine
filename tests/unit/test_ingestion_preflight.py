from __future__ import annotations

from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw

from pdf_recognition_engine.ingestion import InputError, ingest_file
from pdf_recognition_engine.preflight import analyze_image_page, analyze_pdf_page
from pdf_recognition_engine.routing import route_page
from pdf_recognition_engine.utils import sha256_file


def make_native_pdf(path: Path, pages: int = 1) -> None:
    document = fitz.open()
    for page_number in range(pages):
        page = document.new_page(width=420, height=600)
        page.insert_text((48, 70), f"Native page {page_number + 1}: readable source text.", fontsize=14)
        page.insert_text((48, 120), "Second paragraph with stable geometry and punctuation.", fontsize=11)
    document.save(path)
    document.close()


def make_scanned_pdf(path: Path) -> None:
    image_path = path.with_suffix(".png")
    Image.new("RGB", (400, 600), "white").save(image_path)
    document = fitz.open()
    page = document.new_page(width=400, height=600)
    page.insert_image(page.rect, filename=str(image_path))
    document.save(path)
    document.close()
    image_path.unlink()


def test_native_pdf_split_render_hash_and_source_preservation(tmp_path: Path) -> None:
    source = tmp_path / "native.pdf"
    make_native_pdf(source, pages=2)
    source_hash = sha256_file(source)

    result = ingest_file(source, tmp_path / "work", render_dpi=144)

    assert result.source_type == "pdf"
    assert len(result.pages) == 2
    assert result.pages[0].page_width == 420
    assert result.pages[0].page_height == 600
    assert result.pages[0].pixel_width == 840
    assert result.pages[0].pixel_height == 1200
    assert result.pages[0].image_path.exists()
    assert result.source_sha256 == source_hash
    assert sha256_file(source) == source_hash


def test_scanned_pdf_is_detected_without_ocr(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scanned_pdf(source)
    result = ingest_file(source, tmp_path / "work")
    document = fitz.open(source)
    try:
        features = analyze_pdf_page(document[0])
    finally:
        document.close()

    assert len(result.pages) == 1
    assert features["extractable_char_count"] == 0
    assert features["image_coverage_ratio"] > 0.90
    assert features["source_type"] == "scanned_pdf"
    assert "image_only_formula_detection" in features["unimplemented_features"]


def test_native_preflight_reports_feature_sources_and_columns(tmp_path: Path) -> None:
    source = tmp_path / "columns.pdf"
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    for row in range(6):
        page.insert_text((50, 70 + row * 35), f"Left column line {row} has source text.", fontsize=11)
        page.insert_text((340, 70 + row * 35), f"Right column line {row} has source text.", fontsize=11)
    document.save(source)
    document.close()
    document = fitz.open(source)
    try:
        features = analyze_pdf_page(document[0])
    finally:
        document.close()

    assert features["feature_version"] == "1.2.0"
    assert features["column_count_candidate"] == 2
    assert features["reading_order_risk"] is True
    assert "PyMuPDF" in features["feature_sources"]["text"]
    assert features["native_text_quality"] <= 1.0


def test_image_normalization_records_transform_and_handles_tiff_frames(tmp_path: Path) -> None:
    source = tmp_path / "two-pages.tiff"
    first = Image.new("L", (300, 200), 255)
    second = Image.new("RGB", (200, 300), "white")
    first.save(source, save_all=True, append_images=[second], dpi=(150, 150))

    result = ingest_file(source, tmp_path / "work", render_dpi=200)

    assert result.source_type == "image"
    assert result.source_mime_type == "image/tiff"
    assert len(result.pages) == 2
    assert result.pages[0].transform["color_mode_before_normalization"] == "L"
    assert result.pages[0].transform["color_mode_after_normalization"] == "RGB"
    assert result.pages[0].page_width == 144
    assert result.pages[0].page_height == 96
    assert analyze_image_page(300, 200)["column_count_candidate"] is None


def test_scanned_math_raster_routes_to_mineru_from_visual_fraction_cues(tmp_path: Path) -> None:
    image_path = tmp_path / "math-scan.png"
    image = Image.new("L", (720, 1000), 255)
    draw = ImageDraw.Draw(image)
    for index in range(4):
        x = 90 + (index % 2) * 260
        y = 180 + (index // 2) * 360
        draw.line((x, y, x + 30, y), fill=0, width=1)
        draw.line((x + 5, y - 11, x + 24, y - 11), fill=0, width=2)
        draw.line((x + 6, y + 12, x + 25, y + 12), fill=0, width=2)
    image.save(image_path)

    features = analyze_image_page(720, 1000, image_path, source_type="scanned_pdf")
    decision = route_page(features, "scanned_pdf")

    assert features["formula_visual_candidate_count"] >= 3
    assert features["layout_complexity_score"] >= 30
    assert decision.route == "mineru_vlm"


def test_moderate_scanned_layout_signal_uses_structure_ocr() -> None:
    decision = route_page(
        {
            "layout_complexity_score": 20,
            "table_candidate_count": None,
            "formula_visual_candidate_count": 0,
        },
        "scanned_pdf",
    )

    assert decision.route == "paddle_structure"


def test_encrypted_pdf_requires_password_before_processing(tmp_path: Path) -> None:
    source = tmp_path / "locked.pdf"
    document = fitz.open()
    page = document.new_page()
    page.insert_text((50, 50), "Private page")
    document.save(source, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    document.close()

    try:
        ingest_file(source, tmp_path / "no-password")
    except InputError as exc:
        assert "encrypted" in str(exc)
    else:
        raise AssertionError("encrypted PDF should require the caller-provided password")

    result = ingest_file(source, tmp_path / "with-password", password="user")
    assert len(result.pages) == 1
