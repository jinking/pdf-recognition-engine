"""Offline end-to-end test of the main recognition chain.

The chain is exercised end to end with the committed desensitised fixture and
a controlled provider: input PDF -> preflight -> routing -> provider ->
adapter -> unified regions -> raw evidence archive -> document JSON ->
manifest -> schema validation.  No paid API call and no private audit file is
needed, so the test runs in a clean clone and in CI.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pymupdf as fitz

from pdf_recognition_engine.adapters.base import page_context_from_input
from pdf_recognition_engine.adapters.mineru_v4 import MinerUCloudV4Adapter
from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.engine import run_document
from pdf_recognition_engine.evidence import archive_provider_payload
from pdf_recognition_engine.providers.base import ProviderResult
from pdf_recognition_engine.validation import validate_document

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "providers"
MINERU_FIXTURE = FIXTURE_DIR / "mineru_cloud_v4_page1.zip"


def make_scanned_pdf(path: Path) -> None:
    image_bytes = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (595, 903), "white").save(image_bytes, format="PNG")
    document = fitz.open()
    page = document.new_page(width=595, height=903)
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    document.save(path)
    document.close()


class FixtureMinerUProvider:
    """Controlled provider that replays the committed fixture through the adapter."""

    provider_name = "mineru"

    def __init__(self, fixture: Path):
        self.fixture = fixture
        self.calls = 0

    def capabilities(self):
        raise NotImplementedError

    def parse_page(self, page, task_type):
        self.calls += 1
        payload = self.fixture.read_bytes()
        asset, _ = archive_provider_payload(
            page.document_dir,
            provider=self.provider_name,
            page_number=page.page_number,
            payload=payload,
            suffix=".zip",
            asset_type="provider_raw_zip",
            api_version="api/v4",
            model="vlm",
            task_type=task_type,
        )
        context = page_context_from_input(
            page,
            payload_asset_id=asset["asset_id"],
        )
        adapter_result = MinerUCloudV4Adapter().parse(payload, context)
        adapter_result.raw_payload_sha256 = asset["sha256"]
        adapter_result.raw_payload_bytes = asset["bytes"]
        return ProviderResult(
            provider=self.provider_name,
            model_sku="vlm",
            api_version="api/v4",
            blocks=adapter_result.blocks,
            raw_response_sha256=asset["sha256"],
            status="success" if adapter_result.blocks else "partial",
            assets=[asset],
            regions=[region.to_dict() for region in adapter_result.regions],
            adapter_metadata=adapter_result.to_metadata(),
            provider_internal_scores=adapter_result.provider_internal_scores,
            adapter_extra=dict(adapter_result.extra),
        )


def test_offline_end_to_end_chain_produces_a_verifiable_document(tmp_path: Path) -> None:
    source = tmp_path / "scan.pdf"
    make_scanned_pdf(source)
    provider = FixtureMinerUProvider(MINERU_FIXTURE)
    settings = Settings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out")

    document = run_document(
        source,
        tmp_path / "out",
        settings=settings,
        providers={"mineru_vlm": provider},
    )

    document_dir = tmp_path / "out" / document["document"]["document_id"]
    persisted = json.loads((document_dir / "document.json").read_text(encoding="utf-8"))
    manifest = json.loads((document_dir / "manifest.json").read_text(encoding="utf-8"))

    # Document JSON and schema validation.
    assert validate_document(persisted) == []
    assert persisted["document"]["status"] == "completed"
    assert persisted["schema_version"] == "1.1.0"

    # Routing decision is recorded: the initial decision stays auditable even
    # when the page is later escalated to another provider.
    route_decision = persisted["processing"]["pages"][0]["route_decision"]
    assert route_decision["route"] == "paddle_text_ocr"
    assert route_decision["reason"]
    assert persisted["processing"]["pages"][0]["preflight"]["source_type"] == "scanned_pdf"
    assert persisted["pages"][0]["route"] == "mineru_vlm"

    # Processing attempt keeps the adapter diagnostics and the evidence link.
    attempts = persisted["pages"][0]["processing_attempts"]
    assert len(attempts) == 2
    assert attempts[0]["error_code"] == "BLOCKED_EXTERNAL_CONFIGURATION"
    attempt = attempts[1]
    assert attempt["provider"] == "mineru"
    assert attempt["adapter"]["adapter_name"] == "mineru_cloud_v4"
    assert attempt["adapter"]["provider_internal_scores"]["model_json_score"]["status"] == (
        "not_verified"
    )
    assert attempt["raw_payload_asset_id"] == "provider/mineru/page-0001.zip"
    assert attempt["raw_payload_sha256"]
    assert attempt["raw_payload_bytes"] > 0

    # Unified regions keep the provider coordinates next to the internal ones.
    regions = persisted["pages"][0]["regions"]
    assert regions
    first = regions[0]
    assert first["provider_bbox"]["coordinate_system"] == "normalized_0_1000"
    assert first["bbox"]["coordinate_system"] == "pixel_top_left"
    assert first["score_status"] == "not_provided"

    # Raw evidence is archived and listed in the document assets.
    archived = [asset for asset in persisted["assets"] if asset["type"] == "provider_raw_zip"]
    assert len(archived) == 1
    assert (document_dir / archived[0]["path"]).is_file()
    assert manifest["artifacts"]["assets"]

    # Manifest agrees with the document.
    assert manifest["document_id"] == persisted["document"]["document_id"]
    assert manifest["document_status"] == persisted["document"]["status"]
    assert manifest["schema_version"] == persisted["schema_version"]
    assert manifest["adapters"][0]["adapter_name"] == "mineru_cloud_v4"
