"""Opt-in two-point 24.2 SP0 verification. Retain all evidence outside the checkout."""
import json
from pathlib import Path
import tempfile
import time

import gmsh
import psutil

from omp_platform.jobs.supervision import check_budget, workstation_slot
from omp_platform.post import PostOp, cross_check_observations
from omp_platform.project.manager import register_input_file
from omp_platform.security import atomic_write_json
from omp_platform.store import RunStore, sha256_file
from omp_platform.store._external import external_scope
from omp_platform.studies import StudyDAG, StudyNode, summarize_study_dag
from omp_platform.tx import freeze_spec_snapshot
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.license_probe import check_license
from smoke_v5_fluent242 import channel_spec, make_mesh, run_tx


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def processes():
    return {(p.pid, p.create_time()) for p in psutil.process_iter(["name"])
            if (p.info["name"] or "").lower().startswith(("fluent", "cortex"))}


def study(project, mesh):
    entry = register_input_file(project, mesh)
    base = channel_spec(entry, [])
    del base["boundary_defaults"]
    base["boundaries"]["lateral"] = dict(zone="walls", kind="wall")
    base["execution"]["stages"][0]["iterations"] = 40
    base["observations"] = {
        role: dict(target=dict(kind="boundary", role=role), field=dict(kind="standard", name="pressure"),
                   reduction="area-average") for role in ("supply", "exit")}
    patch = [dict(op="replace", path="/boundaries/supply/values/velocity", value=1.5)]
    return StudyDAG("velocity", base, [StudyNode("DP0"), StudyNode("DP1", patch, "DP0")])


def solve_point(project, ledger, row, record):
    name = row["node_id"]
    # Each project.json remains hash-bound to the run. NTFS links share immutable bytes.
    point = ledger.run_dir / "runs" / name
    raw = json.loads((point / "case-graph.json").read_bytes())
    for rel in ("inputs/input_manifest.json", raw["source"]["rel_path"]):
        target = point / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.hardlink_to(project / rel)
        require(target.samefile(project / rel), "input_copy")
    (point / "project.json").write_bytes(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode())
    store = RunStore(point / "runs" / name)
    store.init_run(run_id=name, decision="verification")
    snapshot = freeze_spec_snapshot(point / "project.json", store.run_dir,
                                    input_manifest_sha256=sha256_file(point / "inputs/input_manifest.json"))
    audit = json.loads(row["warmstart_audit_json"])
    require(snapshot["spec_sha256"] == audit["spec_sha256"], "node_drift")
    require(audit["shared_inputs"]["files"][raw["source"]["rel_path"]] == raw["source"]["sha256"],
            "input_drift")
    record.update(audit=audit, velocity=raw["boundaries"]["supply"]["values"]["velocity"])
    backend = PyFluentBackend(processor_count=1, work_dir=store.run_dir)
    try:
        backend.connect()
        record["identity"] = backend.execution_identity()
        require(record["identity"]["build_id"] == "10192", "unexpected_build")
        record["result"] = result = run_tx(backend, store, "solve_spec")
        require(not result["simulated"] and result["reload_receipt"]["prior_exited"] is True
                and result["stages"][0]["completed"] > 0
                and result["conservation"]["overall_verdict"] == MECHANICAL_MAX_VERDICT, "incomplete_solve")
    finally:
        record["exit"] = backend.disconnect()
        require(record["exit"].get("exited") is True, "exit_unverified")
    case, = store.run_dir.rglob("final.cas.h5")
    data = case.with_name("final.dat.h5")
    record.update(case=str(case), data=str(data))
    offline = PostOp(case, data, spec=snapshot["spec"]).execute()
    record["offline"] = offline
    record["cross_check"] = cross_check_observations(offline, result["observations"])
    require(record["cross_check"]["overall_verdict"] == MECHANICAL_MAX_VERDICT, "report_mismatch")
    ledger.upsert_study_node(node_id=name, run_id=name, parent_node_id=row["parent_node_id"],
                             study_id=row["study_id"], ir_patch=json.loads(row["ir_patch_json"]),
                             warmstart_mode=row["warmstart_mode"], warmstart_audit=audit, status="completed")


def comparison(root, report):
    import pyvista as pv
    from omp_platform.post import reconstruct_cff_cell_centroids
    from omp_platform.viz import (ColorbarGroup, DifferenceRef, FieldData, FieldRef, GridSlot,
                                  Layout, Panel, VizSpec, compile_viz, execute)

    fields = {}
    refs = []
    for name in ("DP0", "DP1"):
        point = report[name]
        op = dict(target=dict(kind="region", role="volume"),
                  field=dict(kind="standard", name="pressure"), reduction="sample")
        values = PostOp(point["case"], point["data"]).execute({"p": op})["p"]
        centers = reconstruct_cff_cell_centroids(point["case"], n_cells=len(values))
        cloud = pv.PolyData(centers)
        cloud["p"] = values
        plane = cloud.delaunay_3d().slice(normal="z", origin=cloud.center).clean()
        fields[name] = FieldData.from_mesh(plane, "p", "Pa")
        refs.append(FieldRef(run_id=name, observation_id="midplane", field_id="p", unit="Pa"))
    refs.append(DifferenceRef(lhs=refs[1], rhs=refs[0]))
    titles = ("DP0   1.0 m/s", "DP1   1.5 m/s", "DP1 − DP0")
    spec = VizSpec(
        layout=Layout(cols=3, width_pt=780, height_pt=198, gap_pt=24, margins_pt=22, dpi=600),
        panels=[Panel(panel_id=f"p{i}", slot=GridSlot(row=0, col=i), renderer_id="contour_2d",
                      sources=[ref], title=titles[i], colorbar_group="p" if i < 2 else "delta")
                for i, ref in enumerate(refs)],
        colorbar_groups=[ColorbarGroup(group_id="p", unit="Pa", colormap="viridis", requested_range=(-.005, .005)),
                         ColorbarGroup(group_id="delta", unit="Pa", colormap="coolwarm", requested_range=(-.003, .003))])
    plan = compile_viz(spec, lambda ref: fields[ref.run_id])
    require(any(plan.fields[-1].data.values), "no_difference")
    atomic_write_json(root / "vizspec.json", dict(spec.model_dump(mode="json"), fields={
        key: dict(midplane=dict(p=data.model_dump(mode="json"))) for key, data in fields.items()}))
    result = execute(plan, root, "pressure")
    require(result["verdict"] == MECHANICAL_MAX_VERDICT and result["qc"]["dpi_effective"] >= 600,
            "incomplete_figure")
    report["figure"] = dict(result, ranges=[f.true_range for f in plan.fields],
                            support="cell-centroid Delaunay interpolation at mid-depth")


def micro(root, dag, ledger, report):
    from pyfluent_mcp_compat.fluent242.micro_live import micro_qualify
    from pyfluent_mcp_compat.fluent242 import Status

    cache = root / "micro-qualify-cache.sqlite"
    for key, hot in (("probe", False), ("repeat", True)):
        result, ok = micro_qualify(dag.base_spec, cache, live=True, root=root, store=ledger,
                                   license_receipt=report["license"])
        report[key] = result
        require(ok and result["status"] == Status.API_QUALIFIED and result["cache_hit"] is hot
                and result["receipt"]["steps"] == 3 and result["receipt"]["simulated"] is False,
                result.get("error_code") or "micro_failed")
    require(report["probe"]["receipt"] == report["repeat"]["receipt"]
            and "identity" not in report["repeat"]["evidence"]
            and len(ledger.list_micro_qualifications()) == 1, "cache_mismatch")


def main():
    root = Path(tempfile.mkdtemp(prefix="omp-b4-"))
    output = root / "report.json"
    print(output, flush=True)
    report = dict(gmsh=gmsh.__version__)
    before = processes()
    try:
        report["license"] = check_license()
        require(report["license"]["status"] == "PROBE_PASS", "license_probe_failed")
        mesh = root / "channel.msh"
        report["cells"] = make_mesh(mesh, .35)
        require(200 <= report["cells"] <= 1000, "unexpected_mesh")
        project = root / "study"
        dag = study(project, mesh)
        ledger = dag.materialize(project)
        start = time.monotonic()

        def check():
            check_budget(root, dict(max_wall_seconds=600, max_ram_gb=4), time.monotonic()-start)

        with workstation_slot(reserve_cores=1, reserve_ram_gb=4) as slot, external_scope(slot, None, recheck=check):
            for row in dag.read_nodes(project):
                report[row["node_id"]] = record = {}
                solve_point(project, ledger, row, record)
                atomic_write_json(output, report)
        report["study"] = summarize_study_dag(dag, dag.read_nodes(project))
        require(report["DP1"]["audit"]["mode"] == "direct_case_data"
                and report["DP1"]["velocity"] != report["DP0"]["velocity"], "patch_not_exercised")
        require(report["study"]["verdict"] == MECHANICAL_MAX_VERDICT, "study_incomplete")
        comparison(root, report)
        atomic_write_json(output, report)
        micro(root, dag, ledger, report)
        exits = [report["license"]["exited"]]
        for point in (report["DP0"], report["DP1"], report["probe"]["evidence"]):
            exits.extend([point["result"]["reload_receipt"]["prior_exited"], point["exit"]["exited"]])
        report["sessions_exited"] = exits
        require(all(flag is True for flag in exits), "exit_unverified")
    finally:
        report["residual_processes"] = sorted(processes() - before)
        report["residual_process_count"] = len(report["residual_processes"])
        atomic_write_json(output, report)
        require(not report["residual_processes"], "unverified_processes")


if __name__ == "__main__":
    main()
