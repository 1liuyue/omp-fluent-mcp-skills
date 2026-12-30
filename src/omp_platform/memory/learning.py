"""Quarantine narrowly evidenced recovery observations during authorized delivery."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from statistics import fmean

from ..security import resolve_confined_path
from ..store import RunStore, grant_allows, transaction_outcome
from .context import MemoryContext
from .store import MemoryError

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
        if (transaction_outcome(failed) != "rollback_verified" or fixed["status"] != "committed"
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
        if (_adjustment({"proposed_changes": observed}) != new
                or a.get("expected_readback") != {key: old[1]} or b.get("expected_readback") != observed
                or f"'{key}'" not in err["detail"]):
            continue
        yield dict(kind="readback_mismatch", key=key, tx_id=fixed["tx_id"], prior=failed["tx_id"],
                   simulated=backend == "fake-fluent-m0", symptom=symptom)


def _trial_chain(parts, terminal, steps, index, trigger, window):
    """The recovery is its own segment, between the trigger and the first trial window."""
    step = steps[index]
    stage = step["stage"]
    pos = next((i for i, tx in enumerate(parts) if tx["tx_id"] == step["tx_id"]), -1)
    if not 0 < pos < len(parts) - 1:
        return False
    prior, adjustment, trial = parts[pos-1:pos+2]
    snapshot = json.loads(terminal["request_json"]).get("snapshot_sha256")
    if not snapshot or not step["checkpoint"] or step["checkpoint"] != adjustment["checkpoint_ref"]:
        return False
    chain = []
    for tx in (prior, adjustment, trial):
        request = json.loads(tx["request_json"])
        number = request.get("segment")
        if (type(number) is not int or tx["idempotency_key"] != f"{terminal['idempotency_key']}:part:{number}"
                or tx["preview_sha256"] != terminal["preview_sha256"] or request.get("snapshot_sha256") != snapshot):
            return False
        state = json.loads(tx["readback_json"] or "{}")
        if state.get("segment") != number or state.get("stage") != stage:
            return False
        chain.append((request, state))
    (initial, start), (request, changed), (following, end) = chain
    operation = request.get("operation")
    return (initial["segment"] + 1 == request["segment"] == following["segment"] - 1
            and isinstance(operation, dict) and operation.get("recovery_stage") == stage
            and operation.get("before") == trigger["current_ratio"]
            and isinstance(initial.get("operation"), dict) and isinstance(following.get("operation"), dict)
            and initial["operation"].get("iterate_stage") == following["operation"].get("iterate_stage") == stage
            and start["resume_ref"] == request.get("checkpoint") == step["checkpoint"]
            and changed["resume_ref"] == following.get("checkpoint") == trial["checkpoint_ref"]
            and changed.get("batches") == [] and changed["methods"]["recoveries"] == steps[:index+1]
            and trigger["tx_id"] == prior["tx_id"] and start["batches"][-1:] == [trigger]
            and all(r["tx_id"] == trial["tx_id"] for r in window)
            and end["batches"][:len(window)] == window)


def trial_observations(receipt, source, spec, transactions):
    """Recompute the measured recovery window, including its frozen plan and checkpoint."""
    methods = receipt["methods"]
    steps = methods.get("recoveries", [])
    if not steps:
        return
    committed = [t for t in transactions if t["layer"] == "solve" and transaction_outcome(t) == "committed"]
    if not committed or committed[-1]["tx_id"] != source["tx_id"]:
        return
    terminal = committed.pop()
    if json.loads(terminal["request_json"]).get("patch") != {"solve_spec": True}:
        return
    for index, step in enumerate(steps):
        stage, batch = step["stage"], step["batch"]
        if type(stage) is not int or stage < 0 or type(batch) is not int or batch < 1:
            continue
        cfg = spec["execution"]["stages"][stage]["monitor"]
        if index >= len(cfg["recovery"]) or cfg["recovery"][index] != step["change"]:
            continue
        check = _adjustment(dict(proposed_changes=step["change"]))
        reloaded = methods.get("reloaded_recovery", {}).get(check[0]) if check else None
        if type(reloaded) not in (float, int) or reloaded != check[1]:
            continue
        rows = receipt["stages"][stage]["batches"]
        trigger, window = rows[batch-1], rows[batch:batch+cfg["window"]]
        # Older controllers could request a trial even with conflicting diagnostics.
        # Never turn those signals into advice for a pure plateau.
        if cfg.get("policy_version") == 3 or "diagnosis" in trigger:
            if trigger.get("diagnosis", {}).get("signals") != ["stagnation"]:
                continue
        if (trigger["decision"] != "recover" or len(window) != cfg["window"]
                or not _trial_chain(committed, terminal, steps, index, trigger, window)):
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


def _observations(store, spec, snapshot, txs):
    yield from rollback_pairs(txs, snapshot)
    if txs and (store.get_recovery_state() or {}).get("attempts") and any(
            (stage.get("monitor") or {}).get("recovery") for stage in (spec.get("execution") or {}).get("stages", [])):
        from ..post.solve_evidence import evidence_check, verified_solution
        if evidence_check(store, spec)["verdict"] == "EVIDENCE-COMPLETE":
            receipt, source = verified_solution(store, verify_fields=True)
            yield from trial_observations(receipt, source, spec, txs)


def _candidates(store, spec, snapshot, txs):
    for record in _observations(store, spec, snapshot, txs):
        if not all(re.fullmatch(r"tx-[0-9a-f]+", record[f]) for f in ("tx_id", "prior")):
            continue
        digest = hashlib.sha256(json.dumps([snapshot, record], sort_keys=True).encode()).hexdigest()
        measured = record["kind"] == "stagnation"
        note = ("监测窗口内残差比下降，终解重载与证据检查通过。仍需独立复核适用性。" if measured
                else "首次设置回读不一致，已验证回滚。调整后仅证实参数回读一致，未据此证明收敛。")
        if record["simulated"]:
            note = "离线模拟记录，禁止晋级。" + note
        key = record["key"]
        fields = dict(
            title=f"单变量恢复复核 {key}", solver_type=spec["physics"]["flow"]["solver"],
            turbulence=spec["physics"]["turbulence"], error_code=record["kind"],
            symptom_pattern="stagnation" if measured else "readback mismatch",
            minimal_fix=f"核查检查点和预算，按已批准的计划单独调整 {key}，复核回读和后续监测。",
            verified_result=note, evidence_ref=f"receipt-{digest}", receipt_digest=digest,
            simulated=record["simulated"])
        detail = dict(stage="L3", card_id=f"candidate/pitfalls/recovery-{digest}", digest=digest, reason=note,
                      tx_id=record["tx_id"], related_tx=record["prior"], simulated=record["simulated"])
        yield fields, detail


def _verified_candidate(store, path, digest):
    from ..tx.binding import verify_recorded_preview

    project = store.run_dir.parent.parent
    if (store.run_dir.parent.name != "runs" or store.get_run_meta()["run_id"] != store.run_dir.name
            or resolve_confined_path(project / "memory/candidates" / f"recovery-{digest}.md", [project]) != path):
        return None
    resolve_confined_path(store.run_dir / "input/spec-snapshot.json", [store.run_dir], must_exist=True)
    anchor = store.verify_spec_snapshot_integrity()
    snapshot = store.get_kv("spec_snapshot_sha256")
    if (not anchor["ok"] or not anchor["anchored"] or not snapshot or snapshot != anchor["snapshot_file_sha256"]
            or not anchor.get("input_manifest_sha256") or anchor.get("memory_project_slug") not in (None, project.name)
            or anchor["spec"]["schema_version"] != 4 or store.has_unresolved_transactions()):
        return None
    events = [e for e in store.memory_history() if e["action"] == "memory_candidate"
              and e["detail"].get("digest") == digest]
    if len(events) != 1 or events[0]["status"] != "quarantined":
        return None
    expected = events[0]["detail"]
    if expected.get("simulated") is True:
        raise MemoryError("simulated_evidence", "An offline fixture cannot establish a reusable fix")
    if expected.get("simulated") is not False:
        return None
    txs = store.list_transactions()
    for fields, detail in _candidates(store, anchor["spec"], snapshot, txs):
        if detail != expected or fields["simulated"]:
            continue
        # Only terminal previews carry a backend for segmented solves.
        owners = {detail["related_tx"]}
        if fields["error_code"] == "readback_mismatch":
            owners.add(detail["tx_id"])
        for tx in txs:
            if tx["tx_id"] not in owners:
                continue
            req = json.loads(tx["request_json"])
            context = req.get("context", {})
            host = context.get("capabilities", {})
            if (not verify_recorded_preview(store, tx, req, anchor) or not host.get("product_version")
                    or req["backend"] != "pyfluent-" + host["product_version"]
                    or context.get("session", {}).get("mode") != "solver"
                    or "recover" not in context.get("required_actions", [])):
                return None
            owners.remove(tx["tx_id"])
        if not owners:
            return fields
    return None


def reviewed_fields(run_dir, path: Path, digest: str) -> dict:
    """Reconstruct the automatic candidate from just the explicitly supplied Run."""
    import sqlite3
    from ..store import RunStoreError

    try:
        with RunStore(run_dir).read_snapshot() as view:
            fields = _verified_candidate(view, path, digest)
    except MemoryError:
        raise
    except (RunStoreError, sqlite3.Error, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        fields = None
    if not fields:
        raise MemoryError("candidate_evidence_mismatch", "Cannot verify this candidate against the specified Run.")
    return fields


def learn_on_delivery(store: RunStore, context: MemoryContext) -> dict:
    """Call only on L5 delivery. A candidate never changes the active retrieval corpus."""
    from ..store._publish_files import publication_lock
    from .flywheel import distill_candidate

    grant = store.get_active_grant()
    if (not context.project or not grant_allows(grant, "deliver")
            or store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get("halted")
            or context.spec.get("schema_version") != 4):
        return dict(status="ineligible", items=[])
    snapshot = store.get_kv("spec_snapshot_sha256")
    candidates = list(_candidates(store, context.spec, snapshot, store.list_transactions()))
    results = []
    if candidates:
        project = store.run_dir.parent.parent
        folder = resolve_confined_path(project / "memory/candidates", [project])
        with publication_lock(store):
            previous = {r["detail"]["digest"] for r in store.memory_history() if r["action"] == "memory_candidate"}
            for fields, detail in candidates:
                digest = detail["digest"]
                if digest in previous:
                    continue
                store.require_current_grant(grant["grant_id"], ["deliver"])
                result = distill_candidate(candidates_dir=folder, **fields)
                store.append_event(phase="deliver", action="memory_candidate", target=digest, mutating=True,
                                   status="quarantined", detail=detail)
                previous.add(digest)
                results.append(result)
    return dict(status="quarantined" if results else "no_new_evidence", items=results)
