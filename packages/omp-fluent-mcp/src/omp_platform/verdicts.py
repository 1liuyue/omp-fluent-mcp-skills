"""Canonical gate-verdict vocabulary for runtime platform modules.

The portable evidence contract owns the verdict set. Runtime code imports these
names instead of repeating string literals, so a contract change cannot leave
gate planning, summaries and closure checks on different vocabularies.
"""
from __future__ import annotations

from .evidence import load_evidence_module

_CONTRACT = load_evidence_module("gate_table").default_contract()
VERDICTS = frozenset(_CONTRACT.verdicts)

PASS = "PASS"
EVIDENCE_COMPLETE = "EVIDENCE-COMPLETE"
FAIL = "FAIL"
FAIL_ACCEPTED = "FAIL-ACCEPTED"
UNKNOWN = "UNKNOWN"
NOT_APPLICABLE = "N/A"
BLOCKED = "BLOCKED"

POSITIVE_VERDICTS = frozenset({PASS, EVIDENCE_COMPLETE})
BLOCKING_VERDICTS = frozenset({FAIL, UNKNOWN, BLOCKED})
CITED_VERDICTS = frozenset({PASS, EVIDENCE_COMPLETE, FAIL, FAIL_ACCEPTED})
CLOSED_VERDICTS = frozenset({PASS, NOT_APPLICABLE})
ACCEPTED_VERDICT = FAIL_ACCEPTED

if frozenset({PASS, EVIDENCE_COMPLETE, FAIL, FAIL_ACCEPTED, UNKNOWN, NOT_APPLICABLE, BLOCKED}) != VERDICTS:
    raise RuntimeError("omp_platform.verdicts is out of sync with the gate contract")

__all__ = [
    "VERDICTS",
    "PASS",
    "EVIDENCE_COMPLETE",
    "FAIL",
    "FAIL_ACCEPTED",
    "UNKNOWN",
    "NOT_APPLICABLE",
    "BLOCKED",
    "POSITIVE_VERDICTS",
    "BLOCKING_VERDICTS",
    "CITED_VERDICTS",
    "CLOSED_VERDICTS",
    "ACCEPTED_VERDICT",
]
