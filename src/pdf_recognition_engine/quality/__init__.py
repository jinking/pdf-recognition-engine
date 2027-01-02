"""V1.2 Quality Evaluator.

The evaluator never calls providers and never converts provider confidence
into recognition accuracy.  Each dimension produces its own status
(``pass`` / ``warning`` / ``fail`` / ``not_applicable``) with engineering
indicators separated from content metrics that require human-verified ground
truth.
"""

from .evaluator import evaluate_page_quality
from .models import (
    CONTENT_METRIC_NOTE,
    DIMENSION_STATUSES,
    DIMENSIONS,
    RECOMMENDED_ACTIONS,
    DimensionReport,
    Finding,
    QualityReport,
    content_not_measured,
)
from .policy import (
    CONTENT_FAILURE_CODES,
    FAILURE_TYPE_TO_CAPABILITY,
    QUALITY_POLICY_VERSION,
    decide_action,
    escalation_requirements,
    overall_status,
    required_capabilities,
)
from .reading_order import (
    detect_column_gutters,
    detect_columns,
    evaluate_reading_order,
    order_blocks_column_major,
)

__all__ = [
    "CONTENT_METRIC_NOTE",
    "DIMENSION_STATUSES",
    "CONTENT_FAILURE_CODES",
    "DIMENSIONS",
    "FAILURE_TYPE_TO_CAPABILITY",
    "QUALITY_POLICY_VERSION",
    "RECOMMENDED_ACTIONS",
    "DimensionReport",
    "Finding",
    "QualityReport",
    "content_not_measured",
    "decide_action",
    "detect_column_gutters",
    "detect_columns",
    "evaluate_page_quality",
    "evaluate_reading_order",
    "order_blocks_column_major",
    "overall_status",
    "escalation_requirements",
    "required_capabilities",
]
