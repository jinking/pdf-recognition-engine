"""Build the desensitised provider fixtures committed under this directory.

The fixtures keep the field structure, data types, coordinate shapes and score
semantics of the real hosted API responses collected during the P0 audit, but
every text fragment, signed URL and identifier is replaced by a synthetic
token.  No user document content, exam material or credential is copied.

Usage (maintainer only, needs the local audit package):

    python tests/fixtures/providers/build_fixtures.py --audit-dir audit/v1.1-p0

The committed fixtures do not depend on the audit package at test time.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

PLACEHOLDER_LOG_ID = "00000000-0000-0000-0000-000000000000"
SYNTHETIC_TEXT = "示例文本 {index:03d}"
SYNTHETIC_FORMULA = "x^{{2}}+{index}"
SYNTHETIC_IMAGE_NAME = "images/synthetic-figure-{index}.jpg"


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def synthetic_text(index: int) -> str:
    return SYNTHETIC_TEXT.format(index=index)


def _desensitize_pruned(pruned: dict[str, Any]) -> dict[str, Any]:
    """Replace text and signed URLs, keep structure, coordinates and scores."""

    result = dict(pruned)
    texts = result.get("rec_texts")
    if isinstance(texts, list):
        result["rec_texts"] = [synthetic_text(index) for index, _ in enumerate(texts)]
    boxes = result.get("rec_boxes")
    if isinstance(boxes, list):
        result["rec_boxes"] = [list(box) if isinstance(box, list) else box for box in boxes]
    return result


def _desensitize_layout_payload(payload: dict[str, Any]) -> dict[str, Any]:
    record = dict(payload)
    record["logId"] = PLACEHOLDER_LOG_ID
    record["errorMsg"] = "Success"
    result = record.get("result")
    if not isinstance(result, dict):
        return record
    result = dict(result)
    record["result"] = result
    images = result.get("preprocessedImages")
    if isinstance(images, list):
        result["preprocessedImages"] = [
            {**item, "signedUrl": "https://example.invalid/signed-image"}
            if isinstance(item, dict)
            else item
            for item in images
        ]
    ocr_results = result.get("ocrResults")
    if isinstance(ocr_results, list):
        result["ocrResults"] = [
            {**item, "prunedResult": _desensitize_pruned(item["prunedResult"])}
            if isinstance(item, dict) and isinstance(item.get("prunedResult"), dict)
            else item
            for item in ocr_results
        ]
    layout_results = result.get("layoutParsingResults")
    if isinstance(layout_results, list):
        new_layouts = []
        for item in layout_results:
            if not isinstance(item, dict):
                new_layouts.append(item)
                continue
            item = dict(item)
            item["inputImage"] = "https://example.invalid/signed-input"
            output_images = item.get("outputImages")
            if isinstance(output_images, dict):
                item["outputImages"] = {
                    key: "https://example.invalid/signed-output"
                    for key in output_images
                }
            markdown = item.get("markdown")
            if isinstance(markdown, dict):
                markdown = dict(markdown)
                text = markdown.get("text")
                if isinstance(text, str):
                    markdown["text"] = "# 脱敏标题\n\n脱敏正文"
                images_map = markdown.get("images")
                if isinstance(images_map, dict):
                    markdown["images"] = {
                        key: "https://example.invalid/signed-image"
                        for key in images_map
                    }
                item["markdown"] = markdown
            pruned = item.get("prunedResult")
            if isinstance(pruned, dict):
                pruned = dict(pruned)
                pruned = _desensitize_pruned(pruned)
                parsing = pruned.get("parsing_res_list")
                if isinstance(parsing, list):
                    pruned["parsing_res_list"] = [
                        {**entry, "block_content": synthetic_text(index)}
                        if isinstance(entry, dict)
                        else entry
                        for index, entry in enumerate(parsing)
                    ]
                formulas = pruned.get("formula_res_list")
                if isinstance(formulas, list):
                    pruned["formula_res_list"] = [
                        {**entry, "rec_formula": SYNTHETIC_FORMULA.format(index=index)}
                        if isinstance(entry, dict)
                        else entry
                        for index, entry in enumerate(formulas)
                    ]
                overall = pruned.get("overall_ocr_res")
                if isinstance(overall, dict):
                    pruned["overall_ocr_res"] = _desensitize_pruned(overall)
                item["prunedResult"] = pruned
            new_layouts.append(item)
        result["layoutParsingResults"] = new_layouts
    return record


def build_paddle_fixture(source: Path, target: Path) -> dict[str, Any]:
    lines = source.read_text(encoding="utf-8").splitlines()
    payload = "\n".join(
        json.dumps(_desensitize_layout_payload(json.loads(line)), ensure_ascii=False)
        for line in lines
        if line.strip()
    )
    data = (payload + "\n").encode("utf-8")
    target.write_bytes(data)
    return {
        "file": target.name,
        "source": source.name,
        "provider": "paddleocr",
        "api_version": "api/v2",
        "desensitisation": "text, signed URLs, log id replaced; coordinates and scores kept",
    }


def _desensitize_content_item(
    item: Any, index: int, image_names: dict[str, str]
) -> Any:
    if not isinstance(item, dict):
        return item
    item = json.loads(json.dumps(item, ensure_ascii=False))
    content = item.get("content")
    if isinstance(content, dict):
        for key in ("paragraph_content", "title_content", "text_content", "list_content"):
            pieces = content.get(key)
            if isinstance(pieces, list):
                for position, piece in enumerate(pieces):
                    if not isinstance(piece, dict):
                        continue
                    piece_type = str(piece.get("type", "")).lower()
                    if "equation" in piece_type or piece_type in {"formula", "latex"}:
                        piece["content"] = SYNTHETIC_FORMULA.format(index=position)
                    else:
                        piece["content"] = synthetic_text(position)
        source = content.get("image_source")
        if isinstance(source, dict) and source.get("path"):
            original = str(source.get("path"))
            content["image_source"] = {
                "path": image_names.get(
                    original, SYNTHETIC_IMAGE_NAME.format(index=index)
                )
            }
    if isinstance(item.get("text"), str):
        item["text"] = synthetic_text(index)
    return item


def build_mineru_fixture(source: Path, target: Path) -> dict[str, Any]:
    with zipfile.ZipFile(source) as archive:
        members = {info.filename: archive.read(info) for info in archive.infolist()}
    image_names = {
        name: SYNTHETIC_IMAGE_NAME.format(index=index)
        for index, name in enumerate(
            sorted(name for name in members if name.startswith("images/"))
        )
    }
    out = io.BytesIO()
    written: list[str] = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            base = Path(name).name
            if base.endswith("_content_list_v2.json"):
                pages = json.loads(payload.decode("utf-8"))
                if isinstance(pages, list) and pages and isinstance(pages[0], list):
                    pages = [pages[0]]
                desensitized = [
                    [
                        _desensitize_content_item(item, index, image_names)
                        for index, item in enumerate(page)
                    ]
                    for page in pages
                ]
                archive.writestr(name, json.dumps(desensitized, ensure_ascii=False))
                written.append(name)
            elif base.endswith("_content_list.json"):
                items = json.loads(payload.decode("utf-8"))
                if isinstance(items, list):
                    items = [
                        _desensitize_content_item(item, index, image_names)
                        for index, item in enumerate(items)
                        if not isinstance(item, dict) or item.get("page_idx", 0) == 0
                    ]
                archive.writestr(name, json.dumps(items, ensure_ascii=False))
                written.append(name)
            elif base == "layout.json":
                layout = json.loads(payload.decode("utf-8"))
                pdf_info = layout.get("pdf_info")
                if isinstance(pdf_info, list):
                    layout["pdf_info"] = [
                        {"page_size": (page.get("page_size") if isinstance(page, dict) else None)}
                        for page in pdf_info[:1]
                    ]
                archive.writestr(name, json.dumps(layout, ensure_ascii=False))
                written.append(name)
            elif base.endswith("_model.json"):
                model = json.loads(payload.decode("utf-8"))
                if isinstance(model, list) and model and isinstance(model[0], list):
                    model = [model[0]]
                archive.writestr(name, json.dumps(model, ensure_ascii=False))
                written.append(name)
            elif base == "full.md":
                archive.writestr(name, "# 脱敏标题\n\n脱敏正文 $x^{2}+1$\n")
                written.append(name)
            elif name.startswith("images/") and name.endswith(".jpg"):
                synthetic_name = image_names.get(name, SYNTHETIC_IMAGE_NAME.format(index=0))
                archive.writestr(
                    synthetic_name,
                    b"\xff\xd8\xff\xe0synthetic-image-placeholder\xff\xd9",
                )
                written.append(synthetic_name)
            elif base.endswith("_origin.pdf"):
                continue
    data = out.getvalue()
    target.write_bytes(data)
    return {
        "file": target.name,
        "source": source.name,
        "provider": "mineru",
        "api_version": "api/v4",
        "desensitisation": (
            "text, formulas, image paths and origin pdf replaced; "
            "page geometry, model scores and structure kept"
        ),
        "members": written,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit-dir", type=Path, default=Path("audit/v1.1-p0"))
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).parent)
    args = parser.parse_args(argv)

    audit = args.audit_dir
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)

    entries = [
        build_paddle_fixture(
            audit / "paddle_raw" / "paddle_p0001_ocrv6.jsonl",
            output / "paddle_jobs_v2_ocrv6.jsonl",
        ),
        build_paddle_fixture(
            audit / "paddle_raw" / "paddle_p0001_structurev3.jsonl",
            output / "paddle_jobs_v2_structurev3.jsonl",
        ),
        build_mineru_fixture(
            audit / "mineru_raw" / "mineru_pdf6p.zip",
            output / "mineru_cloud_v4_page1.zip",
        ),
    ]
    for entry in entries:
        payload = (output / entry["file"]).read_bytes()
        entry["sha256"] = sha256_bytes(payload)
        entry["bytes"] = len(payload)

    manifest = {
        "fixture_version": "1.0.0",
        "source": "P0 audit package audit/v1.1-p0 (local, never committed)",
        "classification": "desensitised real provider responses",
        "not_a_real_response": (
            "these fixtures are transformed copies; the original audit package "
            "remains the only unmodified provider evidence"
        ),
        "fixtures": entries,
    }
    (output / "fixtures.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
