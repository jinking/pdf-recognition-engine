"""Input validation, page splitting, and page rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from .utils import sha256_file

SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
IMAGE_MIME_TYPES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "TIFF": "image/tiff",
    "WEBP": "image/webp",
}


class InputError(ValueError):
    """Input is unsupported, unreadable, encrypted, or inconsistent with its suffix."""


@dataclass
class PageAsset:
    page_number: int
    image_path: Path
    image_sha256: str
    page_width: float
    page_height: float
    pixel_width: int
    pixel_height: int
    rotation: int
    source_type: str
    render_dpi: float
    transform: dict[str, Any] = field(default_factory=dict)
    preflight: dict[str, Any] = field(default_factory=dict)


@dataclass
class IngestedDocument:
    path: Path
    source_type: str
    source_mime_type: str
    source_sha256: str
    pages: list[PageAsset]
    created_at: str
    source_metadata: dict[str, Any] = field(default_factory=dict)


def ingest_file(
    path: str | Path,
    work_dir: str | Path,
    render_dpi: int = 200,
    password: str | None = None,
) -> IngestedDocument:
    """Validate and create page images without changing the source file."""
    from datetime import datetime

    source = Path(path).expanduser().resolve()
    target_dir = Path(work_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    if not source.exists() or not source.is_file():
        raise InputError("Input path is not a readable file")
    if source.stat().st_size == 0:
        raise InputError("Input file is empty")

    source_hash = sha256_file(source)
    with source.open("rb") as handle:
        signature = handle.read(8)
    if signature.startswith(b"%PDF-"):
        if source.suffix.lower() != ".pdf":
            raise InputError("PDF content does not match the file extension")
        pages, metadata = _render_pdf(source, target_dir, render_dpi, password)
        mime_type = "application/pdf"
        source_type = "pdf"
    else:
        if source.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
            raise InputError("Supported inputs are PDF, PNG, JPG/JPEG, TIFF/TIF, and WEBP")
        pages, metadata, mime_type = _normalize_image(source, target_dir, render_dpi)
        source_type = "image"

    return IngestedDocument(
        path=source,
        source_type=source_type,
        source_mime_type=mime_type,
        source_sha256=source_hash,
        pages=pages,
        created_at=datetime.now(UTC).isoformat(),
        source_metadata=metadata,
    )


def _render_pdf(
    source: Path,
    work_dir: Path,
    render_dpi: int,
    password: str | None,
) -> tuple[list[PageAsset], dict[str, Any]]:
    try:
        import pymupdf as fitz
    except ImportError as exc:
        raise InputError("PyMuPDF is required for PDF input; install the project dependencies") from exc

    try:
        document = fitz.open(source)
    except Exception as exc:
        raise InputError("PDF cannot be opened") from exc
    try:
        if document.needs_pass:
            if not password:
                raise InputError("PDF is encrypted; provide its password before any cloud processing")
            if not document.authenticate(password):
                raise InputError("PDF password was not accepted")
        if document.page_count < 1:
            raise InputError("PDF contains no pages")

        pages: list[PageAsset] = []
        matrix = fitz.Matrix(render_dpi / 72.0, render_dpi / 72.0)
        for index in range(document.page_count):
            page = document.load_page(index)
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            image_path = work_dir / f"page-{index + 1:04d}.png"
            pixmap.save(image_path)
            cropbox = page.cropbox
            rotation = int(page.rotation) % 360
            page_asset = PageAsset(
                page_number=index + 1,
                image_path=image_path,
                image_sha256=sha256_file(image_path),
                page_width=float(cropbox.width),
                page_height=float(cropbox.height),
                pixel_width=pixmap.width,
                pixel_height=pixmap.height,
                rotation=rotation,
                source_type="scanned_pdf",
                render_dpi=float(render_dpi),
                transform={
                    "kind": "pdf_render",
                    "render_dpi": render_dpi,
                    "pixel_width": pixmap.width,
                    "pixel_height": pixmap.height,
                    "page_rotation": rotation,
                    "pdf_coordinate_space": "unrotated_cropbox_top_left",
                    "render_coordinate_space": "rotated_visible_page_pixels",
                },
            )
            pages.append(page_asset)
        metadata = {
            "page_count": document.page_count,
            "encrypted": bool(document.is_encrypted),
            "render_dpi": render_dpi,
            "page_boxes": [
                {
                    "page_number": item.page_number,
                    "cropbox": [0.0, 0.0, item.page_width, item.page_height],
                    "rotation": item.rotation,
                }
                for item in pages
            ],
        }
        return pages, metadata
    finally:
        document.close()


def _normalize_image(
    source: Path,
    work_dir: Path,
    default_dpi: int,
) -> tuple[list[PageAsset], dict[str, Any], str]:
    try:
        with Image.open(source) as image:
            actual_format = (image.format or "").upper()
            expected_formats = {
                ".jpg": {"JPEG"},
                ".jpeg": {"JPEG"},
                ".png": {"PNG"},
                ".tif": {"TIFF"},
                ".tiff": {"TIFF"},
                ".webp": {"WEBP"},
            }
            if actual_format not in expected_formats.get(source.suffix.lower(), set()):
                raise InputError("Image content does not match the file extension")
            frame_count = int(getattr(image, "n_frames", 1))
            original_mode = image.mode
            original_size = image.size
            original_dpi = image.info.get("dpi", (default_dpi, default_dpi))
            try:
                dpi_x, dpi_y = float(original_dpi[0]), float(original_dpi[1])
            except (TypeError, ValueError, IndexError):
                dpi_x = dpi_y = float(default_dpi)
            if not (10.0 <= dpi_x <= 2400.0 and 10.0 <= dpi_y <= 2400.0):
                dpi_x = dpi_y = float(default_dpi)

            pages: list[PageAsset] = []
            for frame_index in range(frame_count):
                image.seek(frame_index)
                frame = ImageOps.exif_transpose(image.copy()).convert("RGB")
                image_path = work_dir / f"page-{frame_index + 1:04d}.png"
                frame.save(image_path, format="PNG", optimize=False)
                width_px, height_px = frame.size
                pages.append(
                    PageAsset(
                        page_number=frame_index + 1,
                        image_path=image_path,
                        image_sha256=sha256_file(image_path),
                        page_width=width_px * 72.0 / dpi_x,
                        page_height=height_px * 72.0 / dpi_y,
                        pixel_width=width_px,
                        pixel_height=height_px,
                        rotation=0,
                        source_type="image",
                        render_dpi=dpi_x,
                        transform={
                            "kind": "image_normalization",
                            "source_frame": frame_index,
                            "source_width_px": width_px,
                            "source_height_px": height_px,
                            "dpi_x": dpi_x,
                            "dpi_y": dpi_y,
                            "color_mode_before_normalization": original_mode,
                            "color_mode_after_normalization": "RGB",
                            "exif_orientation_applied": True,
                            "pixel_to_pdf_point_scale": [72.0 / dpi_x, 72.0 / dpi_y],
                        },
                    )
                )
    except (UnidentifiedImageError, OSError) as exc:
        raise InputError("Image cannot be decoded") from exc

    if not pages:
        raise InputError("Image input contains no frames")
    return (
        pages,
        {
            "page_count": len(pages),
            "source_size_px": list(original_size),
            "source_color_mode": original_mode,
            "source_dpi": [dpi_x, dpi_y],
            "normalization": "EXIF orientation applied; converted to RGB PNG for provider input",
        },
        IMAGE_MIME_TYPES[actual_format],
    )
