from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
import requests

from pdf_recognition_engine.config import Settings
from pdf_recognition_engine.providers.base import PageInput, ProviderError
from pdf_recognition_engine.providers.mineru import MinerUProvider, normalize_mineru_zip
from pdf_recognition_engine.providers.paddle import (
    PaddleOCRProvider,
    _paddle_image_links,
    normalize_paddle_jsonl,
)


def make_page(tmp_path: Path) -> PageInput:
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"sample image bytes")
    return PageInput(
        page_number=3,
        image_path=image_path,
        input_sha256="a" * 64,
        page_width=100.0,
        page_height=200.0,
        pixel_width=200,
        pixel_height=400,
        source_type="scanned_pdf",
        rotation=0,
        assets_dir=tmp_path / "assets",
        render_dpi=144.0,
    )


def test_paddle_ocr_boxes_and_confidence_map_to_pdf_points(tmp_path: Path) -> None:
    page = make_page(tmp_path)
    payload = {
        "result": {
            "ocrResults": [
                {
                    "prunedResult": {
                        "rec_texts": ["Page text"],
                        "rec_polys": [[[10, 20], [110, 20], [110, 60], [10, 60]]],
                        "rec_scores": [0.91],
                    }
                }
            ]
        }
    }
    blocks, warnings = normalize_paddle_jsonl((json.dumps(payload) + "\n").encode(), page)

    assert not warnings
    assert len(blocks) == 1
    assert blocks[0]["text"] == "Page text"
    assert blocks[0]["bbox"] == [5.0, 10.0, 55.0, 30.0]
    assert blocks[0]["confidence"] == 0.91


def test_paddle_structure_markdown_becomes_table_blocks(tmp_path: Path) -> None:
    page = make_page(tmp_path)
    payload = {
        "result": {
            "layoutParsingResults": [
                {"markdown": {"text": "# Report\n\n| Name | Value |\n| --- | --- |\n| A | 1 |"}}
            ]
        }
    }
    blocks, _ = normalize_paddle_jsonl((json.dumps(payload) + "\n").encode(), page)

    assert [block["type"] for block in blocks] == ["heading", "table"]
    assert blocks[1]["table"]["row_count"] == 2
    assert blocks[1]["table"]["column_count"] == 2
    assert blocks[1]["bbox"] is None


def test_paddle_structure_preserves_markdown_and_output_image_assets(tmp_path: Path) -> None:
    page = make_page(tmp_path)
    payload = {
        "result": {
            "layoutParsingResults": [
                {
                    "markdown": {
                        "text": "# Report\n\n![chart](images/chart.png)",
                        "images": {"images/chart.png": "https://cdn.example/chart.png"},
                    },
                    "outputImages": {"layout.png": "https://cdn.example/layout.png"},
                }
            ]
        }
    }
    raw = (json.dumps(payload) + "\n").encode()
    image_links = _paddle_image_links(raw, "paddleocr")
    paths = {"images/chart.png": "assets/chart.png", "layout.png": "assets/layout.png"}

    blocks, _ = normalize_paddle_jsonl(raw, page, asset_path_map=paths)

    assert image_links == [
        ("images/chart.png", "https://cdn.example/chart.png"),
        ("layout.png", "https://cdn.example/layout.png"),
    ]
    figures = [block for block in blocks if block["type"] == "figure"]
    assert {block["asset_id"] for block in figures} == set(paths.values())


def test_paddle_preserves_repeated_placements_of_the_same_image_asset(tmp_path: Path) -> None:
    page = make_page(tmp_path)
    payload = {
        "result": {
            "layoutParsingResults": [
                {"markdown": {"text": "![chart](images/chart.png)\n\n![chart](images/chart.png)"}}
            ]
        }
    }

    blocks, _ = normalize_paddle_jsonl(
        (json.dumps(payload) + "\n").encode(),
        page,
        asset_path_map={"images/chart.png": "assets/chart.png"},
    )

    figures = [block for block in blocks if block["type"] == "figure"]
    assert len(figures) == 2
    assert [block["asset_id"] for block in figures] == ["assets/chart.png", "assets/chart.png"]


def test_paddle_downloads_assets_to_private_local_paths(tmp_path: Path, monkeypatch) -> None:
    page = make_page(tmp_path)
    responses = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/png"}
        closed = False

        def iter_content(self, chunk_size):
            yield b"image-bytes"

        def close(self):
            self.closed = True
            responses.append(self)

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https",
        lambda *args, **kwargs: Response(),
    )
    provider = PaddleOCRProvider(Settings(paddle_access_token="test-secret", min_request_interval_seconds=0))

    assets, path_map, warnings = provider._download_images(
        [("images/chart.png", "https://cdn.example/chart")], page
    )

    assert not warnings
    assert len(assets) == 1
    assert path_map["images/chart.png"] == assets[0]["path"]
    assert (page.assets_dir / Path(assets[0]["path"]).name).read_bytes() == b"image-bytes"
    assert len(responses) == 1 and responses[0].closed


def test_paddle_image_downloads_respect_aggregate_limit(tmp_path: Path, monkeypatch) -> None:
    page = make_page(tmp_path)
    requested_urls = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/png"}

        def iter_content(self, chunk_size):
            yield b"four"

        def close(self):
            pass

    def get(url, **kwargs):
        requested_urls.append(url)
        return Response()

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https",
        lambda method, url, **kwargs: get(url, **kwargs),
    )
    provider = PaddleOCRProvider(
        Settings(
            paddle_access_token="test-secret",
            min_request_interval_seconds=0,
            max_result_bytes=5,
        )
    )

    assets, _, warnings = provider._download_images(
        [
            ("one.png", "https://cdn.example/one.png"),
            ("two.png", "https://cdn.example/two.png"),
        ],
        page,
    )

    assert len(assets) == 1
    assert requested_urls == ["https://cdn.example/one.png", "https://cdn.example/two.png"]
    assert any("result_too_large" in warning for warning in warnings)


def test_paddle_unsupported_assets_still_count_toward_aggregate_limit(
    tmp_path: Path, monkeypatch
) -> None:
    page = make_page(tmp_path)
    requested_urls = []
    chunks_yielded = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/svg+xml", "Content-Length": "4"}

        def __init__(self, url):
            self.url = url

        def iter_content(self, chunk_size):
            chunks_yielded.append(self.url)
            yield b"four"

        def close(self):
            pass

    def get(url, **kwargs):
        requested_urls.append(url)
        return Response(url)

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https",
        lambda method, url, **kwargs: get(url, **kwargs),
    )
    provider = PaddleOCRProvider(
        Settings(
            paddle_access_token="test-secret",
            min_request_interval_seconds=0,
            max_result_bytes=5,
        )
    )

    assets, _, warnings = provider._download_images(
        [
            ("one.svg", "https://cdn.example/one.svg"),
            ("two.svg", "https://cdn.example/two.svg"),
            ("one-copy.svg", "https://cdn.example/one.svg"),
        ],
        page,
    )

    assert assets == []
    assert requested_urls == ["https://cdn.example/one.svg", "https://cdn.example/two.svg"]
    assert chunks_yielded == ["https://cdn.example/one.svg"]
    assert any("result_too_large" in warning for warning in warnings)


def test_paddle_stops_asset_downloads_after_partial_stream_failure(
    tmp_path: Path, monkeypatch
) -> None:
    page = make_page(tmp_path)
    requested_urls = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/png"}

        def iter_content(self, chunk_size):
            yield b"part"
            raise requests.ConnectionError("stream interrupted")

        def close(self):
            pass

    def get(method, url, **kwargs):
        requested_urls.append(url)
        return Response()

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", get
    )
    provider = PaddleOCRProvider(
        Settings(
            paddle_access_token="test-secret",
            min_request_interval_seconds=0,
            max_result_bytes=5,
        )
    )

    assets, _, warnings = provider._download_images(
        [
            ("one.png", "https://cdn.example/one.png"),
            ("two.png", "https://cdn.example/two.png"),
        ],
        page,
    )

    assert assets == []
    assert requested_urls == ["https://cdn.example/one.png"]
    assert any("result_stream_error" in warning for warning in warnings)


def test_mineru_zip_maps_content_list_table_formula_and_image(tmp_path: Path) -> None:
    page = make_page(tmp_path)
    content_list = [
        {"type": "text", "text": "Heading", "text_level": 1, "bbox": [100, 100, 500, 180], "page_idx": 0},
        {"type": "table", "table_body": "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>", "bbox": [100, 200, 900, 600], "page_idx": 0},
        {"type": "equation", "latex": "x^2 + y^2", "bbox": [100, 650, 700, 720], "page_idx": 0},
        {"type": "image", "img_path": "images/figure.jpg", "bbox": [600, 100, 950, 450], "page_idx": 0},
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("sample_content_list.json", json.dumps(content_list))
        archive.writestr("images/figure.jpg", b"image-bytes")

    blocks, assets, warnings = normalize_mineru_zip(buffer.getvalue(), page, page.assets_dir)

    assert not warnings
    assert [block["type"] for block in blocks] == ["heading", "table", "formula", "figure"]
    assert blocks[0]["bbox"] == [10.0, 20.0, 50.0, 36.0]
    assert blocks[1]["table"]["row_count"] == 2
    assert blocks[2]["formula"]["latex"] == "x^2 + y^2"
    assert blocks[3]["asset_id"] == assets[0]["path"]
    assert (page.assets_dir / Path(assets[0]["path"]).name).read_bytes() == b"image-bytes"


def test_mineru_content_list_v2_nested_blocks_keep_text_equations_and_assets(
    tmp_path: Path,
) -> None:
    page = make_page(tmp_path)
    content_list_v2 = [
        [
            {
                "type": "title",
                "content": {
                    "title_content": [{"type": "text", "content": "二、填空题"}],
                    "level": 2,
                },
                "bbox": [40, 354, 554, 374],
            },
            {
                "type": "paragraph",
                "content": {
                    "paragraph_content": [
                        {"type": "text", "content": "11. 若分式 "},
                        {"type": "equation_inline", "content": "\\frac{1}{x - 2}"},
                        {"type": "text", "content": " 有意义"},
                    ]
                },
                "bbox": [40, 400, 400, 420],
            },
            {
                "type": "image",
                "content": {
                    "image_source": {"path": "images/figure.jpg"},
                    "content": "",
                    "image_caption": [],
                    "image_footnote": [],
                },
                "bbox": [600, 100, 950, 450],
            },
            {
                "type": "page_number",
                "content": {
                    "page_number_content": [{"type": "text", "content": "第3页，共6页"}]
                },
                "bbox": [482, 960, 621, 976],
            },
        ]
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("sample_content_list_v2.json", json.dumps(content_list_v2))
        archive.writestr("images/figure.jpg", b"image-bytes")

    blocks, assets, warnings = normalize_mineru_zip(buffer.getvalue(), page, page.assets_dir)

    assert not warnings
    assert [block["type"] for block in blocks] == ["heading", "paragraph", "figure", "footer"]
    assert blocks[0]["text"] == "二、填空题"
    assert blocks[0]["heading_level"] == 2
    assert blocks[1]["text"] == "11. 若分式 $\\frac{1}{x - 2}$ 有意义"
    assert blocks[2]["asset_id"] == assets[0]["path"]
    assert blocks[3]["text"] == "第3页，共6页"


def test_mineru_falls_back_to_full_markdown_when_content_list_has_no_text(
    tmp_path: Path,
) -> None:
    page = make_page(tmp_path)
    content_list_v2 = [
        [
            {
                "type": "image",
                "content": {
                    "image_source": {"path": "images/figure.jpg"},
                    "content": "",
                    "image_caption": [],
                    "image_footnote": [],
                },
                "bbox": [600, 100, 950, 450],
            }
        ]
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("sample_content_list_v2.json", json.dumps(content_list_v2))
        archive.writestr("full.md", "# 标题\n\n正文 $x^2$")

    blocks, _, warnings = normalize_mineru_zip(buffer.getvalue(), page, page.assets_dir)

    assert any("Markdown fallback" in warning for warning in warnings)
    assert [block["type"] for block in blocks] == ["heading", "paragraph"]
    assert blocks[0]["text"] == "标题"


def test_mineru_batch_request_enables_ocr_per_file(tmp_path: Path, monkeypatch) -> None:
    page = make_page(tmp_path)
    submitted: dict = {}
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w") as archive:
        archive.writestr("sample_content_list.json", json.dumps([{"type": "text", "text": "ok"}]))
    archive_bytes = archive_buffer.getvalue()

    class Response:
        status_code = 200
        content = archive_bytes
        headers = {}

        def __init__(self, body=None):
            self.body = body or {}
            self.content = json.dumps(self.body).encode() if body is not None else archive_bytes
            self.closed = False

        def json(self):
            return self.body

        def iter_content(self, chunk_size):
            yield self.content

        def close(self):
            self.closed = True

    def request(method, url, *, timeout, **kwargs):
        if url.endswith("/file-urls/batch"):
            submitted.update(kwargs["json"])
            return Response(
                {"code": 0, "data": {"batch_id": "batch-1", "file_urls": ["https://upload.example/file"]}}
            )
        if "/extract-results/batch/" in url:
            return Response(
                {
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {
                                "data_id": submitted["files"][0]["data_id"],
                                "file_name": page.image_path.name,
                                "state": "done",
                                "full_zip_url": "https://results.example/result.zip",
                            }
                        ]
                    },
                }
            )
        return Response()

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.mineru.request_public_https",
        request,
    )
    provider = MinerUProvider(Settings(mineru_api_key="test-secret", min_request_interval_seconds=0))

    result = provider.parse_page(page, "document_structure")

    assert submitted["files"][0]["is_ocr"] is True
    assert "is_ocr" not in submitted
    assert result.status == "success"


def test_ambiguous_provider_submissions_are_not_automatically_replayed(tmp_path: Path, monkeypatch) -> None:
    page = make_page(tmp_path)
    paddle = PaddleOCRProvider(Settings(paddle_access_token="test-secret", min_request_interval_seconds=0))
    mineru = MinerUProvider(Settings(mineru_api_key="test-secret", min_request_interval_seconds=0))

    def timeout(*args, **kwargs):
        raise requests.Timeout("request timed out")

    monkeypatch.setattr(
        "pdf_recognition_engine.providers.paddle.request_public_https", timeout
    )
    monkeypatch.setattr(
        "pdf_recognition_engine.providers.mineru.request_public_https", timeout
    )

    with pytest.raises(ProviderError) as paddle_error:
        paddle.parse_page(page, "text_ocr")
    with pytest.raises(ProviderError) as mineru_error:
        mineru.parse_page(page, "document_structure")

    assert paddle_error.value.retryable is False
    assert mineru_error.value.retryable is False
