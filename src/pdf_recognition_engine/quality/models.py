"""Quality evaluation data structures shared by every quality dimension."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DIMENSION_STATUSES = ("pass", "warning", "fail", "not_applicable")
RECOMMENDED_ACTIONS = ("accept", "retry", "escalate", "partial", "review")
DIMENSIONS = (
    "text",
    "structure",
    "table",
    "formula",
    "reading_order",
    "coordinate",
    "asset",
)

CONTENT_METRIC_NOTE = (
    "Requires human-verified ground truth; provider confidence/scores are never "
    "treated as recognition accuracy."
)


def content_not_measured(reason: str = CONTENT_METRIC_NOTE) -> dict[str, Any]:
    return {"status": "not_measured", "reason": reason}


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "message": self.message}


@dataclass
class DimensionReport:
    dimension: str
    applicable: bool = True
    findings: list[Finding] = field(default_factory=list)
    engineering_indicators: dict[str, Any] = field(default_factory=dict)
    content_indicators: dict[str, Any] = field(default_factory=content_not_measured)

    def failure(self, code: str, message: str) -> None:
        self.findings.append(Finding(code, "failure", message))

    def warning(self, code: str, message: str) -> None:
        self.findings.append(Finding(code, "warning", message))

    @property
    def status(self) -> str:
        if not self.applicable:
            return "not_applicable"
        if any(finding.severity == "failure" for finding in self.findings):
            return "fail"
        if any(finding.severity == "warning" for finding in self.findings):
            return "warning"
        return "pass"

    @property
    def failures(self) -> list[str]:
        return [
            finding.message
            for finding in self.findings
            if finding.severity == "failure"
        ]

    @property
    def warnings(self) -> list[str]:
        return [
            finding.message
            for finding in self.findings
            if finding.severity == "warning"
        ]

    @property
    def finding_codes(self) -> list[str]:
        return [finding.code for finding in self.findings]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "status": self.status,
            "findings": [finding.to_dict() for finding in self.findings],
            "engineering_indicators": dict(self.engineering_indicators),
            "content_indicators": dict(self.content_indicators),
        }


@dataclass
class QualityReport:
    page_number: int
    dimensions: dict[str, DimensionReport]
    overall_status: str
    hard_failures: list[str]
    warnings: list[str]
    recommended_action: str
    quality_policy_version: str
    decision_reasons: list[str] = field(default_factory=list)
    required_capabilities: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "dimensions": {
                name: self.dimensions[name].to_dict() for name in DIMENSIONS
            },
            "overall_status": self.overall_status,
            "hard_failures": list(self.hard_failures),
            "warnings": list(self.warnings),
            "recommended_action": self.recommended_action,
            "quality_policy_version": self.quality_policy_version,
            "decision_reasons": list(self.decision_reasons),
            "required_capabilities": list(self.required_capabilities),
        }
