"""Single source of truth for mechanical and human gate verdict literals."""
from __future__ import annotations

from enum import StrEnum


class Verdict(StrEnum):
    """Canonical verdict vocabulary enforced across omp_platform and MCP tools."""

    PASS = "PASS"
    EVIDENCE_COMPLETE = "EVIDENCE-COMPLETE"
    FAIL = "FAIL"
    FAIL_ACCEPTED = "FAIL-ACCEPTED"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "N/A"
    BLOCKED = "BLOCKED"


MECHANICAL_MAX_VERDICT = Verdict.EVIDENCE_COMPLETE
HUMAN_DECISION_VERDICTS = (Verdict.PASS, Verdict.FAIL_ACCEPTED)
ADVERSE_GATE_VERDICTS = (Verdict.FAIL, Verdict.FAIL_ACCEPTED, Verdict.BLOCKED)

__all__ = ["Verdict", "MECHANICAL_MAX_VERDICT", "HUMAN_DECISION_VERDICTS", "ADVERSE_GATE_VERDICTS"]
