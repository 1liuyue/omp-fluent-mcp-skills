"""Run the indexed public CaseGraphs against read-only registered Fluent inputs."""
import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from demo.pyfluent_cases import compile_demo_graph, graph_variants, benchmark_values
from omp_platform.jobs.supervision import check_budget, host_budget_advisory, slot_requirements, workstation_slot
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.project import register_input_file
from omp_platform.security import atomic_write_json, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.store._external import external_scope
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.fluent242.adapter import Fluent242Adapter
from pyfluent_mcp_compat.license_probe import check_license


def freeze(cache, record, folder, cid, raw):
    project = resolve_confined_path(record["path"], [cache], must_exist=True).parents[1]
    if not project.is_relative_to(cache):
        raise ValueError("cache_path_escape")
    manifest = resolve_confined_path("inputs/input_manifest.json", [project], must_exist=True)
    entries = json.loads(manifest.read_bytes())["entries"]
    suffix = (".cas.h5",) if raw["source"]["kind"] == "case" else (".msh", ".msh.gz", ".msh.h5")
    entry, = [e for e in entries if e["rel_path"].lower().endswith(suffix)]
    source = resolve_confined_path(entry["rel_path"], [project], must_exist=True)
    if not source.is_relative_to(project / "inputs") or sha256_file(source) != entry["sha256"]:
        raise ValueError("cache_integrity_mismatch")
    bound = register_input_file(folder, source)
    if bound["sha256"] != entry["sha256"]:
        raise ValueError("input_changed")
    raw["source"].update(rel_path=bound["rel_path"], sha256=bound["sha256"])
    graph = compile_demo_graph(cid, raw, source_path=folder / bound["rel_path"])
    if graph["spec"] != compile_demo_graph(cid, raw)["spec"]:
        raise ValueError("offline_inventory_mismatch")
    (folder / "project.json").write_bytes(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode())
    store = RunStore(folder / "runs" / "regression")
    store.init_run(run_id="regression", decision="v4 regression")
    graph["input_manifest_sha256"] = sha256_file(folder / "inputs/input_manifest.json")
    path = atomic_write_json(store.run_dir / "input/spec-snapshot.json", graph)
    store.anchor_spec_snapshot(spec_sha256=graph["spec_sha256"], snapshot_file_sha256=sha256_file(path))
    return store, graph


def compare(measured, references):
    if not references:
        raise ValueError("missing_benchmark")
    result = {}
    for key, (source, expected, tolerance) in references.items():
        actual = measured[key]
        if isinstance(actual, dict):
            actual = actual["final"]
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (actual, expected, tolerance)):
            raise ValueError("invalid_measurement")
        delta = actual - expected
        result[key] = dict(source=source, measured=actual, reference=expected, delta=delta,
                           relative_error=abs(delta / expected) if expected else None,
                           absolute_tolerance=tolerance, within_limit=abs(delta) <= tolerance)
    return result


def solve(store, graph, row, references, core_limit=None):
    spec = graph["spec"]
    resources = spec["resources"]
    limits = dict(max_wall_seconds=resources["wall_time_s"], max_ram_gb=resources["memory_gb"])
    start = time.monotonic()

    def check():
        check_budget(store.run_dir, limits, time.monotonic() - start)

    cores = resources["cores"] if core_limit is None else min(core_limit, resources["cores"])
    import h5py

    limits["max_cores"] = cores
    source = store.run_dir.parents[1] / spec["source"]["rel_path"]
    cells = None
    if source.suffix == ".h5":
        with h5py.File(source, "r") as f:
            cells = int(f["meshes/1"].attrs["cellCount"].item())
    row["admission"] = host_budget_advisory(store.run_dir, limits, cell_count=cells)
    requirements = slot_requirements(dict(resource_limits=limits, source=dict(cell_count=cells)))
    with workstation_slot(**requirements) as slot, external_scope(
        slot, None, recheck=check
    ):
        check_budget(store.run_dir, limits, 0, admission=True, cell_count=cells)
        backend = PyFluentBackend(dimension=spec["source"]["dimension"], processor_count=cores,
                                  work_dir=store.run_dir)
        try:
            backend.connect()
            row["identity"] = backend.execution_identity()
            adapter = Fluent242Adapter(backend, store)
            patch = dict(solve_spec=True)
            preview = adapter.transaction(patch)
            tx = adapter.transaction(patch, preview_sha256=preview["preview_sha256"], idempotency_key="solve")
            row.update(transaction=tx["status"], tx_id=tx.get("tx_id"))
            if tx["status"] != "committed":
                raise RuntimeError(tx.get("error", tx["status"]))
            result = tx["readback"]
            cold = result["reload_receipt"]
            audit = audit_v4_conservation(graph, result["fluxes"])
            row.update(cells=cold["pair"]["cell_count"], stages=result["stages"],
                       reloaded=cold["reloaded"], prior_exited=cold["prior_exited"],
                       conservation=audit, comparison=compare(result["observations"], references))
            if (result["simulated"] is not False or cold["prior_exited"] is not True or cold["reloaded"] is not True
                    or not cold["finite_ok"] or not result["setup_verified"] or result["conservation"] != audit
                    or audit["overall_verdict"] != MECHANICAL_MAX_VERDICT.value
                    or any(not item["within_limit"] for item in row["comparison"].values())):
                raise RuntimeError("incomplete_solver_or_benchmark_evidence")
        finally:
            row["exited"] = backend.disconnect().get("exited")
            if row["exited"] is not True:
                raise RuntimeError("solver_exit_unverified")


def verified_run(report_path, row):
    """Recompute comparisons from the committed ledger, not a previous summary."""
    from omp_platform.project.manager import verify_live_project

    run = resolve_confined_path(row["run_dir"], [report_path.parent], must_exist=True)
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    tx, = store.list_transactions()
    if (tx["status"] != "committed" or tx["tx_id"] != row["tx_id"] or row["exited"] is not True
            or store.get_run_meta(flush_projections=False)["ir_schema_version"] != 4):
        raise ValueError("unverified_run")
    result = json.loads(tx["readback_json"])
    final = run / "solve/final"
    for key, filename in (("reload_receipt", "reload-receipt.json"), ("final_case", "final.cas.h5"),
                          ("final_data", "final.dat.h5")):
        path = resolve_confined_path(filename, [final], must_exist=True)
        if sha256_file(path) != result["final_artifacts"][key]:
            raise ValueError("publication_mismatch")
    cid, point = row["case"], row["point"]
    raw = dict(graph_variants(cid))[point]
    source = anchor["spec"]["source"]
    raw["source"].update(rel_path=source["rel_path"], sha256=source["sha256"])
    graph = compile_demo_graph(cid, raw, source_path=run.parents[1] / source["rel_path"])
    cold = result["reload_receipt"]
    audit = audit_v4_conservation(graph, result["fluxes"])
    comparison = compare(result["observations"], benchmark_values(cid, point))
    if (graph["spec"] != compile_demo_graph(cid, raw)["spec"] or graph["spec_sha256"] != anchor["spec_sha256"]
            or result["source_sha256"] != source["sha256"] or result["setup_verified"] is not True
            or row["identity"]["product_version"] != "24.2.0"
            or result["simulated"] is not False or cold["prior_exited"] is not True or cold["reloaded"] is not True
            or cold["finite_ok"] is not True or result["conservation"] != audit
            or audit["overall_verdict"] != MECHANICAL_MAX_VERDICT.value
            or any(not item["within_limit"] for item in comparison.values())):
        raise ValueError("incomplete_or_stale_evidence")
    stages = []
    for stage in result["stages"]:
        summary = {k: stage[k] for k in ("completed", "steps", "stop", "flow_time_s") if k in stage}
        if "steps" in stage:
            if len(stage["samples"]) != stage["steps"]:
                raise ValueError("incomplete_inventory_series")
            for sample in stage["samples"]:
                check = audit_v4_conservation(graph, sample["balances"])
                if check != sample["audit"] or check["overall_verdict"] != MECHANICAL_MAX_VERDICT.value:
                    raise ValueError("invalid_transient_balance")
        stages.append(summary)
    return dict(case=cid, point=point, tx_id=tx["tx_id"], report=str(report_path), run_dir=str(run),
                product_version=row["identity"]["product_version"], build_id=row["identity"]["build_id"],
                clauses=graph["conservation_clauses"], source_sha256=source["sha256"],
                cells=cold["pair"]["cell_count"], stages=stages, prior_exited=cold["prior_exited"],
                exited=row["exited"], reloaded=cold["reloaded"], conservation=audit, comparison=comparison,
                spec_sha256=anchor["spec_sha256"], elapsed_s=row["elapsed_s"])


def collect(paths, index, output):
    verified, failures = {}, []
    for path in paths:
        path = path.resolve(strict=True)
        report = json.loads(path.read_bytes())
        for row in report["runs"]:
            if row.get("error"):
                failures.append(dict(report=str(path), **row))
            elif row["case"] in report["completed"]:
                if report["license"] != "PROBE_PASS" or report["checkout"]["exited"] is not True:
                    raise ValueError("unverified_checkout")
                key = row["case"], row["point"]
                if key in verified:
                    raise ValueError("duplicate_result")
                verified[key] = verified_run(path, row)
    completed = [cid for cid in index if all((cid, name) in verified for name, _ in graph_variants(cid))]
    pending = [cid for cid in index if cid not in completed]
    atomic_write_json(output, dict(completed=completed, pending=pending, runs=list(verified.values()),
                                   failed_attempts=failures))
    return not pending


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--cache-root", type=Path)
    inputs.add_argument("--collect", type=Path, nargs="+", metavar="REPORT")
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--cores", type=int, help="cap processor count within each frozen resource budget (default 1)")
    parser.add_argument("--case", action="append", help="case id or number")
    args = parser.parse_args()
    if args.cores is not None and args.cores < 1:
        parser.error("expected positive core count")
    index = json.loads((ROOT / "demo/live-runs.json").read_bytes())
    if args.collect:
        if args.case or args.cores or args.output_root:
            parser.error("--collect takes only run reports")
        output = Path(tempfile.mkdtemp(prefix="omp-v5-summary-")) / "report.json"
        print(output, flush=True)
        if not collect(args.collect, index, output):
            raise SystemExit("incomplete regression")
        return
    cache = args.cache_root.resolve(strict=True)
    selected = args.case or list(index)
    keys = []
    for name in selected:
        cid, = [k for k in index if name in (k, k.split("-")[0])]
        if cid not in keys:
            keys.append(cid)
    parent = (args.output_root or Path(tempfile.gettempdir())).resolve()
    if parent.is_relative_to(cache):
        parser.error("output must be outside cache")
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="omp-v5-", dir=parent))
    path = root / "report.json"
    print(path, flush=True)
    checkout = check_license()
    report = dict(selected=keys, runs=[], completed=[], license=checkout["status"],
                  checkout={k: checkout.get(k) for k in ("exited", "product_version", "build_id", "stage")})
    atomic_write_json(path, report)
    if report["license"] != "PROBE_PASS" or report["checkout"]["exited"] is not True:
        raise RuntimeError("license_probe_failed")
    for cid in keys:
        for (point, raw), record in zip(graph_variants(cid), index[cid], strict=True):
            folder = root / (cid.split("-")[0] + "-" + point)
            row = dict(case=cid, point=point, directory=str(folder))
            report["runs"].append(row)
            print(cid, point, flush=True)
            start = time.monotonic()
            try:
                store, graph = freeze(cache, record, folder, cid, raw)
                row.update(run_dir=str(store.run_dir), spec_sha256=graph["spec_sha256"],
                           source_sha256=graph["spec"]["source"]["sha256"],
                           clauses=graph["conservation_clauses"])
                atomic_write_json(path, report)
                solve(store, graph, row, benchmark_values(cid, point), args.cores or 1)
            except Exception as exc:
                row["error"] = str(exc)
                raise
            finally:
                row["elapsed_s"] = time.monotonic() - start
                atomic_write_json(path, report)
        report["completed"].append(cid)
        atomic_write_json(path, report)


if __name__ == "__main__":
    main()
