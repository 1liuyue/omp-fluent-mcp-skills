"""Recompute the public case verdicts from explicitly pinned local RunStores."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from demo.pyfluent_cases import AERO_INPUTS, CASE_ORDER
from omp_platform.post.report import check_report_sync
from omp_platform.post.solve_evidence import evidence_check, verified_solution
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.store.projections import audit_run_integrity
from omp_platform.verdicts import Verdict


INDEX = Path(__file__).with_name("live-runs.json")
CASES = (*CASE_ORDER, *AERO_INPUTS)
COMPLETE = Verdict.EVIDENCE_COMPLETE.value
GATES = {"environment", "inputs", "solve_integrity", "delivery"}


def aggregate(values):
    values = tuple(values)
    if Verdict.FAIL.value in values:
        return Verdict.FAIL.value
    return COMPLETE if values and all(v == COMPLETE for v in values) else Verdict.UNKNOWN.value


def delivery_check(store: RunStore) -> dict:
    gates = {g["gate_id"]: g["verdict"] for g in store.list_gates()}
    if Verdict.FAIL.value in gates.values():
        return dict(verdict=Verdict.FAIL.value, reason="failed_gate", gates=gates)
    if gates.keys() != GATES or not all(v in (COMPLETE, Verdict.PASS.value) for v in gates.values()):
        return dict(verdict=Verdict.UNKNOWN.value, reason="incomplete_gates", gates=gates)
    report = resolve_confined_path(store.run_dir / "result/report.md", [store.run_dir], must_exist=False)
    registered = [a["sha256"] for a in store.list_artifacts()
                  if a["rel_path"] == "result/report.md" and not a["pruned"]]
    if not report.is_file() or not registered:
        return dict(verdict=Verdict.UNKNOWN.value, reason="missing_report", gates=gates)
    digest = sha256_file(report)
    if registered != [digest]:
        return dict(verdict=Verdict.FAIL.value, reason="report_hash_mismatch", gates=gates)
    sync = check_report_sync(store.run_dir)
    if sync["status"] != "ok" or sync.get("overall_verdict") != COMPLETE:
        return dict(verdict=Verdict.UNKNOWN.value, reason="report_not_current", gates=gates)
    return dict(verdict=COMPLETE, reason=None, gates=gates, report_sha256=digest)


def stage_summary(stage: dict, evidence: dict) -> dict:
    batches = stage.get("batches") or []
    summary = dict(stop=stage["stop"], completed=stage["completed"], batches=len(batches),
                   final_iteration=stage["last"]["iter"])
    if stage.get("mode") == "transient":
        summary.update(steps_completed=stage["steps_completed"], time_step_s=stage["time_step_s"],
                       step_balance_counts=evidence.get("step_balance_counts"),
                       time_history_sha256=stage["time_history_sha256"])
    else:
        last = batches[-1] if batches else {}
        summary.update(initial_iteration=stage.get("initial_iteration"), consecutive=last.get("consecutive"),
                       span_iterations=last.get("span_iterations"), residual_ratio=last.get("residual_ratio"),
                       observables=last.get("observables", {}))
        if "reload_metrics" in stage:
            summary["reload_metrics"] = stage["reload_metrics"]
    return summary


def replay_run(root: Path, pin: dict) -> dict:
    """Check the selected ledger, its frozen contract, artifacts and numerical evidence."""
    rel = Path(pin["path"])
    if rel.is_absolute() or ".." in rel.parts or rel.parent.name != "runs":
        raise ValueError("invalid_run_path")
    run = resolve_confined_path(root / rel, [root], must_exist=False)
    db = resolve_confined_path(run / ".evidence/state.db", [root], must_exist=False)
    if not db.is_file():
        return dict(verdict=Verdict.UNKNOWN.value, reason="missing_run_store", run_id=rel.name)
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    if not anchor.get("ok") or not anchor.get("anchored") or anchor["spec_sha256"] != pin["spec_sha256"]:
        return dict(verdict=Verdict.FAIL.value, reason="specification_mismatch", run_id=rel.name)
    audit = audit_run_integrity(run)
    if audit["run_id"] != rel.name or not audit["ok"]:
        return dict(verdict=Verdict.UNKNOWN.value, reason="ledger_integrity", issues=audit["issues"], run_id=rel.name)
    receipt, source = verified_solution(store, verify_fields=True)
    if source["receipt_sha256"] != pin["receipt_sha256"]:
        return dict(verdict=Verdict.FAIL.value, reason="receipt_mismatch", run_id=rel.name)
    result = evidence_check(store, anchor["spec"])
    balance = result.get("balance", {})
    delivery = delivery_check(store)
    verdict = aggregate([result["verdict"], balance.get("overall_verdict"), delivery["verdict"]])
    stages = result.get("stages", [])
    spec = anchor["spec"]
    source_keys = ("kind", "sha256", "data_sha256", "dimension", "cell_count")
    settings = ("coupling", "pseudo_time_method", "courant_number", "coupled_amg_termination")
    return dict(run_id=rel.name, verdict=verdict, reason=result.get("reason") or delivery["reason"],
                delivery=delivery,
                spec_sha256=anchor["spec_sha256"], receipt_sha256=source["receipt_sha256"],
                cas_sha256=receipt["cas_sha256"], dat_sha256=receipt["dat_sha256"],
                source={k: spec["source"][k] for k in source_keys if spec["source"].get(k) is not None},
                controls={k: spec["solution"][k] for k in settings if k in spec["solution"]},
                reloaded=receipt["reloaded"], balance=balance.get("overall_verdict"),
                stages=[stage_summary(s, stages[i] if i < len(stages) else {})
                        for i, s in enumerate(receipt["stages"])],
                measurements=result.get("measurements", {}))


def replay_archive(root: Path) -> dict:
    """No newest-run search or fallback to unbound summaries. Both mixer points are required."""
    root = root.resolve()
    pins = json.loads(INDEX.read_bytes())
    checked = {}
    seen = set()
    for case in CASES:
        entries = pins.get(case, [])
        results = []
        for entry in entries:
            try:
                if entry["receipt_sha256"] in seen:
                    raise ValueError("duplicate_receipt")
                seen.add(entry["receipt_sha256"])
                results.append(replay_run(root, entry))
            except (OSError, KeyError, TypeError, ValueError, RunStoreError, sqlite3.Error) as exc:
                results.append(dict(verdict=Verdict.UNKNOWN.value, reason=str(exc)))
        if len(entries) != (2 if case == "03-parametric-static-mixer" else 1):
            results.append(dict(verdict=Verdict.UNKNOWN.value, reason="invalid_run_count"))
        checked[case] = dict(verdict=aggregate(r["verdict"] for r in results), runs=results)
    return dict(overall_verdict=aggregate(c["verdict"] for c in checked.values()),
                complete=sum(c["verdict"] == COMPLETE for c in checked.values()), cases=checked)
