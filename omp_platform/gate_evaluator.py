"""Runtime gate planning: measured run facts in, contract-consistent verdicts out.

``GuardedFluentRun`` collects the facts of a run; this module owns the policy that turns
them into ``gates.json`` entries. It is the single runtime seam for three rules the
validator already enforces:

  - dependency propagation from ``gate_table.default_contract()`` (upstream failures block
    dependent claims; peers never carry each other),
  - attribution of each ``preflight_bundle.json`` blocker to the gate it blocks, including
    ``baseline_audit``, with ``delivery`` seeing every blocker,
  - preservation of a named ``FAIL-ACCEPTED`` signoff so a decision made on an earlier
    verdict is not silently erased when the runtime re-plans the gates.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from .evidence_io import RunArtifactStore
from .signoff import validate_signoff

ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"

PREFLIGHT_BUNDLE_REL = "derived/preflight_bundle.json"
DELIVERY_GATE = "delivery"
POSITIVE_VERDICTS = frozenset({"PASS", "EVIDENCE-COMPLETE"})
BLOCKING_VERDICTS = frozenset({"FAIL", "UNKNOWN", "BLOCKED"})
ACCEPTED_VERDICT = "FAIL-ACCEPTED"
CITED_VERDICTS = frozenset({"PASS", "EVIDENCE-COMPLETE", "FAIL", ACCEPTED_VERDICT})

_EMPTY_SPEC: dict[str, Any] = {
    "verdict": "UNKNOWN",
    "reason": "The wrapper produced no evidence for this declared gate.",
    "evidence": [],
    "observed": None,
    "criteria": None,
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_contract() -> Any:
    """Load the package gate contract from the stdlib skill kernel (one-way import)."""
    if str(SKILL_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SKILL_SCRIPTS))
    from gate_table import default_contract

    return default_contract()


def preflight_blockers(run_dir: str | Path) -> list[dict[str, Any]]:
    """Return the blocker records of the run's preflight bundle, if one exists."""
    path = RunArtifactStore(run_dir).path_for(PREFLIGHT_BUNDLE_REL)
    if not path.is_file():
        return []
    try:
        bundle = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    blockers = bundle.get("blockers") if isinstance(bundle, dict) else None
    return [blocker for blocker in blockers or [] if isinstance(blocker, dict)]


def blockers_for_gate(name: str, blockers: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Attribute preflight blockers to one gate; delivery answers for every blocker."""
    if name == DELIVERY_GATE:
        return list(blockers)
    return [blocker for blocker in blockers if blocker.get("gate") == name]


def _signed_entries(run_dir: Path) -> dict[str, dict[str, Any]]:
    """Return prior PASS/FAIL-ACCEPTED entries whose version-bound signoff is still valid."""
    store = RunArtifactStore(run_dir)
    try:
        doc = json.loads(store.path_for("gates.json").read_text(encoding="utf-8"))
        json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    entries = doc.get("gates") if isinstance(doc, dict) else None
    signed: dict[str, dict[str, Any]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict) or entry.get("verdict") not in {"PASS", ACCEPTED_VERDICT}:
            continue
        if not validate_signoff(run_dir, entry):
            signed[str(entry.get("name"))] = entry
    return signed


def evaluate_run_gates(
    plan: Mapping[str, Mapping[str, Any]],
    *,
    declared: Sequence[str],
    run_dir: str | Path,
    contract: Any = None,
    evaluated_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Build ``gates.json`` entries from measured facts under the validator's contract.

    ``plan`` maps each gate the runtime could judge to a dict with ``verdict``, ``reason``,
    ``evidence``, ``observed`` and ``criteria``. Gates without a plan stay ``UNKNOWN``.
    """
    base = Path(run_dir)
    contract = contract if contract is not None else _default_contract()
    blockers = preflight_blockers(base)
    signed = _signed_entries(base)
    stamp = evaluated_utc or _utc_now()
    verdicts: dict[str, str] = {}
    entries: dict[str, dict[str, Any]] = {}

    # Evaluate in contract dependency order so an upstream verdict exists before any
    # dependent gate asks for it; emit in the caller's declared order.
    order = [name for name in contract.dependency_order if name in declared]
    order += [name for name in declared if name not in order]

    for name in order:
        spec = plan.get(name) or _EMPTY_SPEC
        verdict = str(spec.get("verdict") or "UNKNOWN")
        reason = str(spec.get("reason") or "")
        accepted_by = consequence = approver = approval_method = signoff = None

        previous = signed.get(name)
        if previous is not None:
            verdict = str(previous.get("verdict"))
            reason = str(previous.get("reason") or reason)
            accepted_by = previous.get("accepted_by")
            consequence = previous.get("consequence")
            approver = previous.get("approver")
            approval_method = previous.get("approval_method")
            signoff = previous.get("signoff")
        if verdict in POSITIVE_VERDICTS:
            blocked = blockers_for_gate(name, blockers)
            if blocked:
                codes = ", ".join(
                    str(blocker.get("code") or blocker.get("check") or "preflight-blocker")
                    for blocker in blocked
                )
                verdict = "FAIL"
                reason = f"Preflight blockers unresolved for {name}: {codes}; {reason}"

        if verdict in POSITIVE_VERDICTS:
            upstream_blockers = [
                f"{upstream}={verdicts.get(upstream, 'MISSING')}"
                for upstream in sorted(contract.upstream(name))
                if upstream in declared
                and verdicts.get(upstream, "MISSING") in BLOCKING_VERDICTS | {"MISSING"}
            ]
            if upstream_blockers:
                verdict = "UNKNOWN"
                reason = f"Blocked by upstream {', '.join(upstream_blockers)}; {reason}"

        cited = [
            rel
            for rel in ((previous or spec).get("evidence") or [])
            if RunArtifactStore(base).path_for(str(rel).replace("\\", "/")).is_file()
        ]
        if verdict in CITED_VERDICTS and not cited:
            verdict = "UNKNOWN"
            reason = f"Evidence artifacts were absent at exit; {reason}"
        if verdict != ACCEPTED_VERDICT:
            accepted_by = consequence = None
        if previous is not None and verdict != previous.get("verdict"):
            approver = approval_method = signoff = None

        verdicts[name] = verdict
        definition = contract.gates[name]
        entries[name] = {
            "name": name,
            "premise": definition.premise_id,
            "criterion_ids": list(spec.get("criteria") or []),
            "verdict": verdict,
            "reason": reason,
            "observed": spec.get("observed") or {"value": None, "units": "", "window": ""},
            "evidence": cited,
            "evaluated_utc": stamp,
            "approver": approver,
            "approval_method": approval_method,
            "accepted_by": accepted_by,
            "consequence": consequence,
            "signoff": signoff,
        }
    return [entries[name] for name in declared]


__all__ = [
    "ACCEPTED_VERDICT",
    "BLOCKING_VERDICTS",
    "DELIVERY_GATE",
    "POSITIVE_VERDICTS",
    "PREFLIGHT_BUNDLE_REL",
    "blockers_for_gate",
    "evaluate_run_gates",
    "preflight_blockers",
]
