"""Provider adapters that turn raw provider payloads into unified regions."""

from .base import deduplicate_blocks, page_context_from_input

__all__ = ["deduplicate_blocks", "page_context_from_input"]
