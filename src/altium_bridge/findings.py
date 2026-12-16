"""Shared finding model for design checks.

Kept in its own module so checks can live in separate files without importing
the whole ``analysis`` module (and without creating import cycles).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Finding:
    severity: str  # "error" | "warning" | "info"
    check: str
    designator: str | None
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "severity": self.severity,
            "check": self.check,
            "designator": self.designator,
            "message": self.message,
        }
        if self.evidence:
            out["evidence"] = self.evidence
        return out
