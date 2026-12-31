"""Read-only recovery history. Never infer an improvement from an applied setting."""
from __future__ import annotations

import json
import math
from typing import Any

from ..store import RunStore


def _number(value):
    if type(value) in (int, float) and math.isfinite(value):
        return value
    return None


def _attempt(number, change, status, before=None, after=None, tx_id=None):
    return dict(attempt_number=number, change=change, status=status, tx_id=tx_id,
                before_residual=_number(before), after_residual=_number(after))


def _batches(row):
    if row.get("batches"):
        return row["batches"]
    for stage in reversed(row.get("stages") or []):
        if stage.get("batches"):
            return stage["batches"]
    return []


def _summary(row):
    last = row.get("last") or row.get("last_residuals") or {}
    pathology = row.get("pathology")
    ratio = row.get("max_residual_ratio", row.get("residual_ratio"))
    return dict(stage=row.get("stage"), batch=row.get("batch"),
                iteration=row.get("iteration", last.get("iter", row.get("total_steps_completed"))),
                max_residual_ratio=_number(ratio),
                pathology_count=len(pathology) if isinstance(pathology, (list, dict)) else None)


def _reflect(attempts, state):
    excluded = []
    for item in attempts:
        a, b = item["before_residual"], item["after_residual"]
        trend = "unknown"
        if a is not None and b is not None:
            trend = "improved" if b < a else "worsened" if b > a else "flat"
        item["trend"] = trend
        reason = None
        if item["status"] in {"rolled_back", "unknown-interrupted", "failed", "blocked"}:
            reason = item["status"]
        elif trend in {"worsened", "flat"}:
            reason = trend
        elif item is attempts[-1] and state.get("halted"):
            reason = state.get("halt_reason") or "halted"
        if reason and item["change"]:
            excluded.append(dict(attempt_number=item["attempt_number"], change=item["change"], reason=reason))
    return excluded


def build_recovery_trajectory(store: RunStore | None) -> dict[str, Any]:
    attempts, solves = [], []
    result = dict(available=store is not None, recovery_attempts=attempts, solve_transactions=solves,
                  batch_trend=[], excluded_hypotheses=[])
    if store is None:
        return result
    with store.read_snapshot() as view:
        state = view.get_recovery_state() or {}
        latest = (view.get_kv("solve_job") or {}).get("latest") or {}
        transactions = view.list_transactions()
        # A heartbeat keeps only the latest row. Preserve previous windows in event order.
        with view._connect() as db:
            samples = [json.loads(row[0]) for row in db.execute(
                "SELECT detail_json FROM events WHERE phase='solve' AND action='sample' ORDER BY seq")]

    for decision in state.get("history", []):
        details = decision.get("details") or {}
        change = details.get("change") or decision.get("change") or decision.get("proposed_changes")
        if not change:
            continue
        attempts.append(_attempt(decision.get("attempt_number", len(attempts)+1), change,
                                 decision.get("status", decision.get("action", "unknown")),
                                 details.get("before_residual", decision.get("before_residual")),
                                 details.get("after_residual", decision.get("after_residual"))))

    fallback = []
    for tx in transactions:
        request = json.loads(tx["request_json"])
        readback = json.loads(tx["readback_json"] or "{}")
        error = json.loads(tx["error_json"] or "{}")
        if tx["layer"] == "solve":
            ref = tx["checkpoint_ref"]
            solves.append(dict(tx_id=tx["tx_id"], status=tx["status"], error=error.get("detail") or error.get("stage"),
                               checkpoint_ref=ref, has_valid_checkpoint=bool(
                                   ref and tx["outcome"] in ("rollback_verified", "committed")
                                   and not ref.startswith("empty-owned:"))))
            fallback = _batches(error) or _batches(readback) or fallback
        recovery = request.get("patch", {}).get("recovery")
        if not recovery and tx["layer"] in ("recover", "recovery"):
            recovery = request
        operation = request.get("operation")
        if isinstance(operation, dict) and "recovery_stage" in operation:
            recorded = readback.get("methods", {}).get("recoveries") or []
            recovery = dict(current_residual=operation.get("before"),
                            proposed_changes=recorded[-1]["change"] if recorded else {})
        if not recovery:
            continue
        change = recovery.get("proposed_changes") or recovery.get("change") or {}
        match = next((row for row in attempts if not row["tx_id"] and (not change or row["change"] == change)), None)
        if match is None:
            match = _attempt(len(attempts)+1, change, tx["status"])
            attempts.append(match)
        match.update(status=tx["status"], tx_id=tx["tx_id"])
        before = recovery.get("current_residual", recovery.get("before_residual"))
        after = readback.get("after_residual", readback.get("current_residual", error.get("after_residual")))
        if _number(before) is not None:
            match["before_residual"] = before
        if _number(after) is not None:
            match["after_residual"] = after

    batches = _batches(latest) or samples or fallback
    if latest and not _batches(latest) and (not batches or latest != batches[-1]):
        batches = [*batches, latest]
    trials = [row for row in batches if "trial_ratio_after" in row]
    # A partial history must not assign a later window to an unrelated control.
    for index, trial in enumerate(trials):
        before = _number(trial.get("trial_ratio_before"))
        if before is None:
            continue
        eligible = [a for a in attempts if a["after_residual"] is None and a["before_residual"] == before]
        if len(trials) == len(attempts) and attempts[index]["before_residual"] in (None, before):
            eligible = [attempts[index]]
        if len(eligible) == 1:
            eligible[0].update(before_residual=before, after_residual=_number(trial["trial_ratio_after"]))
    result.update(batch_trend=[_summary(row) for row in batches],
                  excluded_hypotheses=_reflect(attempts, state))
    return result
