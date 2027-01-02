"""Page text quality dimension (engineering checks only)."""

from __future__ import annotations

from typing import Any

from .models import DimensionReport


def _block_text(block: dict[str, Any]) -> str:
    value = block.get("final_text")
    if not isinstance(value, str) or not value:
        value = block.get("text")
    return value if isinstance(value, str) else ""


def evaluate_text(page: dict[str, Any], features: dict[str, Any]) -> DimensionReport:
    report = DimensionReport("text")
    blocks = [block for block in page.get("blocks", []) if isinstance(block, dict)]
    if page.get("status") == "skipped":
        report.applicable = False
        return report

    texts = [_block_text(block) for block in blocks]
    nonempty_texts = [text for text in texts if text.strip()]
    joined = "\n".join(nonempty_texts)
    characters = len("".join(joined.split()))
    replacement_count = joined.count("\ufffd")
    control_count = sum(
        1 for char in joined if ord(char) < 32 and char not in "\n\r\t"
    )
    structural_blocks = [
        block
        for block in blocks
        if block.get("type") in {"table", "formula", "figure"}
    ]
    has_content = bool(nonempty_texts or structural_blocks)
    source_type = str(features.get("source_type") or page.get("source_type") or "")
    expected_native_chars = int(features.get("extractable_char_count") or 0)
    native_text_expected = (
        source_type in {"native_pdf", "hybrid"} and expected_native_chars >= 20
    )

    report.engineering_indicators = {
        "block_count": len(blocks),
        "text_block_count": len(nonempty_texts),
        "character_count": characters,
        "replacement_character_count": replacement_count,
        "control_character_count": control_count,
        "native_text_expected": native_text_expected,
        "preflight_extractable_char_count": expected_native_chars,
        "page_status": page.get("status"),
    }

    if not has_content:
        if page.get("status") in {"failed", "partial"} or native_text_expected or page.get("route") != "native_pdf":
            report.failure(
                "expected_text_missing",
                "No text or structural content was produced for a page expected to contain content",
            )
        else:
            report.failure(
                "expected_text_missing",
                "Page produced no text or structural content",
            )
        return report

    if native_text_expected:
        if characters == 0:
            report.failure(
                "expected_text_missing",
                "Native text layer was expected but the page output contains no text",
            )
        elif characters < max(1, expected_native_chars // 5) and characters < 20:
            report.warning(
                "possible_text_loss",
                f"Output text characters ({characters}) are far below the native text layer count ({expected_native_chars})",
            )

    if replacement_count:
        ratio = replacement_count / max(characters, 1)
        message = f"Replacement characters detected in output text (ratio={ratio:.4f})"
        if ratio >= 0.10:
            report.failure("replacement_characters", message)
        else:
            report.warning("replacement_characters", message)
    if control_count:
        report.warning(
            "control_characters",
            f"Non-whitespace control characters detected in output text ({control_count})",
        )

    empty_text_blocks = sum(
        1
        for block in blocks
        if block.get("type") not in {"table", "figure"}
        and not _block_text(block).strip()
    )
    if empty_text_blocks and len(blocks) <= empty_text_blocks:
        report.failure(
            "empty_text_blocks",
            "All content blocks have empty text",
        )
    elif empty_text_blocks:
        report.warning(
            "empty_text_blocks",
            f"{empty_text_blocks} block(s) have empty text",
        )
    if not nonempty_texts and structural_blocks:
        report.warning(
            "no_text_content",
            "Page contains only structural blocks and no extracted text",
        )
    return report
