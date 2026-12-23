"""Quarantine narrowly evidenced recovery observations during authorized delivery."""
from __future__ import annotations

import hashlib
import json
import math
import re
from statistics import fmean

from ..security import resolve_confined_path
from ..store import RunStore
from .context import MemoryContext
from .flywheel import distill_candidate

_CONTROLS = {"urf_pressure", "urf_momentum"}


def _adjustment(payload):
    changes = payload.get("proposed_changes") or {}
    if len(changes) != 1:
        return None
    name, value = next(iter(changes.items()))
    if name in _CONTROLS and type(value) in (float, int) and 0 < value <= 1:
        return name, value
    return None


def rollback_pairs(transactions, snapshot):
    """Only adjacent, verified same-control retries. A setting readback is not convergence."""
    for failed, fixed in zip(transactions, transactions[1:]):
        if (failed["status"] != "rolled_back" or fixed["status"] != "committed"
                or any(t["layer"] != "solve" or t["resolution"] or not t["checkpoint_ref"]
                       for t in (failed, fixed))):
            continue
        err = json.loads(failed["error_json"] or "{}")
        if err.get("stage") != "apply_or_readback" or not err.get("detail", "").startswith("ValueError: readback mismatch:"):
            continue
        a, b = (json.loads(t["request_json"]) for t in (failed, fixed))
        backend = a.get("backend", "")
        if (not snapshot or a.get("snapshot_sha256") != snapshot or b.get("snapshot_sha256") != snapshot
                or backend != b.get("backend") or not (backend.startswith("pyfluent-") or backend == "fake-fluent-m0")):
            continue
        before, after = (r.get("patch", {}).get("recovery", {}) for r in (a, b))
        symptom = before.get("symptom")
        if symptom not in {"slow_convergence", "stagnation", "divergence"} or symptom != after.get("symptom"):
            continue
        old, new = _adjustment(before), _adjustment(after)
        if not old or not new or old[0] != new[0] or old[1] == new[1]:
            continue
        key = new[0]
        observed = json.loads(fixed["readback_json"] or "{}")
        if (observed != {key: new[1]} or a["expected_readback"] != {key: old[1]}
                or b["expected_readback"] != observed or f"'{key}'" not in err["detail"]):
            continue
        yield dict(kind="readback_mismatch", key=key, tx_id=fixed["tx_id"], prior=failed["tx_id"],
                   simulated=backend == "fake-fluent-m0", symptom=symptom)


def trial_observations(receipt, source, spec, transactions):
    """Recompute the measured recovery window, including its frozen plan and checkpoint."""
    methods = receipt["methods"]
    committed = {t["tx_id"]: t for t in transactions if t["status"] == "committed" and t["layer"] == "solve"}
    for index, step in enumerate(methods.get("recoveries", [])):
        stage, batch = step["stage"], step["batch"]
        if type(stage) is not int or stage < 0 or type(batch) is not int or batch < 1:
            continue
        tx = committed.get(step["tx_id"])
        if not tx or not step["checkpoint"] or step["checkpoint"] != tx["checkpoint_ref"]:
            continue
        cfg = spec["solution"]["stages"][stage]["monitor"]
        if index >= len(cfg["recovery"]) or cfg["recovery"][index] != step["change"]:
            continue
        check = _adjustment(dict(proposed_changes=step["change"]))
        if not check or methods.get("reloaded_recovery", {}).get(check[0]) != check[1]:
            continue
        rows = receipt["stages"][stage]["batches"]
        trigger, window = rows[batch-1], rows[batch:batch+cfg["window"]]
        if trigger["decision"] != "recover" or len(window) != cfg["window"]:
            continue
        before = trigger["current_ratio"]
        values = [r["residual_ratio"] for r in window]
        if not all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in [before, *values]):
            continue
        after = fmean(values)
        if (after >= before or window[-1].get("trial_ratio_before") != before
                or window[-1].get("trial_ratio_after") != after):
            continue
        yield dict(kind="stagnation", key=check[0], tx_id=step["tx_id"], prior=source["tx_id"],
                   simulated=False, symptom="stagnation", receipt=source["receipt_sha256"])


def learn_on_delivery(store: RunStore, context: MemoryContext) -> dict:
    """Call only on L5 delivery. A candidate never changes the active retrieval corpus."""
    grant = store.get_active_grant()
    if (not context.project or not grant or grant["scope"] == "read-only" or "deliver" not in grant["allow_actions"]
            or store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get("halted")):
        return dict(status="ineligible", items=[])
    spec = context.spec
    if spec.get("schema_version") != 2:
        return dict(status="ineligible", items=[])
    snapshot = store.get_kv("spec_snapshot_sha256")
    txs = store.list_transactions()
    records = list(rollback_pairs(txs, snapshot))
    if txs and (store.get_recovery_state() or {}).get("attempts") and any(
            (stage.get("monitor") or {}).get("recovery") for stage in (spec.get("solution") or {}).get("stages", [])):
        from ..post.solve_evidence import evidence_check, verified_solution
        if evidence_check(store, spec)["verdict"] == "EVIDENCE-COMPLETE":
            receipt, source = verified_solution(store, verify_fields=True)
            records.extend(trial_observations(receipt, source, spec, txs))
    results = []
    previous = {r["detail"]["digest"] for r in store.memory_history() if r["action"] == "memory_candidate"}
    for record in records:
        if not all(re.fullmatch(r"tx-[0-9a-f]+", record[f]) for f in ("tx_id", "prior")):
            continue
        digest = hashlib.sha256(json.dumps([snapshot, record], sort_keys=True).encode()).hexdigest()
        if digest in previous:
            continue
        project = store.run_dir.parent.parent
        folder = resolve_confined_path(project / "memory/candidates", [project])
        measured = record["kind"] == "stagnation"
        note = ("监测窗口内残差比下降，终解重载与证据检查通过。仍需独立复核适用性。" if measured
                else "首次设置回读不一致，已验证回滚。调整后仅证实参数回读一致，未据此证明收敛。")
        if record["simulated"]:
            note = "离线模拟记录，禁止晋级。" + note
        key = record["key"]
        result = distill_candidate(
            candidates_dir=folder, title=f"单变量恢复复核 {key}", solver_type=spec["physics"]["solver"],
            turbulence=spec["physics"]["turbulence"], error_code=record["kind"],
            symptom_pattern="stagnation" if measured else "readback mismatch",
            minimal_fix=f"核查检查点和预算，按已批准的计划单独调整 {key}，复核回读和后续监测。",
            verified_result=note, evidence_ref=f"receipt-{digest}", receipt_digest=digest,
            simulated=record["simulated"])
        detail = dict(stage="L3", card_id=result["card_id"], digest=digest, reason=note,
                      tx_id=record["tx_id"], related_tx=record["prior"], simulated=record["simulated"])
        store.append_event(phase="deliver", action="memory_candidate", target=digest, mutating=True,
                           status="quarantined", detail=detail)
        previous.add(digest)
        results.append(result)
    return dict(status="quarantined" if results else "no_new_evidence", items=results)
