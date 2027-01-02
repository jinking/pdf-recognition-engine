"""V1.1 pipeline integration tests: evidence, regions, schema and manifest (P1.5)."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest
from PIL import Image

from pdf_recognition_engine.adapters.base import page_context_from_input
from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.evidence import archive_provider_payload
from pdf_recognition_engine.providers.base import PageInput, ProviderResult
from pdf_recognition_engine.providers.mineru import MinerUProvider, extract_mineru_assets
from pdf_recognition_engine.providers.paddle import PaddleOCRProvider
from pdf_recognition_engine.validation import validate_document

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "audit" / "v1.1-p0"
PADDLE_JSONL = AUDIT / "paddle_raw" / "paddle_p0001_ocrv6.jsonl"
MINERU_ZIP = AUDIT / "mineru_raw" / "mineru_pdf6p.zip"
AUDIT_AVAILABLE = PADDLE_JSONL.exists() and MINERU_ZIP.exists()

needs_audit = pytest.mark.skipif(
    not AUDIT_AVAILABLE, reason="P0 audit evidence is not present in this checkout"
)


def settings(tmp_path: Path) -> Settings:
    return Settings(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        min_request_interval_seconds=0,
    )


def make_scan_pdf(path: Path, text: str | None = None) -> None:
    bitmap = Image.new("RGB", (1653, 2509), "white")
    image_bytes = io.BytesIO()
    bitmap.save(image_bytes, format="PNG")
    document = fitz.open()
    page = document.new_page(width=595, height=903)
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    if text:
        page.insert_text((45, 75), text, fontsize=12)
    document.save(path)
    document.close()


def make_native_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=595, height=903)
    page.insert_text((45, 75), "A clean native PDF page with extractable text.", fontsize=12)
    page.insert_text((45, 120), "This second line supports a stable native text layer.", fontsize=11)
    document.save(path)
    document.close()


def make_complex_native_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    for row in range(6):
        page.insert_text((45, 80 + row * 36), f"Left column source line {row} has text.", fontsize=11)
        page.insert_text((340, 80 + row * 36), f"Right column source line {row} has text.", fontsize=11)
    # Unique short formulas keep native text usable while pushing the layout
    # complexity score to 60, so the calibrated routing rule still exercises
    # the MinerU merge path rather than staying on native_pdf at score 40.
    for row in range(12):
        page.insert_text((45, 320 + row * 18), f"a{row}=1", fontsize=8)
        page.insert_text((340, 320 + row * 18), f"b{row}=2", fontsize=8)
    document.save(path)
    document.close()


class FakeResponse:
    def __init__(self, body: dict | None = None, content: bytes = b""):
        self.body = body or {}
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self.content = json.dumps(self.body).encode() if body is not None else content
        self.closed = False

    def json(self):
        return self.body

    def iter_content(self, chunk_size: int = 65536):
        yield self.content

    def close(self) -> None:
        self.closed = True


def test_native_page_emits_v11_with_registered_page_render_asset(tmp_path: Path) -> None:
    source = tmp_path / "native.pdf"
    make_native_pdf(source)

    document = run_document(source, tmp_path / "out", settings=settings(tmp_path))
    page = document["pages"][0]
    output_dir = tmp_path / "out" / document["document"]["document_id"]
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))

    assert document["schema_version"] == "1.2.0"
    assert validate_document(document) == []
    assert manifest["schema_version"] == "1.2.0"
    assert manifest["adapters"] == []
    assert page["route"] == "native_pdf"
    assert page["render_dpi"] == 200.0
    assert page["regions"] == []
    assert page["source_page_asset_id"] == "assets/page-0001.png"
    assert "ocr_input_asset_id" not in page
    assert page["source_transform_status"] == "not_applicable"

    asset = next(item for item in document["assets"] if item["asset_id"] == "assets/page-0001.png")
    assert asset["type"] == "source_page_render"
    stored = output_dir / "assets" / "page-0001.png"
    assert stored.exists()
    assert asset["sha256"] == hashlib.sha256(stored.read_bytes()).hexdigest()
    assert any(item["path"] == "assets/page-0001.png" for item in manifest["artifacts"]["assets"])


@needs_audit
def test_paddle_provider_wires_raw_evidence_regions_and_metadata(tmp_path: Path) -> None:
    raw_bytes = PADDLE_JSONL.read_bytes()
    document_dir = tmp_path / "doc"
    (document_dir / "assets").mkdir(parents=True)
    image_path = document_dir / "assets" / "page-0001.png"
    image_path.write_bytes(b"rendered page bytes")
    page = PageInput(
        page_number=1,
        image_path=image_path,
        input_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        page_width=595.0,
        page_height=903.0,
        pixel_width=1653,
        pixel_height=2509,
        source_type="scanned_pdf",
        rotation=0,
        assets_dir=document_dir / "assets",
        document_dir=document_dir,
        render_dpi=200.0,
        source_page_asset_id="assets/page-0001.png",
        ocr_input_asset_id="assets/page-0001.png",
    )
    provider = PaddleOCRProvider(
        Settings(paddle_access_token="test-secret", min_request_interval_seconds=0)
    )

    def fake_request(*args, **kwargs):
        return FakeResponse({"code": 0, "data": {"jobId": "job-1"}})

    provider._poll_result_url = lambda *args, **kwargs: "https://result.example/out.jsonl"  # type: ignore[method-assign]
    provider._download_result = lambda url: raw_bytes  # type: ignore[method-assign]
    import pdf_recognition_engine.providers.paddle as paddle_module

    original_request = paddle_module.request_public_https
    paddle_module.request_public_https = fake_request
    try:
        result = provider.parse_page(page, "text_ocr")
    finally:
        paddle_module.request_public_https = original_request

    payload = json.loads(raw_bytes.decode("utf-8").splitlines()[0])
    pruned = payload["result"]["ocrResults"][0]["prunedResult"]
    raw_asset = next(item for item in result.assets if item["type"] == "provider_raw_json")

    assert result.regions
    assert len(result.regions) == len(pruned["rec_texts"])
    assert result.adapter_metadata["adapter_name"] == "paddle_ai_studio_jobs_v2"
    assert result.adapter_metadata["adapter_version"] == "1.1.0"
    assert result.adapter_metadata["raw_payload_asset_id"] == raw_asset["asset_id"]
    assert result.adapter_metadata["raw_payload_sha256"] == hashlib.sha256(raw_bytes).hexdigest()
    assert result.adapter_metadata["region_count"] == len(result.regions)
    archived = document_dir / raw_asset["path"]
    assert archived.read_bytes() == raw_bytes
    assert raw_asset["sha256"] == hashlib.sha256(raw_bytes).hexdigest()

    region = result.regions[0]
    assert region["provider"] == "paddleocr"
    assert region["granularity"] == "line"
    assert region["provider_stage"] == "raw_ocr"
    assert region["score_status"] == "partially_available"
    assert region["detection_score"] is None
    assert region["recognition_score"] == pytest.approx(float(pruned["rec_scores"][0]))
    assert region["provider_payload_asset_id"] == raw_asset["asset_id"]
    assert region["source_asset_id"] == "assets/page-0001.png"
    assert region["bbox"]["coordinate_frame"] == "ocr_input_image"
    assert region["provider_bbox"]["coordinate_system"] == "pixel_top_left"
    assert result.blocks[0]["source_region"]["region_id"] == region["region_id"]


@needs_audit
def test_paddle_document_end_to_end_passes_v11_schema(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scan_pdf(source)
    raw_bytes = PADDLE_JSONL.read_bytes()
    provider = PaddleOCRProvider(
        Settings(paddle_access_token="test-secret", min_request_interval_seconds=0)
    )

    import pdf_recognition_engine.providers.paddle as paddle_module

    original_request = paddle_module.request_public_https
    paddle_module.request_public_https = lambda *args, **kwargs: FakeResponse(
        {"code": 0, "data": {"jobId": "job-1"}}
    )
    provider._poll_result_url = lambda *args, **kwargs: "https://result.example/out.jsonl"  # type: ignore[method-assign]
    provider._download_result = lambda url: raw_bytes  # type: ignore[method-assign]
    try:
        document = run_document(
            source,
            tmp_path / "out",
            settings=settings(tmp_path),
            providers={"paddle_text_ocr": provider, "paddle_structure": provider},
        )
    finally:
        paddle_module.request_public_https = original_request

    page = document["pages"][0]
    output_dir = tmp_path / "out" / document["document"]["document_id"]
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    payload = json.loads(raw_bytes.decode("utf-8").splitlines()[0])
    pruned = payload["result"]["ocrResults"][0]["prunedResult"]

    assert document["schema_version"] == "1.2.0"
    assert validate_document(document) == []
    assert page["route"] == "paddle_text_ocr"
    assert page["status"] == "completed"
    assert page["ocr_input_asset_id"] == "assets/page-0001.png"
    assert page["source_transform_status"] == "identity"
    assert len(page["regions"]) == len(pruned["rec_texts"])
    assert all(region["page_number"] == 1 for region in page["regions"])
    assert "source_region" not in page["blocks"][0]
    assert page["blocks"][0]["region_ids"] == [page["regions"][0]["region_id"]]
    assert page["blocks"][0]["recognition"]["raw_text_available"] is True
    assert page["blocks"][0]["recognition"]["detection_score"] is None
    x0, y0, x1, y1 = page["blocks"][0]["bbox"]
    assert 0 <= x0 < x1 <= page["page_width"] + 1e-6
    assert 0 <= y0 < y1 <= page["page_height"] + 1e-6

    raw_asset_id = "provider/paddleocr/page-0001.jsonl"
    raw_assets = [item for item in document["assets"] if item["asset_id"] == raw_asset_id]
    assert len(raw_assets) == 1
    assert raw_assets[0]["type"] == "provider_raw_json"
    assert raw_assets[0]["sha256"] == hashlib.sha256(raw_bytes).hexdigest()
    assert (output_dir / raw_asset_id).read_bytes() == raw_bytes
    assert page["regions"][0]["provider_payload_asset_id"] == raw_asset_id
    assert page["regions"][0]["source_asset_id"] == "assets/page-0001.png"

    attempt = page["processing_attempts"][-1]
    assert attempt["adapter"]["adapter_name"] == "paddle_ai_studio_jobs_v2"
    assert attempt["adapter"]["provider_stage"] == "raw_ocr"
    assert attempt["region_count"] == len(page["regions"])
    assert manifest["adapters"] == [
        {
            "adapter_name": "paddle_ai_studio_jobs_v2",
            "adapter_version": "1.1.0",
            "provider": "paddleocr",
            "provider_stage": "raw_ocr",
            "api_version": "api/v2",
        }
    ]
    assert any(
        item["path"] == raw_asset_id for item in manifest["artifacts"]["assets"]
    )
    index = json.loads((output_dir / "provider" / "index.json").read_text(encoding="utf-8"))
    assert any(entry["asset_id"] == raw_asset_id for entry in index["entries"])


@needs_audit
def test_mineru_provider_wires_raw_zip_regions_and_adapter_metadata(tmp_path: Path) -> None:
    zip_bytes = MINERU_ZIP.read_bytes()
    document_dir = tmp_path / "doc"
    (document_dir / "assets").mkdir(parents=True)
    image_path = document_dir / "assets" / "page-0001.png"
    image_path.write_bytes(b"rendered page bytes")
    page = PageInput(
        page_number=1,
        image_path=image_path,
        input_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        page_width=595.0,
        page_height=903.0,
        pixel_width=1653,
        pixel_height=2509,
        source_type="scanned_pdf",
        rotation=0,
        assets_dir=document_dir / "assets",
        document_dir=document_dir,
        render_dpi=200.0,
        source_page_asset_id="assets/page-0001.png",
        ocr_input_asset_id="assets/page-0001.png",
    )
    provider = MinerUProvider(
        Settings(mineru_api_key="test-secret", min_request_interval_seconds=0)
    )

    def fake_request_json(method, url, **kwargs):
        if url.endswith("/file-urls/batch"):
            return {
                "code": 0,
                "data": {"batch_id": "batch-1", "file_urls": ["https://upload.example/file"]},
            }
        return {
            "code": 0,
            "data": {
                "extract_result": [
                    {
                        "file_name": page.image_path.name,
                        "state": "done",
                        "full_zip_url": "https://results.example/result.zip",
                    }
                ]
            },
        }

    provider._request_json = fake_request_json  # type: ignore[method-assign]
    provider._upload_file = lambda *args, **kwargs: None  # type: ignore[method-assign]
    provider._download_zip = lambda url: zip_bytes  # type: ignore[method-assign]

    result = provider.parse_page(page, "document_structure")

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        content_v2 = json.loads(
            archive.read(next(name for name in archive.namelist() if name.endswith("content_list_v2.json")))
        )
    raw_asset = next(item for item in result.assets if item["type"] == "provider_raw_zip")
    assert result.adapter_metadata["adapter_name"] == "mineru_cloud_v4"
    assert result.adapter_metadata["provider_stage"] == "postprocessed_parser_output"
    assert result.adapter_metadata["raw_payload_asset_id"] == raw_asset["asset_id"]
    assert result.adapter_metadata["raw_payload_sha256"] == hashlib.sha256(zip_bytes).hexdigest()
    assert len(result.regions) == len(content_v2[0])
    assert (document_dir / raw_asset["path"]).read_bytes() == zip_bytes

    region = result.regions[0]
    assert region["provider"] == "mineru"
    assert region["provider_bbox"]["coordinate_system"] == "normalized_0_1000"
    assert region["score_status"] == "not_provided"
    assert region["recognition_score"] is None
    assert region["detection_score"] is None
    assert region["provider_payload_asset_id"] == raw_asset["asset_id"]
    assert region["source_asset_id"] == "assets/page-0001.png"
    block = result.blocks[0]
    assert block["confidence"] is None
    assert block["recognition"]["raw_text_available"] is False
    assert block["source_region"]["region_id"] == region["region_id"]


class ReplayMinerUProvider:
    provider_name = "mineru"

    def __init__(self, zip_bytes: bytes):
        self.zip_bytes = zip_bytes

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page: PageInput, task_type: str) -> ProviderResult:
        raw_asset, raw_warnings = archive_provider_payload(
            page.document_dir,
            provider="mineru",
            page_number=page.page_number,
            payload=self.zip_bytes,
            suffix=".zip",
            asset_type="provider_raw_zip",
            api_version="api/v4",
            model="vlm",
            task_type=task_type,
        )
        assets, asset_path_map, asset_warnings = extract_mineru_assets(
            self.zip_bytes, page, page.assets_dir
        )
        context = page_context_from_input(
            page,
            payload_asset_id=raw_asset["asset_id"] if raw_asset is not None else None,
            asset_path_map=asset_path_map,
        )
        result = MinerUCloudV4Adapter().parse(self.zip_bytes, context)
        if raw_asset is not None:
            assets.append(raw_asset)
        return ProviderResult(
            provider="mineru",
            model_sku="vlm",
            api_version="api/v4",
            blocks=result.blocks,
            raw_response_sha256=hashlib.sha256(self.zip_bytes).hexdigest(),
            warnings=raw_warnings + asset_warnings + result.warnings,
            status="success" if result.blocks else "partial",
            assets=assets,
            regions=[region.to_dict() for region in result.regions],
            adapter_metadata=result.to_metadata(),
        )


@needs_audit
def test_mineru_replay_through_engine_passes_v11_schema(tmp_path: Path) -> None:
    source = tmp_path / "complex.pdf"
    make_complex_native_pdf(source)
    zip_bytes = MINERU_ZIP.read_bytes()

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings(tmp_path),
        providers={"mineru_vlm": ReplayMinerUProvider(zip_bytes)},
    )

    page = document["pages"][0]
    output_dir = tmp_path / "out" / document["document"]["document_id"]
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))

    assert document["schema_version"] == "1.2.0"
    assert validate_document(document) == []
    assert page["route"] in {"mineru_vlm", "mixed"}
    assert page["regions"]
    assert page["ocr_input_asset_id"] == "assets/page-0001.png"
    assert all(region["provider"] == "mineru" for region in page["regions"])
    assert all(region["score_status"] == "not_provided" for region in page["regions"])
    assert all(region["provider_bbox"]["coordinate_system"] == "normalized_0_1000" for region in page["regions"])
    provider_blocks = [block for block in page["blocks"] if block.get("provider") == "mineru"]
    assert provider_blocks
    region_ids = {region["region_id"] for region in page["regions"]}
    assert provider_blocks
    assert all(
        block.get("region_ids")
        and set(block["region_ids"]).issubset(region_ids)
        and "source_region" not in block
        for block in provider_blocks
    )
    assert any(
        isinstance(attempt.get("adapter"), dict)
        and attempt["adapter"].get("adapter_name") == "mineru_cloud_v4"
        for attempt in page["processing_attempts"]
    )
    raw_asset_id = "provider/mineru/page-0001.zip"
    raw_asset = next(item for item in document["assets"] if item["asset_id"] == raw_asset_id)
    assert raw_asset["type"] == "provider_raw_zip"
    assert raw_asset["sha256"] == hashlib.sha256(zip_bytes).hexdigest()
    assert (output_dir / raw_asset_id).read_bytes() == zip_bytes
    assert manifest["schema_version"] == "1.2.0"
    assert any(item["adapter_name"] == "mineru_cloud_v4" for item in manifest["adapters"])


@needs_audit
def test_v10_document_reading_compatibility_remains() -> None:
    sample = json.loads((ROOT / "examples" / "document.sample.json").read_text(encoding="utf-8"))
    legacy = copy.deepcopy(sample)
    assert validate_document(legacy) == []
    assert validate_document(legacy, schema_version="1.0.0") == []
