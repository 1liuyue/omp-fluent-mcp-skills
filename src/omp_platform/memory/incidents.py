"""Diagnostic hints are data. Only the frozen monitor policy supplies automatic adjustments."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ..recovery import HARD_BOUNDARY_REASONS
from ..store import RunStore
from .context import open_memory
from .store import resolve_default_memory_root
from .history import summary_receipt

SIGNAL_TOPICS = {
    "stagnation": "heuristics/residual-stagnation-diagnosis",
    "oscillation": "heuristics/residual-oscillation-diagnosis",
    "false_convergence": "heuristics/false-convergence-diagnosis",
    "divergence": "heuristics/divergence-recovery-matrix",
}


def incident_advice(store: RunStore | None, symptom: str, *, stage: str = "L3", error_code: str = "",
                    root: Path | None = None, allowed_roots=None, in_worker: bool = False,
                    signals: tuple[str, ...] = ()) -> dict:
    """Look up a diagnostic without recording the error, matching regex or card body."""
    base = dict(stage=stage, advisory_only=True)
    route = 'review'
    try:
        pending = store.has_unresolved_transactions() if store and not in_worker else ()
        if pending:
            route = ('reconcile_out_of_band' if any(tx['status'] == 'unknown-interrupted' for tx in pending)
                     else 'monitor_pending')
        scope = open_memory(root or resolve_default_memory_root(), run=store, allowed_roots=allowed_roots)
        stop = (symptom in HARD_BOUNDARY_REASONS or error_code in HARD_BOUNDARY_REASONS
                or bool(store and (store.get_recovery_state() or {}).get("halted")))
        hits = scope.cards.recall_pitfalls(error_text=symptom[:4096], error_code=error_code, context=scope.task)
        topics = [SIGNAL_TOPICS[k] for k in (signals or (symptom,)) if k in SIGNAL_TOPICS]
        items = scope.cards.topic_summaries(topics, stage=stage, context=scope.task)
        for hit in hits:
            card = scope.cards.read_l2(hit["id"])
            if stage in card["stage"] or "all" in card["stage"]:
                items.append({k: hit[k] for k in ("id", "title", "summary", "layer", "severity")})
        if stage == "L3":
            rules = scope.cards.recall_l1(stage=stage, tags=["recovery"], context=scope.task, top_k=1)
            items.extend(rule for rule in rules if not any(i["id"] == rule["id"] for i in items))
        if symptom in {"negative_cell_volume", "mesh_topology_corrupt"}:
            items.extend(scope.cards.recall_l1(stage="L2", tags=["orthogonal-quality"], top_k=1))
        if not pending:
            if stop:
                route = "halt"
            elif stage == "L3" and symptom == "stagnation" and len(signals) <= 1:
                route = "check_frozen_policy"
        return dict(**base, status="ok", items=items, next_step=route)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, sqlite3.Error) as exc:
        return dict(**base, status="unavailable", items=[], next_step=route,
                    error_code=getattr(exc, "code", "memory_context_unavailable"))


def recall_diagnosis(store, diagnosis, previous=None, *, in_worker=False):
    """One lookup per continuous episode. Historical replay has no solver action."""
    signals = tuple(diagnosis["signals"])
    if not signals:
        return None
    if previous and signals == tuple(previous["signals"]):
        return dict(previous, onset=False)
    advice = incident_advice(store, signals[0], signals=signals, in_worker=in_worker)
    return dict(summary_receipt(advice), signals=list(signals), onset=True,
                iteration=diagnosis["iteration"], advisory_only=True)


def frozen_step(store: RunStore, index: int, attempt: int) -> dict | None:
    """Select exactly the next authorized-plan entry, never a value from a memory card."""
    if type(index) is not int or index < 0 or attempt < 0:
        return None
    check = store.verify_spec_snapshot_integrity()
    if not check.get("ok") or not check.get("anchored") or not store.get_kv("spec_snapshot_sha256"):
        return None
    stages = (check["spec"].get("execution") or {}).get("stages", [])
    if index >= len(stages):
        return None
    sequence = (stages[index].get("monitor") or {}).get("recovery", [])
    return sequence[attempt] if attempt < len(sequence) else None
