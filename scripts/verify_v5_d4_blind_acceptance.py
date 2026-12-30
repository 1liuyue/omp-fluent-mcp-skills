"""Opt-in D4 acceptance. Use one fresh external root throughout.

For a full no-argument rerun set OMP_D4_CONFIG to an external JSON file with
output (new directory), signed_root (prior evidence), approved_sha256, speed
in m/s, optional surface_tension in N/m and rotation {radius, length, omega,
size} in SI. This performs licensed runs and checks each owned exit.

Run prepare with JSON dimensions for a square enclosure_with_obstacle, then
review the SVG before freeze with the approved SHA and actual reviewer.
Save the CLI doctor --check-license --json result as doctor.json in the root.
solve runs F1, udf builds F2, offline exercises the F3/F4 contracts. admission
only loads and previews VOF and DPM. rotate runs the real sliding case with
one rim pitch per step. A successful preview alone cannot qualify a solve.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4


def read(path):
    return json.loads(path.read_bytes())


def require(condition, code):
    if not condition:
        raise ValueError(code)


def cli(root, label, *args, code=0):
    result = subprocess.run([sys.executable, "-m", "omp_fluent_mcp.cli", *map(str, args)],
                            capture_output=True, timeout=180)
    path = root / (label + ".json")
    path.write_bytes(result.stdout)
    data = read(path)
    if code is not None:
        require(result.returncode == code, f"{label}: {data.get('error_code')}")
    return data


def occ_worker(request):
    """Round trip through STEP in the isolated worker, measure in SI."""
    import gmsh

    job = read(request)
    require(request.resolve().parent == Path.cwd().resolve() and request.name == "request.json"
            and Path(job["output_step"]).resolve() == Path.cwd().resolve()/"domain.step"
            and not Path(job["output_step"]).exists(), "worker_path")
    require(job["template_id"] == "enclosure_with_obstacle" and job["shape"] == "square"
            and job["coord_unit"] == "m", "unsupported_geometry")
    p = {k: v * 1000 for k, v in job["parameters_m"].items()}
    gmsh.initialize(readConfigFiles=False)
    try:
        model = gmsh.model
        occ = model.occ
        body = occ.addBox(0, 0, 0, p["length"], p["height"], p["depth"])
        spans = (p["size"], p["size"], p["obstacle_depth"])
        corner = [p["center_" + a] - s/2 for a, s in zip("xyz", spans)]
        tool = occ.addBox(*corner, *spans)
        occ.cut([(3, body)], [(3, tool)])
        occ.synchronize()
        gmsh.write(job["output_step"])
        gmsh.clear()
        occ.importShapes(job["output_step"])
        occ.synchronize()
        solid, = model.getEntities(3)
        bounds = model.getBoundingBox(*solid)
        ports = {}
        inner = []
        for d, tag in model.getEntities(2):
            center = occ.getCenterOfMass(d, tag)
            if all(bounds[i]+1e-5 < x < bounds[i+3]-1e-5 for i, x in enumerate(center)):
                inner.append(center)
            for index, role in ((0, "inlet"), (3, "outlet")):
                if abs(center[0]-bounds[index]) < 1e-5:
                    ports[role] = dict(area_m2=occ.getMass(d, tag)*1e-6,
                                       normal=model.getNormal(tag, [0., 0.]).tolist())
        require(len(inner) == 6, "obstacle_faces")
        axes = list(zip(*inner))
        size, width, depth = [(max(a)-min(a))*1e-3 for a in axes]
        require(math.isclose(size, width), "non_square")
        dims = {"center_"+k: (max(a)+min(a))*5e-4 for k, a in zip("xyz", axes)}
        features = dict(extent_m=[(bounds[i+3]-bounds[i])*1e-3 for i in range(3)],
                        dimensions_m=dict(dims, size=size, obstacle_depth=depth),
                        volume_m3=occ.getMass(*solid)*1e-9, region_count=len(model.getEntities(3)),
                        ports=ports, engine=gmsh.__version__)
        request.parents[1].joinpath("measured.json").write_text(json.dumps(features), encoding="utf8")
    finally:
        gmsh.finalize()


if __name__ == "__main__" and sys.argv[1:2] == ["occ"]:
    occ_worker(Path(sys.argv[2]))
    sys.exit(0)


from omp_platform.security import atomic_write_json, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

if __package__:
    from .smoke_v5_fluent242 import channel_spec, profile, run_tx
else:
    from smoke_v5_fluent242 import channel_spec, profile, run_tx


def red_checks(att, work):
    from dataclasses import asdict, replace
    from omp_platform.udf import UdfError, verify_and_load_promoted_udf, verify_reopened_udf_hooks

    copy = work/att.binary_path.name
    original = att.binary_path.read_bytes()
    copy.write_bytes(original)
    pinned = replace(att, binary_path=copy)
    calls = []
    verify_and_load_promoted_udf(pinned, copy, lambda path: calls.append(path) is None)
    require(calls == [copy], "control_not_reached")
    calls.clear()
    copy.write_bytes(original[:-1]+bytes([original[-1] ^ 1]))
    try:
        verify_and_load_promoted_udf(pinned, copy, calls.append)
    except UdfError as exc:
        require(str(exc) == "UDF_BINARY_TAMPERED" and not calls, "tamper_not_blocked")
    else:
        raise ValueError("tamper_accepted")
    hooks = list(att.expected_hooks)
    samples = [hooks[::-1], hooks[:-1], hooks + hooks[:1], [(*hooks[0][:2], "other")], None]
    results = [verify_reopened_udf_hooks(hooks, lambda: sample) for sample in samples]
    require([r.verdict for r in results] == [MECHANICAL_MAX_VERDICT, Verdict.FAIL, Verdict.FAIL,
                                            Verdict.FAIL, Verdict.UNKNOWN], "hook_check")
    return {"RED-01": dict(changed_bytes=1, loader_calls=len(calls), control="callback_only"),
            "RED-02": [asdict(r) for r in results]}


def udf(root):
    from dataclasses import asdict
    from importlib.metadata import version
    from omp_platform.udf import UdfAbiProfile, UdfAttestation, audit_binary, resolve_preprocessor
    from pyfluent_mcp_compat.server import OmpMcpServer

    work = root/"work/udf"
    work.mkdir(parents=True)
    server = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
    exe = resolve_preprocessor()
    report = dict(native_loaded=False, cl=shutil.which("cl"), compiler=str(exe),
                  linker=str(exe.with_name("lld-link.exe")), tools=len(server.list_tools()),
                  versions={p: version(p) for p in ("tree-sitter-c", "tree-sitter", "pefile")})
    header = '#include "udf.h"\n'
    source = "DEFINE_SOURCE(heating,c,t,dS,eqn){dS[eqn]=0;return 13;}"
    forms = dict(paste="#define BAD sys##tem\n"+source, external="extern int x;\n"+source,
                 branch=source.replace("dS[eqn]", "if(c>0)dS[eqn]"), library="MZ",
                 source=source, profile="DEFINE_PROFILE(flowrate,t,i){face_t f;begin_f_loop(f,t)"
                 "{F_PROFILE(f,t,i)=0.17;}end_f_loop(f,t)}")
    for key, body in forms.items():
        path = work/(key + (".dll" if key == "library" else ".c"))
        path.write_bytes((body if key == "library" else header+body).encode())
        mcp = server.call_tool("udf_audit", dict(source_path=str(path)))
        good = key in ("source", "profile")
        check = cli(root, key, "udf-check", path, "--preprocess", code=0 if good else 1)
        report[key] = dict(cli=check, mcp=mcp)
        atomic_write_json(root/"F2.json", report)
        if key == "library":
            require(mcp.get("error_code") == "binary_udf_forbidden", "binary_not_denied")
        else:
            require(mcp["ast_sandbox_ready"] and mcp["verdict"] == check["verdict"]
                    == (MECHANICAL_MAX_VERDICT if good else Verdict.FAIL), "audit_mismatch")
        if good:
            hook = "heating:DEFINE_SOURCE:volume" if key == "source" else "flowrate:DEFINE_PROFILE:inlet"
            result = cli(root, key+"-promotion", "promote-udf", root, path, "--hook", hook, code=None)
            report[key]["promotion"] = result
            if result["status"] == "promoted":
                binary = resolve_confined_path(result["binary_path"], [root/"inputs/udf"], must_exist=True)
                raw = read(binary.with_name("attestation.json"))
                att = UdfAttestation(**dict(raw, binary_path=binary))
                require(att.binary_sha256 == sha256_file(binary) == binary.parent.name
                        and att.source_sha256 == sha256_file(path)
                        and att.expanded_sha256 == check["expanded_sha256"], "attestation_drift")
                report[key]["binary"] = asdict(audit_binary(binary, UdfAbiProfile.fluent_242("windows")))
                if key == "source":
                    report.update(red_checks(att, work))
            atomic_write_json(root/"F2.json", report)
    require(report["tools"] == 31 and all("binary" in report[key] for key in ("source", "profile")),
            "promotion_incomplete")


def domain(parameters):
    from omp_platform.geometry.parametric_templates import compile_domain_plan
    return compile_domain_plan("enclosure_with_obstacle", shape="square", **parameters)


def prepare(root, parameters):
    from omp_platform.geometry.parametric_templates import generate_geometry_draft
    from omp_platform.geometry.dimension_audit import audit_draft_dimensions
    from omp_platform.project.manager import init_project

    plan = domain(parameters)
    slug = "duct-" + uuid4().hex[:10]
    init_project(root, slug)
    project = root / slug
    work = project / "work/geometry"
    result = generate_geometry_draft(plan, project, executable=sys.executable,
                                     worker_args=[str(Path(__file__).resolve()), "occ"])
    require(result.status == "generated", result.reason)
    record = audit_draft_dimensions(plan, result.draft_path, read(work/"measured.json"),
                                    output_check_path=work/"check.json", svg_sheet_path=work/"dimensions.svg")
    require(record["verdict"] == MECHANICAL_MAX_VERDICT, "dimension_audit")
    atomic_write_json(root/"draft.json", dict(project=slug, file=result.draft_path.name, parameters=parameters,
                                             sha256=record["draft_sha256"]))
    return record["draft_sha256"]


def project_dir(root):
    return resolve_confined_path(read(root/"draft.json")["project"], [root], must_exist=True)


def promote(root, digest, reviewer):
    from omp_platform.geometry.dimension_audit import handoff_promoted_geometry_to_mesh_intent
    from omp_platform.project.manager import promote_geometry

    draft = read(root/"draft.json")
    project = project_dir(root)
    work = project/"work/geometry"
    path = resolve_confined_path(draft["file"], [work], must_exist=True)
    plan = domain(draft["parameters"])
    check = work/"check.json"
    audit = read(check)
    require(reviewer.strip() and digest == sha256_file(path) == draft["sha256"] == audit["draft_sha256"]
            and audit["plan_digest"] == plan.plan_digest and audit["verdict"] == MECHANICAL_MAX_VERDICT,
            "approval_mismatch")
    audit["human_signoff"] = dict(approved=True, reviewer=reviewer)
    atomic_write_json(check, audit)
    receipt = promote_geometry(project, path, dimension_check_path=check, operator="D4")
    atomic_write_json(root/"promotion.json", receipt)
    height = min(plan.expected_extents_m)
    handoff = handoff_promoted_geometry_to_mesh_intent(
        project, receipt, plan, backend="gmsh", sizing=dict(min_size_m=height/6, max_size_m=height/2.6))
    doc = dict(source=handoff.source.model_dump(exclude_none=True),
               mesh_intent=handoff.mesh_intent.model_dump(exclude_none=True),
               topology=dict(regions=dict(core=dict(zone="volume", kind="fluid"))))
    atomic_write_json(project/"domain.json", doc)
    cli(root, "discover", "discover", project/handoff.source.rel_path)
    return cli(root, "mesh", "mesh", project/"domain.json", "--out", work)


def export_mesh(project, receipt, filename="domain.msh", limits=(300, 1200), *, sealed=False):
    import gmsh
    import numpy as np
    from omp_platform.meshing.gmsh_volume import volume_block, write_fluent

    path = resolve_confined_path(receipt["mesh_path"], [project/"work"], must_exist=True)
    require(sha256_file(path) == receipt["sha256"] and receipt["units"] == "m", "grid_drift")
    grid = read(path)
    points = {int(k): v for k, v in grid["nodes"].items()}
    cells = grid["cells"]["volume"]
    require(limits[0] <= len(cells) == receipt["cells"] <= limits[1], "cell_count")
    x = [v[0] for v in points.values()]
    groups = dict(inlet=[], outlet=[], walls=[])
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        model = gmsh.model
        model.addDiscreteEntity(3, 1)
        model.mesh.addNodes(3, 1, list(points), np.ravel(list(points.values())))
        model.mesh.addElementsByType(1, 4, [], np.ravel(cells))
        for tag, faces in enumerate(grid["boundaries"].values(), 1):
            xs = [points[n][0] for face in faces for n in face]
            role = "walls"
            for port, bound in (("inlet", min(x)), ("outlet", max(x))):
                if all(abs(v-bound) < 1e-10 for v in xs):
                    role = port
            groups[role].append(tag)
            model.addDiscreteEntity(2, tag)
            model.mesh.addElementsByType(tag, 2, [], np.ravel(faces))
        xyz, types, faces = volume_block(model, points, groups, model.mesh.getElements(3), "interior")
        output = resolve_confined_path(filename, [project/"work"])
        write_fluent(output, [("volume", "fluid", xyz, types)], faces, dict(
            interior="interior", inlet="wall" if sealed else "velocity-inlet", outlet="wall" if sealed else "pressure-outlet", walls="wall"))
        return output
    finally:
        gmsh.finalize()


def compose(root, speed):
    from omp_platform.project.manager import register_input_file

    project = project_dir(root)
    mesh = export_mesh(project, read(root/"mesh.json"))
    raw = channel_spec(register_input_file(project, mesh),
                       [dict(path="solution.controls.limits.min_pressure", value=5.)])
    del raw["boundary_defaults"]
    raw.update(project_slug=project.name, title="Obstacle flow", origin="blind",
               named_expressions=dict(FeedSpeed=dict(expression=f"{speed} [m/s]", unit="m/s")))
    raw["characteristic_length"]["value"] = min(read(project/"work/geometry/measured.json")["extent_m"])
    raw["boundaries"]["supply"]["values"]["velocity"] = dict(kind="expression", name="FeedSpeed")
    raw["boundaries"]["sides"] = dict(kind="wall", zone="walls")
    raw["execution"]["stages"] = [dict(iterations=100)]
    raw["observations"] = {
        role: dict(target=dict(kind="boundary", role=role), field=dict(kind="standard", name="pressure"),
                   reduction="area-average") for role in ("supply", "exit")}
    atomic_write_json(project/"project.json", raw)
    store = RunStore(project/"runs/solve")
    store.init_run(run_id="solve", decision="verification")
    cli(root, "compose", "compose", store.run_dir, "--patch", project/"project.json", "--freeze")
    require(store.verify_spec_snapshot_integrity()["anchored"], "unanchored")


def processes():
    import psutil
    return sorted(p.pid for p in psutil.process_iter(["name"])
                  if (p.info["name"] or "").lower().startswith(("fluent", "cortex", "fl_mpi", "fl242")))


def solve(root, out, license_path):
    from omp_platform.jobs.supervision import check_budget, workstation_slot
    from omp_platform.store._external import external_scope
    from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
    from pyfluent_mcp_compat.fluent242.api_tree import validate_tier2_against_api_tree

    project = project_dir(root)
    store = RunStore(project/"runs/solve")
    spec = read(project/"project.json")
    mesh = resolve_confined_path(spec["source"]["rel_path"], [project], must_exist=True)
    out.mkdir()
    probe = read(license_path)["license_probe"]
    require(probe["status"] == "PROBE_PASS" and probe["exited"] is True and not processes(), "preflight")
    report = dict(license=probe, mesh=read(root/"mesh.json"))
    started = time.monotonic()

    def check():
        check_budget(out, dict(max_wall_seconds=600, max_ram_gb=4), time.monotonic()-started)

    try:
        with workstation_slot(reserve_cores=1, reserve_ram_gb=4) as slot, external_scope(slot, None, recheck=check):
            tree = profile(out, mesh, report)
            validate_tier2_against_api_tree(spec["native_settings_ops"], tree)
            atomic_write_json(out/"F1.json", report)
            backend = PyFluentBackend(processor_count=1, work_dir=store.run_dir)
            try:
                backend.connect()
                report["solver"] = backend.execution_identity()
                require(report["solver"]["build_id"] == "10192", "build_mismatch")
                report["result"] = run_tx(backend, store, "solve_spec", tree)
            finally:
                report["exit"] = backend.disconnect()
                require(report["exit"].get("exited") is True, "exit_unverified")
    finally:
        report["residual_processes"] = processes()
        atomic_write_json(out/"F1.json", report)
    verify_live(report, spec)


def verify_live(report, spec):
    result = report["result"]
    cold = result["reload_receipt"]
    require(not report["residual_processes"] and result["simulated"] is False
            and all(x.get("exited") is True for x in (report["license"], report["profile_exit"], report["exit"]))
            and cold["prior_exited"] is True and cold["reloaded"] is True and cold["finite_ok"] is True
            and result["stages"][0]["completed"] > 0
            and result["conservation"]["overall_verdict"] == MECHANICAL_MAX_VERDICT, "incomplete_solve")
    methods = result["methods"]
    require(methods["tier1_baseline"] == methods["tier1_readback"] == cold["tier1_readback"], "tier1_drift")
    settings = cold["tier1_readback"]
    require(spec["native_settings_ops"] and spec["named_expressions"]
            and result["mutation_tier"] == "tier2_extended"
            and report["solver"]["build_id"] == "10192" and result["final_verified"] is True,
            "incomplete_tiers")
    for name, expression in spec["named_expressions"].items():
        require(settings[f'setup.named_expressions.["{name}"].definition'] == expression["expression"]
                and any(key.endswith(".momentum.velocity.value") and val == name
                        for key, val in settings.items()), "expression_drift")
    for op in spec["native_settings_ops"]:
        path = op["path"]
        require(methods["before"][path] != op["value"] == methods["tier2_readback"][path]
                == cold["tier2_readback"][path], "tier2_drift")


def postprocess(root, out):
    from omp_platform.post import PostOp, cross_check_observations

    project = project_dir(root)
    report = read(out/"F1.json")
    verify_live(report, read(project/"project.json"))
    result = report["result"]
    run = project/"runs/solve"
    case, = run.rglob("final.cas.h5")
    data = case.with_name("final.dat.h5")
    require(sha256_file(case) == result["cas_sha256"] and sha256_file(data) == result["dat_sha256"],
            "cff_drift")
    op = PostOp(case, data, spec=read(run/"input/spec-snapshot.json")["spec"])
    offline = op.execute()
    cross = cross_check_observations(offline, result["observations"])
    atomic_write_json(out/"post.json", dict(offline=offline, cross_check=cross))
    require(cross["overall_verdict"] == MECHANICAL_MAX_VERDICT, "cross_check")
    mesh = project/"work/geometry/mesh.json"
    require(sha256_file(mesh) == report["mesh"]["sha256"], "mesh_drift")
    figure = render_sections(out, case, data, ["volume"], "solve")
    atomic_write_json(out/"verified.json", dict(report, cross_check=cross, figure=figure))


def render_sections(out, case, data, regions, run_id, *, phase_field=None):
    """Attach region samples in CFF cell-ID order, preserving voids and NCI boundaries."""
    import h5py
    import numpy as np
    from omp_platform.post import PostOp
    from omp_platform.post.connectivity import connectivity, volume_grid, zone_table
    from omp_platform.viz import ColorbarGroup, FieldData, FieldRef, GridSlot, Layout, Panel, VizSpec

    with h5py.File(case, "r") as stream:
        mesh = stream["meshes/1"]
        points, _, _, cells = connectivity(mesh)
        zones = zone_table(mesh, "cells", ("id", "minId", "maxId"))
    require(set(zones) == set(regions), "zone_drift")
    volume = volume_grid(points, cells)
    channels = [("pressure", "Pa", "Gauge pressure"), ("velocity-magnitude", "m/s", "Speed")]
    if phase_field:
        channels[0] = ("volume-fraction", "1", "Water volume fraction")
    if len(regions) > 1:
        # Longitudinal section, plot z horizontally and x vertically.
        volume.points = volume.points[:, [2, 0, 1]].copy()
    fields, panels, colors = {}, [], []
    for i, (key, unit, title) in enumerate(channels):
        values = np.full(len(cells), np.nan)
        for zone, span in zones.items():
            sample = dict(target=dict(kind="region", role=zone),
                          field=dict(kind="standard", name=key), reduction="sample")
            if key == "volume-fraction":
                sample["field"] = dict(kind="cff-svar", name=phase_field)
            part = PostOp(case, data, sample_limit=len(cells)).execute({"field": sample})["field"]
            if key == "volume-fraction":
                require(min(part) >= -1e-9 and max(part) <= 1+1e-9 and min(part) < .05 and max(part) > .95,
                        "missing_free_surface")
                atomic_write_json(out/"phase-field.json", dict(operation=sample, values=part))
            start, end = span["minId"]-1, span["maxId"]
            require(len(part) == end-start, "cell_support_drift")
            values[start:end] = part
        require(np.isfinite(values).all(), "missing_field")
        volume.cell_data[key] = values
        plane = volume.cell_data_to_point_data().slice(normal="z", origin=volume.center).clean()
        fields[key] = FieldData.from_mesh(plane, key, unit).model_dump(mode="json")
        ref = FieldRef(run_id=run_id, observation_id="section", field_id=key, unit=unit)
        panels.append(Panel(panel_id=f"p{i}", slot=GridSlot(row=0, col=i), renderer_id="contour_2d",
                            sources=[ref], title=title, colorbar_group=key))
        lo, hi = min(fields[key]["values"]), max(fields[key]["values"])
        require(hi > lo, "constant_section")
        step = 10. ** math.floor(math.log10(hi-lo))
        bounds = (math.floor(lo/step)*step, math.ceil(hi/step)*step)
        if key == "volume-fraction":
            bounds = (0., 1.)
        colors.append(ColorbarGroup(group_id=key, unit=unit, requested_range=bounds,
                                    colormap=("coolwarm", "viridis")[i]))
    viz = VizSpec(layout=Layout(cols=2, width_pt=630, height_pt=210, gap_pt=24, margins_pt=22, dpi=600),
                  panels=panels, colorbar_groups=colors)
    path = atomic_write_json(out/"vizspec.json", dict(viz.model_dump(mode="json"),
                                                       fields={run_id: dict(section=fields)}))
    figure = cli(out, "render", "render", path, "--out", out)
    require(figure["verdict"] == MECHANICAL_MAX_VERDICT and figure["qc"]["dpi_effective"] >= 600,
            "figure_incomplete")
    return figure


def frontier_mesh(root):
    p = project_dir(root)
    doc = read(p/"domain.json")
    doc["mesh_intent"]["sizing"]["max_size_m"] *= 1.3
    cli(root, "coarse", "mesh", atomic_write_json(p/"coarse.json", doc), "--out", p/"work/coarse")


def frontier_graphs(root, names=("vof", "dpm"), *, surface_tension=None):
    from omp_platform.project.manager import register_input_file
    from omp_platform.tx import freeze_spec_snapshot

    for name in names:
        project = root/name
        mesh = export_mesh(project_dir(root), read(root/"coarse.json"), name+".msh", (200, 600),
                           sealed=name == "vof")
        raw = channel_spec(register_input_file(project, mesh), [])
        raw.update(project_slug=name, origin="blind")
        del raw["boundary_defaults"]
        raw["boundaries"]["sides"] = dict(kind="wall", zone="walls")
        raw["physics"]["flow"].update(time_mode="transient", gravity_m_s2=[0., -9.81, 0.])
        raw["execution"]["stages"] = [dict(steps=5, iterations=15, time_step_s=.001)]
        tolerances = raw["acceptance"]["conservation_tolerances"]
        tolerances["mass-storage"] = .001
        if name == "vof":
            raw["materials"]["water"] = dict(kind="fluid", properties=dict(
                density=dict(kind="constant", value=998.), viscosity=dict(kind="constant", value=.001)))
            grid = read(Path(read(root/"coarse.json")["mesh_path"]))
            heights = [p[1] for p in grid["nodes"].values()]
            level = min(heights) + .46*(max(heights)-min(heights))
            raw["physics"]["multiphase"] = dict(model="vof", phases=["air", "water"],
                                                   layer=dict(axis="y", level_m=level))
            if surface_tension is not None:
                raw["physics"]["multiphase"]["interactions"] = [
                    dict(kind="csf", primary="air", secondary="water", parameters=dict(coefficient_n_m=surface_tension))]
            raw["boundaries"] = {k: dict(kind="wall", zone=b["zone"]) for k, b in raw["boundaries"].items()}
            raw["observations"] = {}
            raw["execution"] = dict(initialization="standard", transient_order=1,
                                    stages=[dict(steps=4, iterations=150, time_step_s=.0002,
                                                 residual_targets=dict.fromkeys(("continuity", "x-velocity",
                                                                                "y-velocity", "z-velocity"), 1e-6))])
            tolerances.update(mass=1e-6, **{"mass-storage": 1e-6})
            for phase in ("air", "water"):
                tolerances["phase-mass:"+phase] = 1e-6
        else:
            raw["materials"]["dust"] = dict(kind="particle", properties=dict(
                density=dict(kind="constant", value=1450.)))
            raw["physics"]["dpm"] = dict(enabled=True, coupling="two-way", injections=[
                dict(material="dust", boundary="supply", mass_flow_kg_s=2e-6,
                     diameter_m=32e-6, velocity_m_s=[.23, 0., 0.])])
            tolerances["particle-mass"] = 1e-8
        store = RunStore(project/"runs"/name)
        store.init_run(run_id=name, decision="verification")
        freeze_spec_snapshot(atomic_write_json(project/"project.json", raw), store.run_dir,
                             input_manifest_sha256=sha256_file(project/"inputs/input_manifest.json"))


def admission(root):
    """Exercise the real preview boundary only. No unsupported solver writes."""
    from omp_platform.jobs.supervision import check_budget, workstation_slot
    from omp_platform.store._external import external_scope
    from omp_platform.tx.binding import BindingError
    from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
    from pyfluent_mcp_compat.fluent242.adapter import Fluent242Adapter

    probe = read(root/"doctor.json")["license_probe"]
    require(probe["status"] == "PROBE_PASS" and probe["exited"] is True and not processes(), "preflight")
    report = dict(live_solves=[], mesh=read(root/"coarse.json"))
    start = time.monotonic()

    def check():
        check_budget(root, dict(max_wall_seconds=600, max_ram_gb=4), time.monotonic()-start)

    with workstation_slot(reserve_cores=1, reserve_ram_gb=4) as slot, external_scope(slot, None, recheck=check):
        for name in ("vof", "dpm"):
            store = RunStore(root/name/"runs"/name)
            backend = PyFluentBackend(processor_count=1, work_dir=store.run_dir)
            report[name] = row = {}
            try:
                backend.connect()
                row["identity"] = backend.execution_identity()
                require(row["identity"]["build_id"] == "10192", "wrong_build")
                row["source"] = run_tx(backend, store, "load_source")
                row["read_udf_listed"] = "read_udf" in dir(backend._require_session().tui.file)
                try:
                    preview = Fluent242Adapter(backend, store).transaction({"solve_spec": True})
                except BindingError as exc:
                    row["preview_error"] = exc.code
                else:
                    row["preview_sha256"] = preview["preview_sha256"]
            finally:
                row["exit"] = backend.disconnect()
                row["residual_processes"] = processes()
                atomic_write_json(root/"admission.json", report)
                require(row["exit"].get("exited") is True and not row["residual_processes"], "exit_unverified")
    return report


def frontier_contracts():
    """Analytical fixtures only. Cold-readback inputs are independent of compiled assertions."""
    from omp_platform.physics import compile_frontier_physics, verify_frontier_cold_reload
    from omp_platform.post.frontier_conservation import Tolerance, audit_frontier_conservation

    context = dict(materials=["water", "air", "dust"], regions=["moving", "fixed"],
                   boundaries={"supply": "inlet", "joint": "interface", "surface": "wall"},
                   solver="pressure-based", time_mode="transient", thermal=True, dimension=3)
    capabilities = ("multiphase vof csf dpm two-way motion sliding dynamic 6dof non-newtonian power-law "
                    "real-gas peng-robinson chemkin surface_reactions").split()
    tolerances = {k: Tolerance(1e-10, 1e-7, 1e-8) for k in (
        "phase_mass", "dpm_exchange", "dpm_momentum", "ale_storage", "geometric_conservation",
        "element_balance", "surface_site_balance", "surface_exchange")}
    phases = dict(model="vof", fractions=dict(air=.62, water=.38), interactions=[
        dict(primary="air", secondary="water", kind="csf", coefficient=.072)])
    injection = dict(material="dust", boundary="supply", mass_flow_kg_s=2e-6,
                     diameter_m=32e-6, velocity_m_s=[.23, 0., 0.], evaporating=False)
    particles = dict(injections=[injection])
    coupling = dict(coupling="two-way")
    sites = dict(wall="surface", site_density=.05, coverages={"vacant": .6, "H*": .4},
                 reactions=[{"H2": -1., "vacant": -2., "H*": 2.}])
    species = dict(fractions=dict(H2=.16, O2=.84, H2O=0.),
                   atoms={"H2": {"H": 2}, "O2": {"O": 2}, "H2O": {"H": 2, "O": 1},
                          "vacant": {}, "H*": {"H": 1}})
    reactions = dict(reactions=[dict(H2=-2., O2=-1., H2O=2.)])
    law = dict(material="water", model="power-law", parameters=dict(consistency=.24, index=.76),
               shear_rate_range=[.2, 90.], viscosity_bounds=[.01, 3.])
    gas = dict(material="air", eos="peng-robinson", fractions=dict(N2=.79, O2=.21),
               pressure_range_pa=[9e4, 2e6], temperature_range_k=[230., 530.],
               pressure_pa=4e5, temperature_k=311.)
    cases = {
        "vof": (dict(multiphase=phases), {"models.multiphase": phases}, dict(phase_mass={
            k: dict(storage_rate=v, net_outflow=-v, source=0.) for k, v in (("air", -.04), ("water", .04))})),
        "dpm": (dict(dpm=dict(particles, **coupling)), {"models.dpm": particles, "coupling.dpm": coupling},
                dict(dpm_exchange=dict(injected=2e-6, escaped=1.3e-6, trapped=.4e-6, storage_change=.3e-6,
                                       particle_mass_exchange=0., continuous_mass_exchange=0.,
                                       particle_impulse=[-1e-6, 0., 0.], continuous_impulse=[1e-6, 0., 0.]))),
        "chemkin": (dict(chemkin=dict(species, **reactions, surface_reactions=sites)),
                    {"models.species": species, "models.chemkin": reactions, "models.surface_reactions": sites},
                    dict(element_balance={k: dict(inlet=3., outlet=1., wall_deposition=1., source=0.,
                                                  storage_rate=1.) for k in ("H", "O")},
                         surface_site_balance=dict(coverages=sites["coverages"], exchange={
                             k: dict(gas=-.1, solid=.1) for k in ("H", "O")}))),
        "non-newtonian": ({"non-newtonian": law}, {"materials.viscosity": law}, {}),
        "real-gas": ({"real-gas": gas}, {"materials.eos": gas}, {}),
    }
    for model, extra in [("sliding", dict(interface="joint")), ("dynamic", {}),
                         ("6dof", dict(mass=1.2, inertia=[[2., 0., 0.], [0., 3., 0.], [0., 0., 4.]]))]:
        motion = dict(model=model, region="moving", **extra)
        cases[model] = (dict(motion=motion), {"models.motion": motion}, dict(
            ale_storage=dict(storage_rate=.37, ale_net_outflow=-.37, source=0.),
            geometric_conservation=dict(volume_rate=.12, swept_volume_flux=.12)))
    rows = {}
    for key, (modules, active, balances) in cases.items():
        plan = compile_frontier_physics(context, modules, capabilities=capabilities)
        snapshot = dict.fromkeys(("materials.viscosity", "materials.eos", "models.multiphase", "models.species",
                                  "models.chemkin", "models.surface_reactions", "models.turbulence",
                                  "models.motion", "models.dpm", "coupling.dpm"), False)
        snapshot.update(active)
        snapshot["flow"] = {k: v for k, v in context.items() if k != "materials"}
        snapshot["materials.names"] = context["materials"]
        evidence = {k: dict(window=[0., 1.], data=v) for k, v in balances.items()}
        rows[key] = dict(scope="offline", modules=modules, evidence=evidence,
                         reload=verify_frontier_cold_reload(plan, snapshot),
                         drift=verify_frontier_cold_reload(plan, dict(snapshot, flow=False)),
                         conservation=audit_frontier_conservation(plan, evidence, tolerances))
    return rows


def recovery():
    from dataclasses import replace
    from omp_platform.recovery.playbook import (
        RecoveryEvidence, RecoveryPlaybook, RecoveryBudget, RecoveryPhase as Phase,
        RecoveryEvent as Event, SolverBaseline,
    )
    from omp_platform.spec_identity import canonical_digest

    settings = dict(schemes={"momentum": "second-order-upwind", "energy": "second-order"},
                    tolerances={"x-velocity": 2e-5, "energy": 4e-7}, equations=("x-velocity", "energy"),
                    urf={"momentum": .72}, cfl=3., pseudo_transient=False,
                    amg_settings={"pressure": "default"}, time_step_s=None)
    base = SolverBaseline(**settings, settings_sha256=canonical_digest(settings))
    data = RecoveryEvidence(residuals={"x-velocity": 1e-6, "energy": 2e-8}, monitor_values={"exit": 303.},
                            observed_schemes=base.schemes, observed_tolerances=base.tolerances,
                            observed_equations=base.equations, settings_sha256=base.settings_sha256,
                            checkpoint_id="stable")
    book = RecoveryPlaybook(base, RecoveryBudget(max_l1_attempts=1), staged_equations=("energy",))
    l1 = book.step(Event.STAGNATED, data)
    l2 = l1.step(Event.DIVERGED, data)
    warm = replace(data, observed_schemes={k: "first-order-upwind" for k in base.schemes})
    enabled = l2.step(Event.STABLE, warm)
    restore = enabled.step(Event.STABLE, warm)
    lowered = restore.step(Event.READBACK_OK, warm)
    verify = restore.step(Event.READBACK_OK, data)
    final = replace(data, solved_iterations_after_restore=10)
    success = verify.step(Event.FINAL_CRITERIA_MET, final)
    relaxed = verify.step(Event.FINAL_CRITERIA_MET, replace(
        final, observed_tolerances=dict(base.tolerances, energy=1e-5)))
    stop = relaxed.step(Event.STABLE, data)
    require((l1.phase, l2.phase, success.phase, relaxed.phase, stop.phase) ==
            (Phase.L1_DAMP, Phase.L2_FIRST_ORDER, Phase.RECOVERED, Phase.L3_DIAGNOSE, Phase.STOPPED)
            and lowered.reason == "FINAL_SCHEME_DOWNGRADED" and relaxed.reason == "TOLERANCE_RELAXED",
            "recovery_contract")
    return dict(baseline=settings, phases=[s.phase for s in (l1, l2, enabled, restore, verify, success)],
                restored=dict(schemes=dict(final.observed_schemes), tolerances=dict(final.observed_tolerances)),
                attempts=success.attempts, extra_iterations=success.extra_iterations,
                rejected=[lowered.reason, relaxed.reason], fail_closed=[relaxed.phase, stop.phase])


def spectrum():
    import numpy as np
    from hashlib import sha256
    from omp_platform.convergence.spectral import (
        MonitorSeries, TransientPolicy, evaluate_three_spectrum_convergence,
    )
    times = np.arange(1000)/100
    values = 7.5 + .65*np.sin(2*np.pi*6*times)
    series = MonitorSeries("lift", times, values, 1, source_sha256=sha256(values.tobytes()).hexdigest())
    policy = TransientPolicy(2, 7.9, ("lift",), (2, 12), {"lift": .1})
    result = evaluate_three_spectrum_convergence([series], policy, accepted_start_s=0, accepted_end_s=9.99)
    require(result["eligible"] and result["verdict"] == MECHANICAL_MAX_VERDICT
            and all(result[k]["met"] for k in ("duration", "half_window", "fft_period")), "spectra")
    return result


def study(root, mesh):
    from omp_platform.project.manager import register_input_file
    from omp_platform.studies import StudyDAG, StudyNode, summarize_study_dag

    project = root/"offline"
    base = channel_spec(register_input_file(project, mesh), [])
    base.update(project_slug=project.name, origin="offline")
    del base["boundary_defaults"]
    base["boundaries"]["sides"] = dict(kind="wall", zone="walls")
    nodes = [StudyNode(str(i), [dict(op="replace", path="/boundaries/supply/values/velocity", value=u)])
             for i, u in enumerate((.031, .053, .079, .109))]
    dag = StudyDAG("faults", base, nodes)
    ledger = dag.materialize(project)
    for node, row, status in zip(nodes, dag.read_nodes(project), ("completed", "failed", "blocked", "pending"),
                                 strict=True):
        ledger.upsert_study_node(node_id=node.node_id, study_id=dag.study_id, run_id=node.node_id,
                                 parent_node_id=None, ir_patch=node.ir_patch, warmstart_mode=row["warmstart_mode"],
                                 warmstart_audit=json.loads(row["warmstart_audit_json"]), status=status)
    summary = summarize_study_dag(dag, dag.read_nodes(project))
    require(summary["verdict"] == Verdict.FAIL and summary["total_nodes"] == 4 and summary["failed_nodes"] == 1
            and summary["completed_nodes"] == 1 and summary["pending_nodes"] == 2
            and summary["denominator_intact"], "lost_nodes")
    return dict(summary=summary, ledger=str(ledger.db_path))


def autonomy(root):
    result = dict(scope="offline_fault_injection", recovery=recovery(), spectral=spectrum(),
                  study=study(root, project_dir(root)/"work/domain.msh"))
    atomic_write_json(root/"F4.json", result)


def sliding_graph(project, radius, length, omega, size):
    """Two independent coaxial fluid blocks with a sliding transverse interface."""
    import gmsh
    from omp_platform.meshing.gmsh_volume import volume_block, write_fluent
    from omp_platform.project.manager import register_input_file
    from omp_platform.tx import freeze_spec_snapshot

    project.mkdir()
    path = project/"rotating.msh"
    groups, blocks = {}, []
    region_names = ["rotor", "stator"]
    sides = ["moving", "fixed"]
    pitches = []
    kinds = dict(inlet="velocity-inlet", outlet="pressure-outlet", moving="wall", fixed="wall")
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for i, name in enumerate(region_names):
            gmsh.clear()
            model = gmsh.model
            model.occ.addCylinder(0, 0, i*length, 0, 0, length, radius)
            model.occ.synchronize()
            surfaces = {}
            for _, tag in model.getEntities(2):
                z = model.occ.getCenterOfMass(2, tag)[2]
                if model.getType(2, tag) == "Cylinder":
                    zone = name+"-wall"
                    kinds[zone] = "wall"
                elif math.isclose(z, length):
                    zone = sides[i]
                else:
                    zone = "outlet" if i else "inlet"
                surfaces[zone] = [tag]
            model.mesh.setSize(model.getEntities(0), size)
            model.mesh.generate(3)
            # Advance a full polygon pitch per step. A fractional pitch on this
            # faceted circular perimeter creates real uncovered wall patches.
            rim, = model.getBoundary([(2, surfaces[sides[i]][0])], oriented=False)
            pitches.append(sum(map(len, model.mesh.getElements(*rim)[1])))
            tags, coords, _ = model.mesh.getNodes()
            interior = name+"-interior"
            kinds[interior] = "interior"
            xyz, types, faces = volume_block(
                model, dict(zip(tags, coords.reshape(-1, 3), strict=True)), surfaces,
                model.mesh.getElements(3), interior, node_offset=sum(len(b[2]) for b in blocks),
                cell_offset=sum(len(b[3]) for b in blocks))
            groups.update(faces)
            blocks.append((name, "fluid", xyz, types))
        write_fluent(path, blocks, groups, kinds)
    finally:
        gmsh.finalize()
    raw = channel_spec(register_input_file(project, path), [])
    raw.update(project_slug=project.name, origin="blind", title="Sliding interface")
    del raw["boundary_defaults"]
    regions = {k: dict(kind="fluid", zone=k, material="air") for k in region_names}
    regions["rotor"]["motion"] = dict(kind="sliding", axis=[0., 0., 1.], origin_m=[0., 0., 0.],
                                      angular_speed_rad_s=omega)
    for name in region_names:
        raw["boundaries"][name+"Wall"] = dict(zone=name+"-wall", kind="wall", region=name)
    raw["boundaries"]["supply"].update(region="rotor", values=dict(velocity=.19))
    raw["boundaries"]["exit"].update(region="stator")
    joint = dict(kind="sliding-mesh", regions=region_names, zones=sides, conformal=False)
    raw["topology"] = dict(regions=regions, interfaces=dict(joint=joint))
    raw["characteristic_length"]["value"] = radius*2
    raw["physics"]["flow"]["time_mode"] = "transient"
    require(pitches[0] == pitches[1] and pitches[0] > 3 and omega != 0, "rim_mismatch")
    dt = math.tau / (pitches[0] * abs(omega))
    targets = dict.fromkeys(("continuity", "x-velocity", "y-velocity", "z-velocity"), 1e-5)
    raw["execution"]["stages"] = [dict(iterations=120, steps=3, time_step_s=dt, residual_targets=targets)]
    raw["acceptance"]["conservation_tolerances"].update({"mass-storage": .001, "ale-mass-storage": .001})
    store = RunStore(project/"runs/rotate")
    store.init_run(run_id="rotate", decision="verification")
    freeze_spec_snapshot(atomic_write_json(project/"project.json", raw), store.run_dir,
                         input_manifest_sha256=sha256_file(project/"inputs/input_manifest.json"))
    atomic_write_json(project/"grid.json", dict(cells={b[0]: len(b[3]) for b in blocks}, zones=kinds,
                                                pitch_count=pitches[0], time_step_s=dt))


def live_transient(root, project, run):
    from omp_platform.jobs.supervision import check_budget, workstation_slot
    from omp_platform.store._external import external_scope
    from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend

    probe = read(root/"doctor.json")["license_probe"]
    require(probe["status"] == "PROBE_PASS" and probe["exited"] is True and not processes(), "preflight")
    store = RunStore(project/"runs"/run)
    report = dict(grid=read(project/"grid.json" if run == "rotate" else root/"coarse.json"))
    start = time.monotonic()

    def check():
        check_budget(project, dict(max_wall_seconds=600, max_ram_gb=4), time.monotonic()-start)

    with workstation_slot(reserve_cores=1, reserve_ram_gb=4) as slot, external_scope(slot, None, recheck=check):
        backend = PyFluentBackend(processor_count=1, work_dir=store.run_dir)
        try:
            backend.connect()
            report["identity"] = backend.execution_identity()
            require(report["identity"]["build_id"] == "10192", "wrong_build")
            report["result"] = run_tx(backend, store, "solve_spec")
        finally:
            report["exit"] = backend.disconnect()
            report["residual_processes"] = processes()
            atomic_write_json(project/("sliding.json" if run == "rotate" else run+".json"), report)
            require(report["exit"].get("exited") is True and not report["residual_processes"], "exit_unverified")
    if run == "rotate":
        verify_rotation(project)
    else:
        verify_vof(project)


def verify_vof(project):
    import h5py
    import numpy as np
    from omp_platform.physics import compile_frontier_physics, verify_frontier_cold_reload
    from omp_platform.post.frontier_conservation import Tolerance, audit_frontier_conservation
    from omp_platform.post.connectivity import connectivity, volume_grid, zone_table

    report = read(project/"vof.json")
    run = project/"runs/vof"
    spec = read(run/"input/spec-snapshot.json")["spec"]
    result = report["result"]
    cold = result["reload_receipt"]
    stage, = result["stages"]
    trace = stage["phase_inventory"]
    setup, = spec["execution"]["stages"]
    require(result["simulated"] is False and cold["prior_exited"] is True
            and report["exit"]["exited"] is True and not report["residual_processes"]
            and cold["reloaded"] and cold["finite_ok"] and len(trace) == setup["steps"]+1
            and trace[0]["time_s"] == 0 and math.isclose(stage["flow_time_s"], setup["time_step_s"]*setup["steps"])
            and result["conservation"]["overall_verdict"] == MECHANICAL_MAX_VERDICT, "vof_incomplete")
    case, = run.rglob("final.cas.h5")
    data = case.with_name("final.dat.h5")
    require(sha256_file(case) == result["cas_sha256"] and sha256_file(data) == result["dat_sha256"],
            "cff_drift")
    state = cold["tier1_readback"]
    names = spec["physics"]["multiphase"]["phases"]
    materials = [state[f'setup.models.species.model.phase_material.["phase-{i}"]'] for i in (1, 2)]
    require(names == materials and state == result["methods"]["tier1_readback"], "phase_material_drift")
    with h5py.File(case, "r") as stream:
        mesh = stream["meshes/1"]
        regions = list(zone_table(mesh, "cells", ("id",)))
        points, _, _, cells = connectivity(mesh)
        text = stream["settings/Rampant Variables"].asstr()[0]
    figure = render_sections(project, case, data, regions, "vof", phase_field="phase-3/SV_VOF")
    water = np.asarray(read(project/"phase-field.json")["values"])
    grid = volume_grid(points, cells)
    volumes = grid.compute_cell_sizes()["Volume"]
    density = [state[f'setup.materials.fluid.["{m}"].density.value'] for m in names]
    layer = spec["physics"]["multiphase"]["layer"]
    initial = grid.cell_centers().points[:, "xyz".index(layer["axis"])] < layer["level_m"]
    for values, inventory in ((initial.astype(float), trace[0]), (water, cold["phase_inventory"])):
        for m, rho, field in zip(names, density, (1-values, values), strict=True):
            require(math.isclose(float(field @ volumes)*rho, inventory["mass_kg"][m], rel_tol=1e-7),
                    "phase_inventory_crosscheck")
    def fractions(row):
        return {m: round(row["mass_kg"][m]/rho/row["volume_m3"], 10)
                for m, rho in zip(names, density, strict=True)}
    context = dict(materials=names, solver=spec["physics"]["flow"]["solver"], time_mode="transient",
                   dimension=3, thermal=False, regions=[r["zone"] for r in spec["topology"]["regions"].values()],
                   boundaries={b["zone"]: b["kind"] for b in spec["expanded_boundaries"].values()})
    pairs = [dict(kind=x["kind"], primary=x["primary"], secondary=x["secondary"],
                  coefficient=x["parameters"]["coefficient_n_m"]) for x in spec["physics"]["multiphase"]["interactions"]]
    plan = compile_frontier_physics(context, dict(multiphase=dict(model="vof", fractions=fractions(trace[-1]),
                                                                 interactions=pairs)),
                                    capabilities={"multiphase", "vof", "csf"})
    observed = cold_model_flags(text, state, materials, cold["pair"]["phase_count"])
    from pyfluent_mcp_compat.fluent242.adapter import read_csf
    require("(sg-dynmesh? . #f)" in text, "unexpected_motion")
    sigma = read_csf(text)
    interactions = []
    if sigma is not False:
        require(state["setup.models.multiphase.surface_tension"] == sigma, "csf_drift")
        interactions.append(dict(kind="csf", primary=materials[0], secondary=materials[1], coefficient=sigma))
    observed["models.motion"] = False
    observed["materials.names"] = materials
    observed["flow"] = dict(solver=state["setup.general.solver.type"], thermal=state["setup.models.energy.enabled"],
                            time_mode="transient" if state["setup.general.solver.time"].startswith("unsteady")
                            else "steady", dimension=cold["pair"]["dimension"], regions=regions,
                            boundaries=result["boundary_zones"])
    observed["models.multiphase"] = dict(model=state["setup.models.multiphase.models"],
                                         fractions=fractions(cold["phase_inventory"]), interactions=interactions)
    reload = verify_frontier_cold_reload(plan, observed)
    require(set(result["boundary_zones"].values()) == {"wall"} and not spec["sources"], "open_volume")
    rates = {m: dict(storage_rate=result["fluxes"]["phase-mass:"+m]["storage"], net_outflow=0., source=0.)
             for m in names}
    evidence = dict(phase_mass=dict(window=[trace[0]["time_s"], trace[-1]["time_s"]], data=rates))
    balance = audit_frontier_conservation(plan, evidence, {"phase_mass": Tolerance(1e-6, 0., 1e-9)})
    frontier = dict(scope="live", reload=reload, observed=observed, evidence=evidence, conservation=balance,
                    thermal_storage=Verdict.NOT_APPLICABLE.value, flux_basis="closed impermeable walls")
    atomic_write_json(project/"frontier.json", frontier)
    require(reload["verdict"] == MECHANICAL_MAX_VERDICT and balance["overall_verdict"] == MECHANICAL_MAX_VERDICT,
            "vof_frontier_unverified")
    atomic_write_json(project/"verified.json", dict(report, frontier=frontier, figure=figure))


def verify_rotation(project, output=None):
    output = output or project
    report = read(project/"sliding.json")
    result = report["result"]
    spec = read(project/"runs/rotate/input/spec-snapshot.json")["spec"]
    stage, = spec["execution"]["stages"]
    actual, = result["stages"]
    cold = result["reload_receipt"]
    require(report["exit"]["exited"] is True and not report["residual_processes"]
            and result["simulated"] is False and cold["prior_exited"] is True
            and cold["reloaded"] is True and cold["finite_ok"] is True
            and stage["steps"] == actual["steps"] > 0 and math.isclose(
                actual["flow_time_s"], stage["time_step_s"]*stage["steps"], rel_tol=1e-7),
            "transient_unverified")
    motion = spec["topology"]["regions"]["rotor"]["motion"]
    prefix = 'setup.cell_zone_conditions.fluid.["rotor"].mesh_motion.'
    for settings in (result["methods"]["tier1_readback"], cold["tier1_readback"]):
        require(settings[prefix+"enable"] is True and settings[prefix+"mgrid_omega.value"]
                == motion["angular_speed_rad_s"], "motion_drift")
    case, = (project/"runs").rglob("final.cas.h5")
    data = case.with_name("final.dat.h5")
    require(sha256_file(case) == result["cas_sha256"] and sha256_file(data) == result["dat_sha256"],
            "cff_drift")
    frontier = sliding_balance(case, spec, result)
    atomic_write_json(output/"frontier.json", frontier)
    figure = render_sections(output, case, data, ["rotor", "stator"], "rotate")
    atomic_write_json(output/"verified.json", dict(report, figure=figure, frontier=frontier))
    require(frontier["conservation"]["overall_verdict"] == MECHANICAL_MAX_VERDICT, "ale_unverified")
    require(frontier["reload"]["verdict"] == MECHANICAL_MAX_VERDICT, "plugin_readback_incomplete")


def cold_model_flags(text, state, materials, phases):
    """Map explicit SP0 readbacks to the plugin registry's inactive-path sentinel."""
    import re

    flags = {}
    for key, paths in (
        ("sg-dpm?", ("models.dpm", "coupling.dpm")),
        ("sg-mphase?", ("models.multiphase",)),
        ("rp-spe?", ("models.species",)),
        ("rp-react?", ("models.chemkin",)),
        ("rp-spe-surf?", ("models.surface_reactions",)),
    ):
        matches = re.findall(r"\(" + re.escape(key) + r"\s+\.\s+([^()\s]+)\)", text)
        if matches in (["#t"], ["#f"]):
            active = matches == ["#t"]
            if key == "sg-mphase?" and phases != 1:
                active = True
            if key == "rp-spe?" and state.get("setup.models.species.model.option") != "off":
                continue
            flags.update(dict.fromkeys(paths, active))
    if state.get("setup.models.viscous.model") == "laminar":
        flags["models.turbulence"] = False
    for prop, key in (("viscosity", "materials.viscosity"), ("density", "materials.eos")):
        if materials and all(state.get(f'setup.materials.fluid.["{m}"].{prop}.option') == "constant"
                             for m in materials):
            flags[key] = False
    return flags


def sliding_balance(case, spec, result):
    """Constant-speed rigid rotation. Integrate w.n on the actual moving boundary."""
    import h5py
    import numpy as np
    from omp_platform.physics import compile_frontier_physics, verify_frontier_cold_reload
    from omp_platform.post.connectivity import face_topology, nci_zones, zone_table
    from omp_platform.post.frontier_conservation import Tolerance, audit_frontier_conservation

    cold = result["reload_receipt"]
    state = cold["tier1_readback"]
    prefix = 'setup.cell_zone_conditions.fluid.["rotor"].mesh_motion.'
    axis, origin = [np.asarray([v["value"] for v in state[prefix+"moving_mesh_axis_"+key]])
                    for key in ("direction", "origin")]
    omega = state[prefix+"mgrid_omega.value"] * axis / np.linalg.norm(axis)
    with h5py.File(case, "r") as stream:
        mesh = stream["meshes/1"]
        cells = zone_table(mesh, "cells", ("id", "minId", "maxId"))
        points, faces, spans, owners, others = face_topology(mesh)
        joint, = nci_zones(mesh, spans)
        zones = zone_table(mesh, "faces", ("id", "zoneType", "c0"))
    rotor = cells["rotor"]
    indices = np.flatnonzero((owners >= rotor["minId"]-1) & (owners < rotor["maxId"]) & (others < 0))
    require(indices.size and all(len(faces[i]) == 3 for i in indices), "expected_triangle_boundary")
    triangles = points[np.asarray([faces[i] for i in indices])]
    a, b, c = triangles.transpose(1, 0, 2)
    # CFF primary face normals point into their owner.
    areas = -.5*np.cross(b-a, c-a)
    require(np.linalg.norm(areas.sum(axis=0)) < 1e-10, "open_rotor")
    swept = float(np.sum(np.cross(omega, triangles.mean(axis=1)-origin)*areas))
    sides = spec["topology"]["interfaces"]["joint"]["zones"]
    require(joint.startswith("joint:") and all(zones[k]["zoneType"] == 24 and zones[k]["c0"] == cells[r]["id"]
                for k, r in zip(sides, ("rotor", "stator"), strict=True)), "unverified_pair")
    context = dict(materials=list(spec["materials"]), regions=list(spec["topology"]["regions"]),
                   boundaries=dict(joint="interface"), solver=spec["physics"]["flow"]["solver"],
                   time_mode="transient", thermal=False, dimension=3)
    motion = dict(model="sliding", region="rotor", interface="joint")
    plan = compile_frontier_physics(context, {"motion": motion}, capabilities={"motion", "sliding"})
    observed = {"materials.names": sorted({state[f'setup.cell_zone_conditions.fluid.["{name}"].general.material']
                                            for name in cells}),
                "flow": dict(regions=list(cells), boundaries=dict(joint="interface"),
                             solver=state["setup.general.solver.type"], dimension=cold["pair"]["dimension"],
                             thermal=state["setup.models.energy.enabled"],
                             time_mode="transient" if state["setup.general.solver.time"].startswith("unsteady")
                             else "steady"),
                "models.motion": (dict(model="sliding", region="rotor", interface=joint.split(":")[0])
                                  if state[prefix+"enable"] and np.linalg.norm(omega) > 0 else False)}
    reopened, = case.parents[2].rglob("reopened.cas.h5")
    with h5py.File(reopened, "r") as stream:
        text = stream["settings/Rampant Variables"].asstr()[0]
        observed.update(cold_model_flags(text, state, observed["materials.names"], cold["pair"]["phase_count"]))
    reload_check = verify_frontier_cold_reload(plan, observed)
    trace = result["stages"][0]["sliding_inventory"]
    window = [trace[0]["time_s"], trace[-1]["time_s"]]
    elapsed = window[1]-window[0]
    stage, = spec["execution"]["stages"]
    require(len(trace) == stage["steps"]+1 and math.isclose(elapsed, stage["time_step_s"]*stage["steps"])
            and elapsed > 0 and not spec["sources"], "unexpected_source_or_window")
    transport = []
    for prev, row in zip(trace, trace[1:]):
        dt = row["time_s"]-prev["time_s"]
        require(dt > 0 and set(row["mass"]["fluxes"]) == {"supply", "exit"}, "missing_flux")
        transport.append(-dt*math.fsum(row["mass"]["fluxes"].values()))
    evidence = {}
    for field, clause in (("mass_kg", "ale_storage"), ("volume_m3", "geometric_conservation")):
        if all(field in row["inventory"] for row in trace):
            rate = (trace[-1]["inventory"][field]-trace[0]["inventory"][field])/elapsed
            data = (dict(storage_rate=rate, ale_net_outflow=math.fsum(transport)/elapsed, source=0.)
                    if field == "mass_kg" else dict(volume_rate=rate, swept_volume_flux=swept))
            evidence[clause] = dict(window=window, data=data)
    tolerances = dict(ale_storage=Tolerance(1e-8, 1e-6, 1e-9), geometric_conservation=Tolerance(1e-12, 1e-7, 1e-12))
    return dict(scope="live", reload=reload_check, observed=observed, evidence=evidence,
                reopened_case_sha256=sha256_file(reopened),
                flux_quadrature="right endpoint, outward positive", swept_volume_flux=swept,
                conservation=audit_frontier_conservation(plan, evidence, tolerances))


def offline(root):
    rows = frontier_contracts()
    atomic_write_json(root/"F3.json", rows)
    for key, case in rows.items():
        expected = Verdict.NOT_APPLICABLE if key in {"non-newtonian", "real-gas"} else MECHANICAL_MAX_VERDICT
        require(case["reload"]["verdict"] == MECHANICAL_MAX_VERDICT and case["drift"]["verdict"] == Verdict.FAIL
                and case["conservation"]["overall_verdict"] == expected, "offline_frontier_contract")
    autonomy(root)


def reuse_signed(root, source, digest):
    """Verify and reuse the signed STEP, preserving the original promotion receipt."""
    from omp_platform.project.manager import init_project

    draft = read(source/"draft.json")
    project = project_dir(source)
    receipt = read(source/"promotion.json")
    entry = receipt["entry"]
    check = resolve_confined_path(entry["dimension_check_rel_path"], [project], must_exist=True)
    signed = read(check)
    step = resolve_confined_path(entry["rel_path"], [project], must_exist=True)
    require(receipt["verdict"] == signed["verdict"] == MECHANICAL_MAX_VERDICT
            and sha256_file(check) == entry["dimension_check_sha256"]
            and sha256_file(step) == digest == entry["sha256"] == draft["sha256"] == signed["draft_sha256"]
            and signed["human_signoff"] == dict(approved=True, reviewer=entry["human_reviewer"])
            and signed["plan_digest"] == domain(draft["parameters"]).plan_digest, "invalid_prior_approval")
    init_project(root, project.name)
    dest = root/project.name/"work/geometry"
    for name in ("dimensions.svg", "measured.json", "check.json"):
        shutil.copyfile(check.parent/name, dest/name)
    shutil.copyfile(step, resolve_confined_path(draft["file"], [dest]))
    atomic_write_json(root/"draft.json", draft)
    atomic_write_json(root/"original-promotion.json", receipt)
    promote(root, digest, entry["human_reviewer"])


def full_run(config):
    motion = config["rotation"]
    require(all(math.isfinite(v) and v > 0 for v in (config["speed"], motion["radius"], motion["length"],
                                                     motion["size"])) and math.isfinite(motion["omega"])
            and motion["omega"] != 0, "invalid_run_parameters")
    root = Path(config["output"]).resolve()
    require(not root.is_relative_to(Path(__file__).resolve().parents[1])
            and not {"input", "inputs"}.intersection(p.lower() for p in root.parts)
            and not processes(), "unsafe_run_root")
    root.mkdir(parents=True)
    atomic_write_json(root/"configuration.json", config)
    print(root, flush=True)
    reuse_signed(root, Path(config["signed_root"]).resolve(), config["approved_sha256"])
    compose(root, config["speed"])
    cli(root, "doctor", "doctor", "--check-license", "--json")
    solve(root, root/"live", root/"doctor.json")
    postprocess(root, root/"live")
    udf(root/"udf")
    offline(root)
    frontier_mesh(root)
    frontier_graphs(root, ("vof",), surface_tension=config.get("surface_tension"))
    live_transient(root, root/"vof", "vof")
    sliding_graph(root/"sliding", **config["rotation"])
    live_transient(root, root/"sliding", "rotate")
    f1 = read(root/"live/verified.json")
    runs = [f1, read(root/"vof/verified.json"), read(root/"sliding/verified.json")]
    exits = {"doctor": f1["license"]["exited"], "profile": f1["profile_exit"]["exited"]}
    for name, report in zip(("flow", "vof", "sliding"), runs, strict=True):
        exits[name] = report["result"]["reload_receipt"]["prior_exited"]
        exits[name+"_cold"] = report["exit"]["exited"]
    sessions = dict(sessions=[dict(role=k, exited=v) for k, v in exits.items()],
                    residual_processes=processes(), temporary_python_files=len(list(root.rglob("*.py"))))
    atomic_write_json(root/"sessions.json", sessions)
    require(all(v is True for v in exits.values()) and not sessions["residual_processes"]
            and not sessions["temporary_python_files"], "unverified_exit")
    atomic_write_json(root/"D4.json", dict(F1=f1, F2=read(root/"udf/F2.json"),
                      F3=dict(vof=runs[1], sliding=runs[2], contracts=read(root/"F3.json"),
                              dpm=dict(live_solve=False, scope="offline_contract")),
                      F4=read(root/"F4.json"), sessions=sessions))
    return 0


def main(argv=None):
    if not (sys.argv[1:] if argv is None else argv) and os.getenv("OMP_D4_CONFIG"):
        return full_run(read(Path(os.environ["OMP_D4_CONFIG"])))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="External evidence directory. Start with prepare.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare").add_argument("parameters", type=Path, help="Square obstacle dimensions JSON")
    signed = commands.add_parser("freeze")
    signed.add_argument("--approved-sha256", required=True)
    signed.add_argument("--reviewer", required=True)
    signed.add_argument("--speed", type=float, required=True, help="Inlet velocity in m/s")
    commands.add_parser("solve", help="Live F1. Requires doctor --check-license --json in root/doctor.json")
    commands.add_parser("udf", help="F2. Compile and attest, never load.")
    commands.add_parser("offline", help="F3 contracts and F4. Requires freeze.")
    commands.add_parser("vof").add_argument("--surface-tension", type=float)
    commands.add_parser("admission", help="F3 VOF and DPM real mesh load and preview only.")
    rotating = commands.add_parser("rotate", help="F3 sliding transient. SI units.")
    for name in ("radius", "length", "omega", "size"):
        rotating.add_argument("--"+name, type=float, required=True)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    require(not root.is_relative_to(Path(__file__).resolve().parents[1])
            and not {"inputs", "input"}.intersection(p.lower() for p in root.parts), "protected_path")
    if args.action == "prepare":
        root.mkdir(parents=True, exist_ok=True)
        require(not (root/"draft.json").exists(), "existing_draft")
        print(prepare(root, read(args.parameters)))
    elif args.action == "freeze":
        require(math.isfinite(args.speed) and args.speed > 0, "speed")
        promote(root, args.approved_sha256, args.reviewer)
        compose(root, args.speed)
    elif args.action == "solve":
        solve(root, root/"live", root/"doctor.json")
        postprocess(root, root/"live")
    elif args.action == "udf":
        udf(root/"udf")
    elif args.action == "offline":
        offline(root)
    elif args.action == "vof":
        frontier_mesh(root)
        frontier_graphs(root, ("vof",), surface_tension=args.surface_tension)
        live_transient(root, root/"vof", "vof")
    elif args.action == "admission":
        frontier_mesh(root)
        frontier_graphs(root)
        result = admission(root)
        return int(any("preview_error" in result[key] for key in ("vof", "dpm")))
    elif args.action == "rotate":
        require(all(math.isfinite(v) and v > 0 for v in (args.radius, args.length, args.size))
                and math.isfinite(args.omega) and args.omega != 0, "invalid_motion")
        sliding_graph(root/"sliding", args.radius, args.length, args.omega, args.size)
        live_transient(root, root/"sliding", "rotate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
