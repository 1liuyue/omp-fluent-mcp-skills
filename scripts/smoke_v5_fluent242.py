"""Opt-in real 24.2 smoke. Run with the checkout's src on PYTHONPATH."""
from pathlib import Path
import json
import tempfile
import time

from omp_platform.ir import compile_case_graph
from omp_platform.jobs.supervision import check_budget, workstation_slot
from omp_platform.security import atomic_write_json
from omp_platform.store import RunStore, sha256_file
from omp_platform.store._external import external_scope
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.fluent242.adapter import Fluent242Adapter
from pyfluent_mcp_compat.fluent242.api_tree import load_api_tree_v2, validate_tier2_against_api_tree
from pyfluent_mcp_compat.license_probe import check_license
from pyfluent_mcp_compat.profile import generate_host_profile_bundle


def make_mesh(path, size_m=.55):
    import gmsh
    from omp_platform.meshing.gmsh_volume import volume_block, write_fluent

    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("channel")
        model.occ.addBox(0, 0, 0, 2, 1, 1)
        model.occ.synchronize()
        sides = dict(inlet=[], outlet=[], walls=[])
        for _, tag in model.getEntities(2):
            x = model.occ.getCenterOfMass(2, tag)[0]
            sides["inlet" if x == 0 else "outlet" if x == 2 else "walls"].append(tag)
        model.mesh.setSize(model.getEntities(0), size_m)
        model.mesh.generate(3)
        tags, coords, _ = model.mesh.getNodes()
        xyz, types, faces = volume_block(model, dict(zip(tags, coords.reshape(-1, 3), strict=True)),
                                         sides, model.mesh.getElements(3), "interior")
        write_fluent(path, [("volume", "fluid", xyz, types)], faces, dict(
            interior="interior", inlet="velocity-inlet", outlet="pressure-outlet", walls="wall"))
        return len(types)
    finally:
        gmsh.finalize()


def channel_spec(entry, ops):
    return dict(
        schema_version=4, project_slug="smoke", title="Channel",
        source=dict(kind="mesh", rel_path=entry["rel_path"], sha256=entry["sha256"], dimension=3,
                    coord_unit="m"),
        materials=dict(air=dict(kind="fluid", properties=dict(
            density=dict(kind="constant", value=1.2), viscosity=dict(kind="constant", value=1.8e-5)))),
        topology=dict(regions=dict(core=dict(kind="fluid", zone="volume", material="air"))),
        physics=dict(flow=dict(solver="pressure-based", time_mode="steady", compressible=False,
                               operating_pressure_pa=101325.), thermal=dict(enabled=False)),
        boundaries=dict(supply=dict(zone="inlet", kind="velocity-inlet", direction="normal-scalar",
                                    values=dict(velocity=1.)),
                        exit=dict(zone="outlet", kind="pressure-outlet", values=dict(pressure=0.))),
        boundary_defaults=dict(wall=dict(kind="wall")),
        native_settings_ops=ops, execution=dict(stages=[dict(iterations=4)]),
        observations=dict(pressure=dict(target=dict(kind="boundary", role="exit"),
                                        field=dict(kind="standard", name="pressure"), reduction="area-average")),
        acceptance=dict(conservation_tolerances=dict(mass=.001)),
        characteristic_length=dict(value=1., unit="m"), resources=dict(cores=1, memory_gb=4., wall_time_s=600.),
        confirmed=True, origin="smoke")


def freeze(root, name, mesh, ops):
    from omp_platform.project.manager import register_input_file

    project = root / name
    entry = register_input_file(project, mesh)
    store = RunStore(project / "runs" / name)
    store.init_run(run_id=name, decision="smoke")
    raw = channel_spec(entry, ops)
    (project / "project.json").write_bytes(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode())
    graph = compile_case_graph(raw, discovered_zones=dict(
            inlet="velocity-inlet", outlet="pressure-outlet", walls="wall", volume="fluid"))
    graph["input_manifest_sha256"] = sha256_file(project / "inputs/input_manifest.json")
    path = atomic_write_json(store.run_dir / "input/spec-snapshot.json", graph)
    store.anchor_spec_snapshot(spec_sha256=graph["spec_sha256"], snapshot_file_sha256=sha256_file(path))
    return store


def run_tx(backend, store, action, tree=None):
    adapter = Fluent242Adapter(backend, store, api_tree=tree)
    patch = {action: True}
    preview = adapter.transaction(patch)
    result = adapter.transaction(patch, preview_sha256=preview["preview_sha256"], idempotency_key=action)
    if result["status"] != "committed":
        raise RuntimeError(result)
    return result["readback"]


def profile(root, mesh, report):
    store = freeze(root, "measure", mesh, [])
    backend = PyFluentBackend(processor_count=1, work_dir=store.run_dir)
    try:
        backend.connect()
        report["identity"] = identity = backend.execution_identity()
        report["source"] = run_tx(backend, store, "load_source")
        session = backend._require_session()
        bundle = generate_host_profile_bundle(root / "profiles", solver=session, build_id=identity["build_id"])
        report["profile"] = bundle["api_tree_path"]
        tree = load_api_tree_v2(report["profile"])
        report["host_fingerprint"] = tree.host_fingerprint
        return tree
    finally:
        report["profile_exit"] = backend.disconnect()
        if report["profile_exit"].get("exited") is not True:
            raise RuntimeError("profile_exit_unverified")


def solve(root, mesh, tree, report):
    op = dict(path="solution.controls.limits.min_pressure", value=5.)
    validate_tier2_against_api_tree([op], tree)
    store = freeze(root, "solve", mesh, [op])
    backend = PyFluentBackend(processor_count=1, work_dir=store.run_dir)
    try:
        backend.connect()
        result = run_tx(backend, store, "solve_spec", tree)
        report["result"] = result
        report["metadata"] = {k: store.get_run_meta()[k] for k in (
            "host_fingerprint", "mutation_tier", "ir_schema_version")}
        if report["metadata"] != dict(host_fingerprint=tree.host_fingerprint, mutation_tier="tier2_extended",
                                      ir_schema_version=4):
            raise RuntimeError("metadata_mismatch")
        path = op["path"]
        report["tier2"] = dict(path=path, before=result["methods"]["before"][path],
                               after=result["methods"]["tier2_readback"][path],
                               cold=result["reload_receipt"]["tier2_readback"][path])
        if (report["tier2"]["before"] == op["value"] or report["tier2"]["after"] != op["value"]
                or report["tier2"]["cold"] != op["value"]):
            raise RuntimeError("tier2_transition_unverified")
        if (result["simulated"] or not result["reload_receipt"]["prior_exited"]
                or result["methods"]["tier1_baseline"] != result["reload_receipt"]["tier1_readback"]
                or result["stages"][0]["completed"] <= 0
                or result["conservation"]["overall_verdict"] != MECHANICAL_MAX_VERDICT.value):
            raise RuntimeError("incomplete_solver_evidence")
    finally:
        report["exit"] = backend.disconnect()
        if report["exit"].get("exited") is not True:
            raise RuntimeError("exit_unverified")



def main():
    root = Path(tempfile.mkdtemp(prefix="omp-v5-smoke-"))
    output = root / "report.json"
    print(output, flush=True)
    report = {}
    try:
        report["license"] = check_license()
        if report["license"]["status"] != "PROBE_PASS":
            raise RuntimeError("license_probe_failed")
        mesh = root / "domain.msh"
        report["cells"] = make_mesh(mesh)
        started = time.monotonic()

        def check():
            check_budget(root, dict(max_wall_seconds=600, max_ram_gb=4), time.monotonic() - started)

        with workstation_slot(reserve_cores=1, reserve_ram_gb=4) as slot, external_scope(slot, None, recheck=check):
            tree = profile(root, mesh, report)
            solve(root, mesh, tree, report)
    finally:
        atomic_write_json(output, report)
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()
