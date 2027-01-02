"""Provider capability matching for quality-driven escalation."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any


def capabilities_for_route(route: str, provider: Any) -> frozenset[str]:
    """Return capabilities actually exposed by a route alias."""
    method = getattr(provider, "capabilities", None)
    if not callable(method):
        return frozenset()
    try:
        declared = method()
    except Exception:
        return frozenset()

    task_types = set(getattr(declared, "task_types", ()) or ())
    available: set[str] = set()
    if route == "paddle_text_ocr":
        if "text_ocr" in task_types:
            available.add("text_ocr")
        if bool(getattr(declared, "returns_coordinates", False)):
            available.add("coordinates")
        if bool(getattr(declared, "returns_regions", False)):
            available.add("regions")
        return frozenset(available)

    if task_types.intersection({"text_ocr", "document_structure", "document_structure_vl"}):
        available.add("text_ocr")
    if bool(getattr(declared, "supports_tables", False)):
        available.add("tables")
    if bool(getattr(declared, "supports_formulas", False)):
        available.add("formulas")
    if bool(getattr(declared, "returns_coordinates", False)):
        available.add("coordinates")
    if bool(getattr(declared, "supports_reading_order", False)):
        available.add("reading_order")
    if bool(getattr(declared, "returns_regions", False)):
        available.add("regions")
    return frozenset(available)


def provider_supports_capabilities(
    route: str, provider: Any, required: Collection[str]
) -> bool:
    required_set = frozenset(required)
    return bool(required_set) and required_set.issubset(
        capabilities_for_route(route, provider)
    )
