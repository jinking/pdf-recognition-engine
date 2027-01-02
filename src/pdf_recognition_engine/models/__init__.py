"""V1.2 canonical document data model, normalization, validation and migration."""

from .block import normalize_block_relations, validate_block
from .document import (
    MODEL_VERSION,
    migrate_document_to_v12,
    validate_document_model,
)
from .page import normalize_page_relations, validate_page
from .region import normalize_region, validate_region

__all__ = [
    "MODEL_VERSION",
    "migrate_document_to_v12",
    "normalize_block_relations",
    "normalize_page_relations",
    "normalize_region",
    "validate_block",
    "validate_document_model",
    "validate_page",
    "validate_region",
]
