"""Opt-in SP0 regression on two synthetic, analytically checkable SI channels."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from omp_platform.discover import discover_case_input
from omp_platform.ir import compile_case_graph
from omp_platform.jobs.supervision import check_budget, slot_requirements, workstation_slot
from omp_platform.meshing.gmsh_volume import volume_block, write_fluent
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.project import register_input_file
from omp_platform.security import atomic_write_json, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.store._external import external_scope
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.fluent242.adapter import Fluent242Adapter
from pyfluent_mcp_compat.license_probe import check_license

B1 = "planar_cht_nonunit_depth"
B2 = "isothermal_mrf_porous"
LENGTH, HEIGHT, PLATE, DEPTH = .2, .01, .005, .25
HEATING, CP, T_IN, SPEED = 1e5, 1000., 300., 1.
RADIUS, ROTOR, BED = .02, .12, .12
RHO, MU, D, C, U, OMEGA = 1., 2e-5, 1e8, 500., 3., 50.


def make_mesh(path, case):
    """Partition one conformal grid on a layer boundary, retaining shared node IDs."""
    import gmsh

    dim = {B1: 2, B2: 3}[case]
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add(case)
        occ, mesh = model.occ, model.mesh
        if dim == 2:
            face = occ.addRectangle(0, -PLATE, 0, LENGTH, HEIGHT + PLATE)
            occ.synchronize()
            for _, tag in model.getEntities(1):
                along_x = occ.getMass(1, tag) > HEIGHT + PLATE
                mesh.setTransfiniteCurve(tag, 101 if along_x else 31)
            mesh.setTransfiniteSurface(face)
            mesh.setRecombine(2, face)
            names = ("channel", "plate")
            split_axis, cut, end = 1, 0., LENGTH
        else:
            disk = occ.addDisk(0, 0, 0, RADIUS, RADIUS)
            occ.extrude([(2, disk)], 0, 0, ROTOR + BED, [30, 30], [ROTOR / (ROTOR + BED), 1.],
                        recombine=True)
            occ.synchronize()
            mesh.setSize(model.getEntities(0), .0035)
            names = ("rotor", "bed")
            split_axis, cut, end = 0, ROTOR, ROTOR + BED
        mesh.generate(dim)
        tags, coords, _ = mesh.getNodes()
        # Cyclic permutation preserves prism orientation and puts the shaft on X.
        xyz = coords.reshape(-1, 3)[:, :2 if dim == 2 else 3]
        if dim == 3:
            xyz = xyz[:, [2, 0, 1]]
        points = dict(zip(tags, xyz, strict=True))
        kinds, ids, conn = mesh.getElements(dim)
        kind, = kinds
        centers = mesh.getBarycenters(kind, -1, False, False).reshape(-1, 3)
        first = centers[:, 1] > 0 if dim == 2 else centers[:, 2] < cut
        n = int(first.sum())
        order = np.argsort(~first, kind="stable")
        ordered = (kinds, [ids[0][order]], [conn[0].reshape(len(order), -1)[order].ravel()])
        exterior = [t for _, t in model.getEntities(dim - 1)]
        nodes, types, faces = volume_block(model, points, {"outer": exterior}, ordered, "inside")
        groups = defaultdict(list)
        for row in faces["inside"]:
            ring, a, b = row
            if a <= n < b:
                if not np.allclose(nodes[np.array(ring)-1, split_axis], cut, atol=1e-10, rtol=0):
                    raise ValueError("nonconformal_cut")
                zone = "joint"
            else:
                zone = "inside-" + names[int(a > n)]
            groups[zone].append(row)
        for row in faces["outer"]:
            ring, a, _ = row
            x = nodes[np.array(ring)-1, 0]
            zone = "wall-" + names[int(a > n)]
            if a <= n and np.allclose(x, 0):
                zone = "inlet"
            if (a <= n) == (dim == 2) and np.allclose(x, end):
                zone = "outlet"
            groups[zone].append(row)
        conditions = {z: "wall" if z.startswith("wall-") else "interior" for z in groups}
        conditions.update(inlet="velocity-inlet", outlet="pressure-outlet",
                          joint="wall" if dim == 2 else "interior")
        blocks = [(names[0], "fluid", nodes, types[:n]),
                  (names[1], "solid" if dim == 2 else "fluid", nodes[:0], types[n:])]
        write_fluent(path, blocks, groups, conditions)
    finally:
        gmsh.finalize()


def material(kind, **props):
    return dict(kind=kind, properties={k: dict(kind="constant", value=v) for k, v in props.items()})


def specification(case, manifest):
    cht = case == B1
    source = manifest.model_dump(include={"rel_path", "sha256", "dimension", "coord_unit"})
    source["kind"] = manifest.source_kind
    regions = {z: dict(zone=z, kind=k, material="aluminum" if k == "solid" else "air")
               for z, k in manifest.regions.items()}
    inlet = dict(velocity=SPEED if cht else U)
    outlet = dict(pressure=0.)
    sources = {}
    tolerances = dict(mass=1e-7)
    targets = dict(continuity=1e-7)
    if cht:
        source.update(two_dim_space="planar", planar_depth_m=DEPTH, reference_depth_m=1.)
        materials = dict(air=material("fluid", density=RHO, viscosity=.0001, cp=CP, conductivity=.1),
                         aluminum=material("solid", density=2700., cp=900., conductivity=10.))
        joint = dict(kind="thermal-contact", regions=["channel", "plate"])
        sources["heater"] = dict(kind="energy", region="plate", value=HEATING)
        inlet["temperature"] = T_IN
        outlet["temperature"] = T_IN
        targets["energy"] = 1e-11
        tolerances.update({"energy": .025, "interface-heat-balance": .025})
        observations = dict(
            outlet_k=dict(target=dict(kind="boundary", role="outlet"), reduction="mass-average",
                          field=dict(kind="standard", name="temperature")),
            inlet_kg_s=dict(target=dict(kind="boundary", role="inlet"), reduction="flux",
                            field=dict(kind="standard", name="mass")),
            joint_w=dict(target=dict(kind="interface", role="joint"), reduction="flux",
                         field=dict(kind="standard", name="heat")))
    else:
        materials = dict(air=material("fluid", density=RHO, viscosity=MU))
        regions["rotor"]["motion"] = dict(kind="mrf", axis=[1., 0., 0.], origin_m=[0., 0., 0.],
                                         angular_speed_rad_s=OMEGA)
        regions["bed"]["porous"] = dict(viscous_resistance_m2=[D]*3, inertial_resistance_m=[C]*3,
                                       laminar_zone=True)
        joint = dict(kind="fluid-continuity", regions=["rotor", "bed"])
        observations = dict(drop_pa=dict(target=dict(kind="interface", role="joint"),
                                         reference_target=dict(kind="boundary", role="outlet"),
                                         reduction="area-average", field=dict(kind="standard", name="pressure")))
    return dict(
        schema_version=4, project_slug=case.replace("_", "-"), title=case, source=source,
        materials=materials, sources=sources,
        topology=dict(regions=regions, interfaces=dict(joint=dict(**joint, conformal=True, zones=["joint"]))),
        physics=dict(flow=dict(solver="pressure-based", time_mode="steady", compressible=False,
                               operating_pressure_pa=101325.), thermal=dict(enabled=cht),
                     turbulence="laminar" if cht else "sst-k-omega"),
        boundaries=dict(inlet=dict(zone="inlet", kind="velocity-inlet", direction="normal-scalar", values=inlet),
                        outlet=dict(zone="outlet", kind="pressure-outlet", values=outlet)),
        boundary_defaults=dict(wall=dict(kind="wall")),
        execution=dict(stages=[dict(iterations=600, residual_targets=targets)]),
        observations=observations, acceptance=dict(conservation_tolerances=tolerances),
        characteristic_length=dict(value=HEIGHT if cht else 2*RADIUS, unit="m"),
        resources=dict(cores=1, memory_gb=4., wall_time_s=600.), confirmed=True, origin="synthetic")


def freeze(root, case):
    mesh = root / (case + ".msh")
    make_mesh(mesh, case)
    folder = root / case
    entry = register_input_file(folder, mesh)
    source = resolve_confined_path(entry["rel_path"], [folder], must_exist=True)
    manifest = discover_case_input(source, declared_unit="m")
    if manifest.sha256 != entry["sha256"] or not manifest.cell_count:
        raise ValueError("unverified_mesh")
    raw = specification(case, manifest)
    graph = compile_case_graph(raw, discovered_zones=manifest.zones)
    (folder / "project.json").write_bytes(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode())
    store = RunStore(folder / "runs" / "blind")
    store.init_run(run_id="blind", decision="v4 synthetic regression")
    graph["input_manifest_sha256"] = sha256_file(folder / "inputs/input_manifest.json")
    path = atomic_write_json(store.run_dir / "input/spec-snapshot.json", graph)
    store.anchor_spec_snapshot(spec_sha256=graph["spec_sha256"], snapshot_file_sha256=sha256_file(path))
    return store, graph, manifest


def temperature_rise(power_density, volume, mass_rate, cp):
    return power_density * volume / (mass_rate * cp)


def pressure_drop(mu, viscous, rho, inertial, speed, length):
    return (mu * viscous * speed + .5 * rho * inertial * speed**2) * length


def swirl(final):
    """Project absolute cell velocities onto e_theta about X in the upstream zone."""
    import h5py
    from omp_platform.post.cff_pair import read_cell_field
    from omp_platform.post.cff_reader import reconstruct_cff_cell_centroids
    from omp_platform.post.connectivity import zone_table

    cas = final / "final.cas.h5"
    with h5py.File(cas) as f:
        rotor = zone_table(f["meshes/1"], "cells", ("id", "minId", "maxId"))["rotor"]
    cells = slice(rotor["minId"]-1, rotor["maxId"])
    centers = reconstruct_cff_cell_centroids(cas)
    _, y, z = centers[cells].T
    with h5py.File(final / "final.dat.h5") as f:
        data = f["results/1/phase-1/cells"]
        v, w = (read_cell_field(data[k], 0) for k in ("SV_V", "SV_W"))
    if v.shape != w.shape or len(v) != len(centers) or not np.isfinite(centers).all():
        raise ValueError("invalid_rotor_fields")
    radius = np.hypot(y, z)
    # Exclude the undefined axis and sample the outer half-radius, away from the inlet.
    x = centers[cells, 0]
    mask = (radius > .5 * RADIUS) & (x > ROTOR / 2)
    if not mask.any():
        raise ValueError("empty_swirl_sample")
    velocity = (y * w[cells] - z * v[cells])[mask] / radius[mask]
    if not np.isfinite(velocity).all():
        raise ValueError("invalid_swirl")
    return dict(sample_cells=len(velocity), mean_m_s=float(velocity.mean()), max_m_s=float(velocity.max()),
                min_mean_m_s=.01 * OMEGA * RADIUS)


def compare(case, observations):
    if case == B1:
        measured = observations["outlet_k"] - T_IN
        expected = temperature_rise(HEATING, LENGTH * PLATE * DEPTH, RHO * SPEED * HEIGHT * DEPTH, CP)
        limit, unit = .01, "K"
    else:
        measured = observations["drop_pa"]
        expected = pressure_drop(MU, D, RHO, C, U, BED)
        limit, unit = .10, "Pa"
    if type(measured) not in (int, float) or not math.isfinite(measured):
        raise ValueError("invalid_measurement")
    error = abs(measured / expected - 1.)
    return dict(measured=measured, reference=expected, relative_error=error, unit=unit,
                limit=limit, within_limit=measured > 0 and error < limit)


def transact(backend, store):
    adapter = Fluent242Adapter(backend, store)
    patch = dict(solve_spec=True)
    preview = adapter.transaction(patch)
    tx = adapter.transaction(patch, preview_sha256=preview["preview_sha256"], idempotency_key="solve")
    if tx["status"] != "committed":
        raise RuntimeError(tx.get("error", tx["status"]))
    return tx["readback"]


def verify(row, store, graph, manifest):
    from omp_platform.project.manager import verify_live_project

    verify_live_project(store, store.verify_spec_snapshot_integrity())
    tx, = store.list_transactions()
    if tx["status"] != "committed" or store.get_run_meta(flush_projections=False)["ir_schema_version"] != 4:
        raise ValueError("unverified_ledger")
    result = json.loads(tx["readback_json"])
    final = store.run_dir / "solve/final"
    for key, filename in (("reload_receipt", "reload-receipt.json"), ("final_case", "final.cas.h5"),
                          ("final_data", "final.dat.h5")):
        if sha256_file(resolve_confined_path(filename, [final], must_exist=True)) != result["final_artifacts"][key]:
            raise ValueError("publication_mismatch")
    cold = result["reload_receipt"]
    settings = cold["tier1_readback"]
    obs = result["observations"]
    rates = result["fluxes"]
    audit = audit_v4_conservation(graph, rates)
    row.update(tx_id=tx["tx_id"], transaction=tx["status"], readback=result, conservation=audit,
               comparison=compare(row["case"], obs))
    if (result["simulated"] is not False or cold["prior_exited"] is not True or cold["reloaded"] is not True
            or cold["finite_ok"] is not True or result["setup_verified"] is not True
            or cold["pair"]["cell_count"] != manifest.cell_count or result["source_sha256"] != manifest.sha256
            or result["methods"]["tier1_readback"] != settings or result["stages"][0]["completed"] <= 0
            or result["conservation"] != audit):
        raise ValueError("incomplete_solver_evidence")
    if row["case"] == B1:
        scale = audit["integral_scale"]
        physical = row["physical_integrals"] = {
            "mass_kg_s": {k: scale*v for k, v in rates["mass"]["fluxes"].items()},
            "energy_w": {k: scale*v for k, v in rates["energy"]["fluxes"].items()},
            "source_w": scale * rates["energy"]["sources"]["heater"],
            "joint_w": {k: scale*v for k, v in rates["interface-heat-balance"]["joint"].items()}}
        power = HEATING * LENGTH * PLATE * DEPTH
        if (set(audit["checks"]) != {"mass", "energy", "interface-heat-balance"} or scale != DEPTH
                or settings["setup.general.solver.two_dim_space"] != "planar"
                or settings["setup.reference_values.depth"] != 1.
                or settings['setup.cell_zone_conditions.solid.["plate"].sources.terms.["energy"]']
                != [dict(option="value", value=HEATING)]
                or sum(k.endswith(".thermal.thermal_condition") and v == "Coupled"
                       for k, v in settings.items()) != 2
                or obs["inlet_kg_s"] != physical["mass_kg_s"]["inlet"]
                or obs["joint_w"] != physical["joint_w"]["a"]
                or not math.isclose(abs(obs["inlet_kg_s"]), RHO*SPEED*HEIGHT*DEPTH, rel_tol=1e-6)
                or not math.isclose(physical["source_w"], power, rel_tol=1e-6)
                or not math.isclose(abs(obs["joint_w"]), power, rel_tol=.01)):
            raise ValueError("invalid_cht_integrals_or_settings")
    else:
        row["swirl"] = swirl(final)
        frame = 'setup.cell_zone_conditions.fluid.["rotor"].reference_frame.'
        bed = 'setup.cell_zone_conditions.fluid.["bed"].'
        if (graph["conservation_clauses"] != ["mass"] or settings["setup.models.energy.enabled"] is not False
                or settings[frame + "frame_motion"] is not True or settings[frame + "mrf_omega.value"] != OMEGA
                or settings[bed + "general.laminar"] is not True or settings[bed + "porous_zone.porous"] is not True
                or any(settings[bed + "porous_zone." + name + "_resistance"] != [dict(option="value", value=v)]*3
                       for name, v in (("viscous", D), ("inertial", C)))
                or row["swirl"]["mean_m_s"] <= row["swirl"]["min_mean_m_s"]):
            raise ValueError("invalid_rotation_or_porous_evidence")
    if audit["overall_verdict"] != MECHANICAL_MAX_VERDICT.value or not row["comparison"]["within_limit"]:
        raise ValueError("conservation_or_reference_failed")


def solve(row, store, graph, manifest):
    resources = graph["spec"]["resources"]
    limits = dict(max_wall_seconds=resources["wall_time_s"], max_ram_gb=resources["memory_gb"],
                  max_cores=resources["cores"])
    requirements = slot_requirements(dict(resource_limits=limits, source=dict(cell_count=manifest.cell_count)))
    start = time.monotonic()

    def check():
        check_budget(store.run_dir, limits, time.monotonic() - start)

    with workstation_slot(**requirements) as slot, external_scope(slot, None, recheck=check):
        check_budget(store.run_dir, limits, 0, admission=True, cell_count=manifest.cell_count)
        backend = PyFluentBackend(dimension=manifest.dimension, processor_count=resources["cores"],
                                  work_dir=store.run_dir)
        try:
            backend.connect()
            row["identity"] = backend.execution_identity()
            transact(backend, store)
        finally:
            row["exit"] = backend.disconnect()
            row["exited"] = row["exit"]["exited"]
            if row["exited"] is not True:
                raise RuntimeError("solver_exit_unverified")
    verify(row, store, graph, manifest)


def main():
    root = Path(tempfile.mkdtemp(prefix="omp-blind-"))
    path = root / "report.json"
    print(path, flush=True)
    checkout = check_license()
    report = dict(completed=[], runs=[], checkout={k: checkout.get(k) for k in (
        "status", "product_version", "build_id", "stage", "exited", "process_state")})
    atomic_write_json(path, report)
    if checkout["status"] != "PROBE_PASS" or checkout["exited"] is not True:
        raise RuntimeError("license_probe_failed")
    for case in (B1, B2):
        print(case, flush=True)
        row = dict(case=case)
        report["runs"].append(row)
        start = time.monotonic()
        try:
            store, graph, manifest = freeze(root, case)
            row.update(run_dir=str(store.run_dir), discovery=manifest.model_dump(), spec_sha256=graph["spec_sha256"],
                       clauses=graph["conservation_clauses"])
            atomic_write_json(path, report)
            solve(row, store, graph, manifest)
            report["completed"].append(case)
            print(row["conservation"]["overall_verdict"], row["comparison"], flush=True)
        except Exception as exc:
            row["error"] = str(exc)
            raise
        finally:
            row["elapsed_s"] = time.monotonic() - start
            atomic_write_json(path, report)


if __name__ == "__main__":
    main()
