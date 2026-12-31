"""Create configured providers without printing or serializing credentials."""

from __future__ import annotations

from typing import Any

from ..config import Settings
from .mineru import MinerUProvider
from .paddle import PaddleOCRProvider


def build_providers(settings: Settings) -> dict[str, Any]:
    providers: dict[str, Any] = {}
    if settings.paddle_access_token:
        paddle = PaddleOCRProvider(settings)
        providers["paddle_text_ocr"] = paddle
        providers["paddle_structure"] = paddle
    if settings.mineru_api_key:
        providers["mineru_vlm"] = MinerUProvider(settings)
    return providers
