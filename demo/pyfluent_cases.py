"""Core builder, official input downloader, and MCP governance harness for the PyFluent demos.

Category 1 (`basic-flow-heat-mixing`): 6 official Ansys PyFluent examples migrated 1:1 onto OMP Fluent.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from itertools import product
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import h5py

from omp_platform.post.cff_pair import species_order, validate_pair
from omp_platform.security import resolve_confined_path
from omp_platform.tx.case_spec_ir import is_finite_number
from omp_platform.project import check_project, init_project, register_input_file
from omp_platform.store import RunStore, sha256_file
from omp_platform.spec_identity import identity_fields
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.server import OmpMcpServer, build_mcp_app

DEMO_ROOT = Path(__file__).resolve().parent
REPO_ROOT = DEMO_ROOT.parent
CATEGORY_SLUG = "basic-flow-heat-mixing"
CATEGORY_TITLE_ZH = "基础流场、传热与混合"
CATEGORY_ROOT = DEMO_ROOT / CATEGORY_SLUG
LIVE_RUN_ROOT = DEMO_ROOT / ".runs" / "pyfluent-live"
OFFLINE_RUN_ROOT = DEMO_ROOT / ".runs" / "pyfluent-demos"
DOWNLOAD_CACHE_ROOT = DEMO_ROOT / ".runs" / "pyfluent-downloads"


@dataclass(frozen=True)
class PyFluentCaseMeta:
    case_id: str
    category: str
    title: str
    upstream_slug: str
    official_url: str
    download_directory: str
    download_filename_windows: str
    download_filename_other: str
    spec_version: int
    expected_route: str
    has_mesh_spec: bool
    summary: str


PYFLUENT_CASES: dict[str, PyFluentCaseMeta] = {
    "01-mixing-elbow": PyFluentCaseMeta(
        case_id="01-mixing-elbow",
        category=CATEGORY_SLUG,
        title="Mixing Elbow Turbulent Heat Transfer (Settings API)",
        upstream_slug="mixing_elbow_settings_api",
        official_url="https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/mixing_elbow_settings_api.html",
        download_directory="pyfluent/mixing_elbow",
        download_filename_windows="mixing_elbow.msh.h5",
        download_filename_other="mixing_elbow.msh.h5",
        spec_version=2,
        expected_route="solve",
        has_mesh_spec=False,
        summary="3D steady turbulent water mixing with energy equation, cold/hot inlets, symmetry plane, and mass/energy flux audit.",
    ),
    "02-conjugate-heat-transfer": PyFluentCaseMeta(
        case_id="02-conjugate-heat-transfer",
        category=CATEGORY_SLUG,
        title="Louvered Fin-Tube Conjugate Heat Transfer (CHT)",
        upstream_slug="conjugate_heat_transfer",
        official_url="https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/conjugate_heat_transfer.html",
        download_directory="pyfluent/examples/CHT",
        download_filename_windows="cht_fin_htc_new.scdoc",
        download_filename_other="cht_fin_htc_new.scdoc.pmdb",
        spec_version=3,
        expected_route="regional_solve",
        has_mesh_spec=True,
        summary="1:1 official 14-region air/aluminum/copper louvered fin-tube CHT with 9 translational periodic pairs (L2->L3).",
    ),
    "03-parametric-static-mixer": PyFluentCaseMeta(
        case_id="03-parametric-static-mixer",
        category=CATEGORY_SLUG,
        title="Parametric Static Mixer Study Workflow",
        upstream_slug="parametric_static_mixer_1",
        official_url="https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/parametric_static_mixer_1.html",
        download_directory="pyfluent/static_mixer",
        download_filename_windows="Static_Mixer_main.cas.h5",
        download_filename_other="Static_Mixer_main.cas.h5",
        spec_version=2,
        expected_route="solve",
        has_mesh_spec=False,
        summary="3D static mixer explicit DP matrix (Base DP / DP1) and constrained Sobol sampling with zero-write budget preview.",
    ),
    "04-species-transport": PyFluentCaseMeta(
        case_id="04-species-transport",
        category=CATEGORY_SLUG,
        title="Species Transport & 2D Axisymmetric Methane-Air Combustion",
        upstream_slug="species_transport",
        official_url="https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/species_transport.html",
        download_directory="pyfluent/tutorials/species_transport",
        download_filename_windows="gascomb.msh.gz",
        download_filename_other="gascomb.msh.gz",
        spec_version=2,
        expected_route="solve",
        has_mesh_spec=False,
        summary="1:1 official gascomb.msh.gz 2D axisymmetric eddy-dissipation methane-air combustion with mm->m scaling and axis conversion.",
    ),
    "05-catalytic-converter": PyFluentCaseMeta(
        case_id="05-catalytic-converter",
        category=CATEGORY_SLUG,
        title="Catalytic Converter Dual-Substrate Porous Media Flow",
        upstream_slug="catalytic_converter_workflow",
        official_url="https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/catalytic_converter_workflow.html",
        download_directory="pyfluent/catalytic_converter",
        download_filename_windows="catalytic_converter.dsco",
        download_filename_other="catalytic_converter.dsco.pmdb",
        spec_version=3,
        expected_route="regional_solve",
        has_mesh_spec=True,
        summary="1:1 official catalytic_converter.dsco L2 Watertight (16 dead solids) -> L3 5-zone chained fluid-continuity porous solve.",
    ),
    "06-exhaust-system-ftm": PyFluentCaseMeta(
        case_id="06-exhaust-system-ftm",
        category=CATEGORY_SLUG,
        title="Exhaust Manifold Fault-Tolerant Meshing & SST k-omega Flow",
        upstream_slug="exhaust_system_settings_api",
        official_url="https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/exhaust_system_settings_api.html",
        download_directory="pyfluent/exhaust_system",
        download_filename_windows="exhaust_system.fmd",
        download_filename_other="exhaust_system.fmd",
        spec_version=2,
        expected_route="mesh_then_solve",
        has_mesh_spec=False,
        summary="1:1 official exhaust_system.fmd L2 declarative Fault-Tolerant Meshing -> L3 3-inlet isothermal SST k-omega solve.",
    ),
}

AERO_CATEGORY = "aero-compressible-transient"
AERO_INPUTS = {
    "07-ahmed-body": ("mesh_spec.json", "spec.json"),
    "08-external-compressible-flow": (
        "spec.json", "spec_dbns_sa_fmg.json", "mesh_spec.json", "spec_wing.json", "spec_wing_resume.json",
        "mesh_12l.json", "spec_12l.json", "spec_12l_resume.json",
    ),
    "09-transient-compressible-nozzle": (
        "mesh_spec.json", "spec.json", "spec_extended.json", "spec_steady.json", "spec_coupled.json",
    ),
}

CASE_ORDER: tuple[str, ...] = tuple(PYFLUENT_CASES.keys())
CASE_REL_PATHS: tuple[str, ...] = tuple(f"demo/{CATEGORY_SLUG}/{cid}" for cid in CASE_ORDER)

# Natural engineering queries mapped to the 5 workflow stages for MCP memory recall verification.
MEMORY_MODULES = (
    ("A", "exhaust", "mesh", "选网格，控制近壁分辨率"),
    ("B", "exhaust", "post", "比较皮托管与多声道超声波的测量误差，按等面积布点"),
    ("C", "species", "solve", "比较注入方案的混合程度"),
    ("D", "species", "post", "考察施密特数和浓度加权对取样误差的影响"),
    ("E", "species", "deliver", "无实测时的可信度、论文图平滑与同色标"),
)

MEMORY_PARAPHRASES = (
    ("exhaust", "L2", "贴着管壁的第一排格子应该多高", "yplus-wall-treatment"),
    ("exhaust", "L2", "小格子歪得厉害，能不能用", "mesh-quality-standards"),
    ("exhaust", "L3", "越算数值跳得越厉害", "divergence-recovery-matrix"),
    ("exhaust", "L4", "沿圆截面在哪里插探头", "equal-area-traverse-method"),
    ("exhaust", "L4", "沿多条声束如何合成读数", "ultrasonic-quadrature-weights"),
    ("species", "L4", "下游不同位置的标记气体是否混匀", "tracer-gas-dilution-method"),
    ("species", "L5", "怎样让几张图的颜色深浅能直接比较", "postprocessing-averaging"),
    ("species", "L3", "iteration blew up", "divergence-recovery-matrix"),
)


def case_dir(case_id: str) -> Path:
    if case_id in AERO_INPUTS:
        return CATEGORY_ROOT.parent / AERO_CATEGORY / case_id
    if case_id not in PYFLUENT_CASES:
        raise ValueError(f"Unknown PyFluent demo case_id: {case_id!r}")
    return CATEGORY_ROOT / case_id


def load_case_spec(case_id: str, *, spec_filename: str = "spec.json") -> dict[str, Any]:
    path = resolve_confined_path(spec_filename, [case_dir(case_id)], must_exist=True)
    return json.loads(path.read_bytes())


def graph_variants(case_id: str, filename: str = "spec.json"):
    """Use only the two design points published with the official benchmark."""
    spec = load_case_spec(case_id, spec_filename=filename)
    if spec["source"]["sha256"] != "0" * 64:
        raise ValueError("public input must be unbound")
    folder = case_dir(case_id)
    if not (folder / "study_plan.json").exists():
        yield "default", spec
        return
    plan = load_case_spec(case_id, spec_filename="study_plan.json")
    points = {p["name"]: p for p in plan["points"]}
    reference = load_case_spec(case_id, spec_filename="reference.json")
    for name in reference["official_benchmark"]["design_points"]:
        variant = deepcopy(spec)
        for key, var in plan["variables"].items():
            value = points[name]["values"][key]
            if not var["minimum"] <= value <= var["maximum"]:
                raise ValueError("design point outside study bounds")
            variant["boundaries"][var["role"]]["values"][var["field"]] = value
        yield name, variant


def compile_demo_graph(case_id, raw, *, source_path=None):
    """Compile public inventory offline. Re-discover default walls from live CFF."""
    from omp_platform.ir import compile_case_graph
    from pyfluent_mcp_compat.fluent242.adapter import inventory

    zones = inventory(dict(raw, expanded_boundaries=raw["boundaries"], topology={
        "interfaces": {}, "periodic_pairs": {}, **raw["topology"]}))
    if raw.get("boundary_defaults"):
        if source_path is None:
            walls = load_case_spec(case_id, spec_filename="wall_zones.json")["wall"]
            if not walls or len(set(walls)) != len(walls) or set(walls) & zones.keys():
                raise ValueError("ambiguous default wall inventory")
        else:
            from omp_platform.post.connectivity import zone_table
            with h5py.File(source_path, "r") as case:
                faces = zone_table(case["meshes/1"], "faces", ("id", "zoneType", "shadowZoneId"))
            walls = [name for name, row in faces.items() if row["zoneType"] == 3 and not row["shadowZoneId"]]
        for name in walls:
            zones.setdefault(name, "wall")
    return compile_case_graph(raw, discovered_zones=zones)


def _block(axes, active, classify, interior, node_offset, cell_offset):
    dim = len(axes)
    cells = {pos: i for i, pos in enumerate(active, cell_offset + 1)}
    nodes, faces = {}, defaultdict(list)
    for pos, c0 in cells.items():
        for axis, sign in product(range(dim), (-1, 1)):
            adjacent = list(pos)
            adjacent[axis] += sign
            c1 = cells.get(tuple(adjacent), 0)
            if c1 and c1 < c0:
                continue
            name = interior if c1 else classify(pos, axis, sign)
            corners = [(0,), (1,)] if dim == 2 else [(0, 0), (1, 0), (1, 1), (0, 1)]
            if (dim == 3 and sign > 0) or (dim == 2 and (axis == 0) == (sign < 0)):
                corners.reverse()
            ids = []
            for offset in corners:
                node = list(pos)
                node[axis] += int(sign > 0)
                for i, bit in enumerate(offset, 1):
                    node[(axis + i) % dim] += bit
                ids.append(nodes.setdefault(tuple(node), node_offset + len(nodes) + 1))
            faces[name].append((*ids, c0, c1))
    return nodes, faces, len(cells)


def write_cartesian_mesh(path: Path, blocks, zones: dict[str, str]) -> int:
    """Write a closed-shell Fluent ASCII mesh from one or more Cartesian blocks."""
    dim = len(blocks[0][2])
    points, faces, regions, kinds = [], {}, [], {}
    count = 0
    for name, kind, axes, active, classify in blocks:
        if len(axes) != dim or kind not in ("fluid", "solid"):
            raise ValueError("Invalid Cartesian block definition")
        interior = "interior" if len(blocks) == 1 else f"inside-{name}"
        nodes, rows, size = _block(axes, active, classify, interior, len(points), count)
        if not size or rows.keys() & faces.keys() or interior in zones:
            raise ValueError(f"Empty block or duplicate face label in {name}")
        points.extend(tuple(axis[i] for axis, i in zip(axes, node, strict=True)) for node in nodes)
        regions.append((name, kind, count + 1, count + size))
        count += size
        if interior in rows:
            kinds[interior] = "interior"
        faces.update(rows)
    kinds.update(zones)
    if kinds.keys() != faces.keys() or len(kinds) + len(regions) != len(set(kinds).union(r[0] for r in regions)):
        raise ValueError("Missing, duplicate, or undeclared mesh zone")
    codes = {"interior": 2, "velocity-inlet": 10, "pressure-outlet": 5, "wall": 3, "symmetry": 7}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="ascii", newline="\n") as out:
        print(f"(2 {dim})\n(10 (0 1 {len(points):x} 0 {dim}))\n(12 (0 1 {count:x} 0 0))", file=out)
        print(f"(13 (0 1 {sum(map(len, faces.values())):x} 0 0))\n(10 (1 1 {len(points):x} 1 {dim}) (", file=out)
        for point in points:
            print(*(f"{v:.12g}" for v in point), file=out)
        print("))", file=out)
        labels = []
        for zid, (name, kind, first, last) in enumerate(regions, 16):
            code = 1 if kind == "fluid" else 17
            print(f"(12 ({zid:x} {first:x} {last:x} {code:x} {dim + 1}))", file=out)
            labels.append(f"(45 ({zid} {kind} {name})())")
        start = 1
        for zid, (name, kind) in enumerate(kinds.items(), 16 + len(regions)):
            end = start + len(faces[name]) - 1
            if end < start:
                raise ValueError(f"Empty mesh zone {name}")
            print(f"(13 ({zid:x} {start:x} {end:x} {codes[kind]:x} {2 if dim == 2 else 4}) (", file=out)
            for face in faces[name]:
                print(*(format(v, "x") for v in face), file=out)
            print("))", file=out)
            labels.append(f"(45 ({zid} {kind} {name})())")
            start = end + 1
        print(*labels, sep="\n", file=out)
    return count


def _single_fluid_mesh(path: Path, spec: dict[str, Any]) -> int:
    """Build a minimal 3D closed-shell mesh matching every boundary zone in a v2 spec."""
    region_zone = next(iter(spec["regions"]))
    boundaries = spec["boundaries"]
    inlets = [bc["zone"] for bc in boundaries.values() if bc["kind"] in ("velocity-inlet", "mass-flow-inlet")]
    outlet = next(bc["zone"] for bc in boundaries.values() if bc["kind"] == "pressure-outlet")
    symmetry = next((bc["zone"] for bc in boundaries.values() if bc["kind"] == "symmetry"), None)
    walls = [bc["zone"] for bc in boundaries.values() if bc["kind"] == "wall"]
    nx = max(4, len(inlets) + 2, len(walls))
    ny = max(2, len(walls))
    nz = max(2, len(inlets))
    axes = (
        tuple(i * 0.05 for i in range(nx + 1)),
        tuple(j * 0.02 for j in range(ny + 1)),
        tuple(k * 0.02 for k in range(nz + 1)),
    )
    active = list(product(range(nx), range(ny), range(nz)))

    def classify(pos, axis, sign):
        i, j, k = pos
        if axis == 0 and sign < 0:
            return inlets[min(k, len(inlets) - 1)]
        if axis == 0 and sign > 0:
            return outlet
        if axis == 2 and sign < 0 and symmetry is not None:
            return symmetry
        if axis == 1 and sign > 0:
            return walls[min(i, len(walls) - 1)]
        return walls[0]

    zones = {bc["zone"]: bc["kind"] for bc in boundaries.values()}
    return write_cartesian_mesh(path, [(region_zone, "fluid", axes, active, classify)], zones)


def _apply_variant(spec: dict[str, Any]) -> dict[str, Any]:
    """Produce a renamed-zone variant to verify specs never rely on hardcoded zone strings."""
    out = deepcopy(spec)
    if out["schema_version"] == 2:
        old_region = next(iter(out["regions"]))
        mat_key = out["regions"].pop(old_region)
        out["regions"][f"var-{old_region}"] = mat_key
        for bc in out["boundaries"].values():
            bc["zone"] = f"var-{bc['zone']}"
    else:
        for region in out["regions"].values():
            region["zone"] = f"var-{region['zone']}"
        for bc in out["boundaries"].values():
            bc["zone"] = f"var-{bc['zone']}"
        for iface in out.get("interfaces", {}).values():
            iface["zone"] = f"var-{iface['zone']}"
            if iface.get("shadow_zone"):
                iface["shadow_zone"] = f"var-{iface['shadow_zone']}"
    return out


def download_official_input(case_id: str, save_dir: Path | None = None) -> dict[str, Any]:
    """Download the official upstream PyFluent geometry/mesh/case via ansys.fluent.core.examples."""
    meta = PYFLUENT_CASES[case_id]
    target = (save_dir or (DOWNLOAD_CACHE_ROOT / case_id)).resolve()
    target.mkdir(parents=True, exist_ok=True)
    filename = meta.download_filename_windows if platform.system() == "Windows" else meta.download_filename_other
    try:
        from ansys.fluent.core import examples  # type: ignore[import-not-found]
    except Exception as exc:
        return {
            "status": "unavailable",
            "case_id": case_id,
            "reason": f"ansys-fluent-core not importable: {exc}",
            "expected_file": filename,
            "official_directory": meta.download_directory,
        }
    try:
        downloaded = examples.download_file(filename, meta.download_directory, save_path=str(target))
        p = Path(downloaded).resolve()
        return {
            "status": "ok",
            "case_id": case_id,
            "file_path": str(p),
            "sha256": sha256_file(p),
            "size_bytes": p.stat().st_size,
        }
    except Exception as exc:
        return {
            "status": "unavailable",
            "case_id": case_id,
            "reason": f"download_file failed: {exc}",
            "expected_file": filename,
            "official_directory": meta.download_directory,
        }


def prepare_case_project(
    root: Path,
    case_id: str,
    *,
    variant: bool = False,
    slug: str | None = None,
    official_file: Path | None = None,
    prompt_text: str | None = None,
    spec_filename: str = "legacy_spec.json",
) -> Path:
    """Prepare a legacy MCP project for compatibility checks and L2 workflows.

    The v4 solve path binds registered inputs through regress_v5_demos.py.
    """
    spec = load_case_spec(case_id, spec_filename=spec_filename)
    if variant:
        spec = _apply_variant(spec)
    project_slug = slug or (f"{spec['project_slug']}-var" if variant else spec["project_slug"])
    project = Path(init_project(root, project_slug)["project_dir"])
    spec["project_slug"] = project_slug

    prompt_src = case_dir(case_id) / "prompt.md"
    if prompt_text is not None:
        tmp_prompt = root / f"{project_slug}-prompt.md"
        tmp_prompt.write_text(prompt_text, encoding="utf-8")
        register_input_file(project, tmp_prompt, category="prompts", target_name="prompt.md")
    elif prompt_src.is_file():
        register_input_file(project, prompt_src, category="prompts", target_name="prompt.md")

    ref_src = case_dir(case_id) / "reference.json"
    if ref_src.is_file():
        register_input_file(project, ref_src, category="reference", target_name="official_reference.json")

    if official_file is not None and official_file.is_file():
        registered = register_input_file(project, official_file, category="geometry")
        spec["source"]["rel_path"] = registered["rel_path"]
        spec["source"]["sha256"] = registered["sha256"]
        lower = official_file.name.lower()
        if lower.endswith(".cas.h5"):
            spec["source"]["kind"] = "case"
        elif lower.endswith((".msh", ".msh.gz", ".msh.h5")):
            spec["source"]["kind"] = "mesh"
        elif lower.endswith((".fmd", ".scdoc", ".dsco", ".step", ".stp", ".pmdb")):
            spec["source"]["kind"] = "cad"
        if lower.endswith(".h5"):
            with h5py.File(official_file, "r") as hf:
                if "meshes/1" in hf and "cellCount" in hf["meshes/1"].attrs:
                    spec["source"]["cell_count"] = int(hf["meshes/1"].attrs["cellCount"][0])
    else:
        src_name = Path(spec["source"]["rel_path"]).name
        src_path = root / f"{project_slug}-{src_name}"
        if case_id in ("01-mixing-elbow", "03-parametric-static-mixer") and spec_filename == "legacy_spec.json":
            cells = _single_fluid_mesh(src_path, spec)
            registered = register_input_file(project, src_path, category="geometry", target_name=src_name)
            spec["source"]["cell_count"] = cells
        else:
            # Zero-license offline governance stub preserving the 1:1 official source kind & filename
            src_path.write_bytes(f"omp-offline-stub:{case_id}:{src_name}\n".encode("ascii"))
            registered = register_input_file(project, src_path, category="geometry", target_name=src_name)
        spec["source"]["rel_path"] = registered["rel_path"]
        spec["source"]["sha256"] = registered["sha256"]

    (project / "project.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return project


def _mcp_ok(server: OmpMcpServer, tool: str, **args: Any) -> dict[str, Any]:
    out = server.call_tool(tool, args)
    if out.get("status") != "ok":
        raise ValueError(f"{tool} failed: {out}")
    return out


def prepare_live_run(
    project: Path,
    *,
    decision: str = "Official PyFluent demo run",
    run_prefix: str = "pyfluent-",
    backend_mode: str = "auto",
) -> dict[str, Any]:
    """Freeze and preview only; the execution CLI handles task admission."""
    project = project.resolve(strict=True)
    checked = check_project(project)
    server = OmpMcpServer(backend_mode=backend_mode, allowed_roots=[project])
    run_dir = project / "runs" / f"{run_prefix}{uuid4().hex[:12]}"
    args = {"run_dir": str(run_dir)}
    created = _mcp_ok(server, "create_run", **args, decision=decision)
    raw = json.loads((project / "project.json").read_text(encoding="utf-8"))
    mesh_first = checked["route"] in ("mesh_only", "mesh_then_solve") or (
        checked["route"] == "regional_setup" and bool(raw.get("mesh"))
    )
    _mcp_ok(server, "set_workflow_phase", **args, layer="mesh" if mesh_first else "solve")
    patch = {"build_mesh": True} if mesh_first else {"solve_spec": True}
    preview = server.call_tool("cfd_transaction", {**args, "patch": patch, "dry_run": True})
    if preview.get("status") != "preview":
        raise ValueError(f"Dry-run preview failed for {project.name}: {preview}")
    _mcp_ok(server, "set_workflow_phase", **args, layer="frame")
    return {
        "run_dir": str(run_dir),
        "route": checked["route"],
        **identity_fields(checked),
        "preview_sha256": preview["preview_sha256"],
        "compiled_op_types": [op["op_type"] for op in preview["compiled_ops"]],
        "status": "prepared",
        "actions": created["required_actions"],
    }


def submission_context(run: Path) -> tuple[OmpMcpServer, dict[str, str]]:
    """Verify independent approval and clean pre-submission state before launching worker."""
    run = run.resolve(strict=True)
    if run.parent.name != "runs":
        raise ValueError(f"Require a prepared Run inside runs/: {run}")
    server = OmpMcpServer(backend_mode="auto", allowed_roots=[run.parent.parent])
    args = {"run_dir": str(run)}
    status = _mcp_ok(server, "run_status", **args)
    if status["solve_job"] or status["transactions"] or status["artifacts"]:
        raise ValueError(f"Run already started; prepare a fresh Run: {run}")
    grant = status["active_grant"]
    actions = check_project(run.parent.parent).get("required_actions") or ["solve"]
    if not grant or grant["scope"] == "read-only" or not set(actions) <= set(grant["allow_actions"]):
        raise ValueError(f"Execution scope blocks {' + '.join(actions)}: {run}")
    if "udf" in actions and grant.get("approval_method") not in {"autonomous", "oob-tty", "oob-hmac-token"}:
        raise ValueError("UDF requires autonomous or approved execution scope")
    return server, args


def submit_live_run(run: Path) -> dict[str, Any]:
    server, args = submission_context(run)
    _mcp_ok(server, "set_workflow_phase", **args, layer="solve")
    submitted = _mcp_ok(server, "solve_control", **args, action="submit")
    if submitted["job"]["state"] != "queued":
        raise ValueError(f"Run not queued: {submitted}")
    subprocess.run([sys.executable, "-m", "omp_fluent_mcp.worker", str(run)], check=True)
    return _mcp_ok(server, "flux_audit", **args, observed_metrics={})


def submit_live_batch(runs: list[Path]) -> list[dict[str, Any]]:
    resolved = [Path(r).resolve(strict=True) for r in runs]
    if not resolved or len(set(resolved)) != len(resolved):
        raise ValueError("Provide one or more distinct prepared Run paths")
    for run in resolved:
        submission_context(run)
    results = []
    for run in resolved:
        result = submit_live_run(run)
        results.append(result)
        if result.get("overall_verdict") != Verdict.EVIDENCE_COMPLETE.value:
            break
    return results


def _unknown(reason: str) -> dict[str, Any]:
    return {"verdict": Verdict.UNKNOWN.value, "reason": reason}


def _verify_balances(receipt: dict, species: bool) -> dict[str, Any]:
    mass = receipt.get("mass_balance")
    if not isinstance(mass, dict) or not mass:
        return _unknown("missing_mass_balance")
    if not all(is_finite_number(value) for value in mass.values()):
        return _unknown("invalid_mass_balance")
    total_in = math.fsum(value for value in mass.values() if value > 0)
    net_mass = math.fsum(mass.values())
    if total_in <= 0 or not any(value < 0 for value in mass.values()):
        return _unknown("invalid_mass_balance")

    if species:
        flux_keys = ("mf_air_inlet_kg_s", "mf_fuel_inlet_kg_s", "mf_outlet_kg_s")
        if not all(key in mass for key in flux_keys):
            return _unknown("missing_species_flux")
        air, fuel, outlet = (mass[key] for key in flux_keys)
        if air <= 0 or fuel <= 0 or outlet >= 0:
            return _unknown("invalid_species_flux")
        fractions = receipt.get("species_balance")
        keys = ("y_air_inlet", "y_fuel_inlet", "y_outlet_massavg")
        if not isinstance(fractions, dict) or not all(key in fractions for key in keys):
            return _unknown("missing_species_balance")
        if not all(is_finite_number(fractions[k]) and 0 <= fractions[k] <= 1 for k in keys):
            return _unknown("invalid_species_balance")
        y_air, y_fuel, observed = (fractions[k] for k in keys)
        expected = math.fsum((air * y_air, fuel * y_fuel)) / -outlet
        if not math.isfinite(expected):
            return _unknown("invalid_species_balance")

    if abs(net_mass) / total_in > 0.005:
        return {"verdict": Verdict.FAIL.value, "reason": "mass_balance_exceeded"}
    if species and abs(observed - expected) > 0.01:
        return {"verdict": Verdict.FAIL.value, "reason": "species_balance_mismatch",
                "expected_y_outlet": round(expected, 6), "observed_y_outlet": observed}
    return {"verdict": Verdict.EVIDENCE_COMPLETE.value, "reason": "verified"}


def _verify_archive(root: Path, case_id: str) -> dict[str, Any]:
    summary = resolve_confined_path(root / case_id / "summary.json", [root], must_exist=False)
    if not summary.is_file():
        return _unknown("missing_summary")
    receipt = json.loads(summary.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or receipt.get("case_id") != case_id:
        return _unknown("invalid_summary")
    artifacts = receipt.get("artifacts")
    if not isinstance(artifacts, dict):
        return _unknown("missing_artifact_refs")
    final = summary.parent / "solve" / "final"
    paths = {}
    for kind in ("cas", "dat"):
        name = artifacts.get(kind + "_h5")
        if not isinstance(name, str) or not name or Path(name).name != name:
            return _unknown("missing_artifact_refs")
        path = resolve_confined_path(final / name, [root], must_exist=False)
        if path.parent != final or not path.is_file():
            return _unknown("missing_cff_files")
        digest = artifacts.get(kind + "_sha256")
        if not isinstance(digest, str) or not digest:
            return _unknown("missing_artifact_hash")
        if digest != sha256_file(path):
            return {"verdict": Verdict.FAIL.value, "reason": kind + "_hash_mismatch"}
        paths[kind] = path

    species = case_id == "04-species-transport"
    contract = {}
    if species:
        mixture = receipt.get("mixture", "mixture-template")
        with h5py.File(paths["cas"], "r") as case:
            names = species_order(case, mixture)
        if receipt.get("tracked_species") not in names:
            return _unknown("unknown_tracked_species")
        contract["fluid"] = {"name": mixture, "species": names}
    pair = validate_pair(paths["cas"], paths["dat"], contract)
    for info in (receipt, receipt.get("mesh_stats", {})):
        if not isinstance(info, dict):
            return _unknown("invalid_mesh_stats")
        if "n_cells" in info and (type(info["n_cells"]) is not int or info["n_cells"] != pair["cell_count"]):
            return _unknown("cell_count_mismatch")
    return _verify_balances(receipt, species)


def verify_existing_runs(run_root: Path | None = None) -> dict[str, Any]:
    """Independently verify each archived receipt, its CFF pair and physical balances."""
    root = (run_root or LIVE_RUN_ROOT).resolve()
    checked = {}
    for case_id in CASE_ORDER:
        try:
            checked[case_id] = _verify_archive(root, case_id)
        except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError, RuntimeError) as exc:
            checked[case_id] = {**_unknown("invalid_archive"), "detail": type(exc).__name__}

    verdicts = [row["verdict"] for row in checked.values()]
    if Verdict.FAIL.value in verdicts:
        overall = Verdict.FAIL.value
    elif verdicts and all(v == Verdict.EVIDENCE_COMPLETE.value for v in verdicts):
        overall = Verdict.EVIDENCE_COMPLETE.value
    else:
        overall = Verdict.UNKNOWN.value
    return {"overall_verdict": overall, "cases": checked}


async def _replay_memory_async(root: Path) -> dict[str, Any]:
    from mcp.client import Client

    server = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
    results: dict[str, Any] = {"diagnostics": {}, "paraphrases": [], "modules": {}}

    async with Client(build_mcp_app(server)) as client:
        async def call(tool: str, **args: Any) -> dict[str, Any]:
            result = await client.call_tool(tool, args)
            data = json.loads(result.content[0].text)
            if result.is_error or data.get("status") != "ok":
                raise ValueError((tool, data))
            return data

        scenarios = (
            ("exhaust", "06-exhaust-system-ftm", "排气歧管纯流场预调查"),
            ("species", "04-species-transport", "烟道与组分示踪混合评价"),
        )
        run_dirs: dict[str, Path] = {}
        for label, case_id, title in scenarios:
            project = prepare_case_project(root, case_id, slug=label)
            cfg = json.loads((project / "project.json").read_text(encoding="utf-8"))
            cfg["title"] = title
            # Exercise mesh-to-solve handoff recall uniformly across both mesh-sourced scenarios
            if label == "exhaust":
                stub_msh = root / f"{label}-exhaust.msh"
                stub_msh.write_text("(0 \"offline recall stub\")\n", encoding="ascii")
                reg = register_input_file(project, stub_msh, category="geometry", target_name="exhaust_system.msh")
                cfg["source"]["kind"] = "mesh"
                cfg["source"]["rel_path"] = reg["rel_path"]
                cfg["source"]["sha256"] = reg["sha256"]
                cfg.pop("mesh", None)
            elif label == "species":
                # Tracer-gas dilution recall scenario (non-reacting isothermal species mixing)
                cfg["physics"]["energy"] = False
                cfg["physics"].pop("reactions", None)
                cfg["physics"]["turbulence"] = "sst-k-omega"
                cfg["physics"]["turbulent_schmidt"] = 0.7
                mat = next(iter(cfg["materials"].values()))
                mat.pop("fluent_database_mixture", None)
                mat.update(density_law="volume-weighted-mixing-law", viscosity_pa_s=1.72e-5, diffusivity_m2_s=2.88e-5)
                for bc in cfg["boundaries"].values():
                    bc.pop("temperature_k", None)
                    bc.pop("heat_flux_w_m2", None)
                cfg["acceptance"].pop("energy_balance_rel_tol", None)
                cfg["acceptance"].setdefault("species_balance_rel_tol", 0.002)
            fig_tpl = "contour_2d" if cfg.get("source", {}).get("dimension") == 2 else "geometry_locator_sections"
            cfg.setdefault("figures", [fig_tpl, "boundary_layer_yplus_panel"])
            (project / "project.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            run = project / "runs" / "offline"
            run_dirs[label] = run
            observed: dict[str, list[str]] = {}
            probe = await call("env_probe")
            if probe["backend_connected"] or probe["tool_count"] != 31:
                raise ValueError("Expected the offline 31-tool surface")
            start = await call("create_run", run_dir=str(run), decision="离线检索演练")
            for number, layer in enumerate(("env", "frame", "mesh", "solve", "post", "deliver")):
                response = (probe, start)[number] if number < 2 else await call("set_workflow_phase", run_dir=str(run), layer=layer)
                memory = response["memory"]
                if memory["status"] != "ok" or memory["stage"] != f"L{number}" or not memory["items"]:
                    raise ValueError((label, layer, memory))
                summaries = memory["items"] + memory.get("convergence", [])
                if any("body" in item for item in summaries):
                    raise ValueError("Summary leaked card body")
                ids = [item["id"] for item in summaries]
                card = await call("memory_query", run_dir=str(run), mode="l2", card_id=ids[0])
                if not card["card"]["body"] or card["card"]["id"] != ids[0]:
                    raise ValueError("Broken recommendation")
                observed[memory["stage"]] = [cid.rsplit("/", 1)[-1] for cid in ids]
            store = RunStore(run)
            if store.list_transactions() or store.has_activated_grant() or server.backend.connected:
                raise ValueError("Unexpected solver side effect")
            results[label] = observed
            symptom = "压力出口回流组分设置报错" if label == "species" else "negative_cell_volume"
            diagnostic = await call("recovery_diagnose", run_dir=str(run), symptom=symptom)
            hints = diagnostic["memory"]
            results["diagnostics"][label] = {
                "next_step": hints["next_step"],
                "cards": [item["id"].rsplit("/", 1)[-1] for item in hints.get("items", [])],
            }

        for label, stage, query, expected in MEMORY_PARAPHRASES:
            run_str = str(run_dirs[label])
            hybrid = await call("memory_query", run_dir=run_str, mode="l1", stage=stage, query=query, top_k=3)
            vector = await call("memory_query", run_dir=run_str, mode="l1", stage=stage, query=query, ranking="vector", top_k=3)
            results["paraphrases"].append(
                {
                    "scenario": label,
                    "stage": stage,
                    "query": query,
                    "expected": expected,
                    "hybrid": expected in [i["id"].rsplit("/", 1)[-1] for i in hybrid["items"]],
                    "vector": expected in [i["id"].rsplit("/", 1)[-1] for i in vector["items"]],
                }
            )

        for mod_key, label, layer, decision_text in MEMORY_MODULES:
            mod_run = run_dirs[label].parent / f"module-{mod_key.lower()}"
            await call("create_run", run_dir=str(mod_run), decision=decision_text)
            phase = await call("set_workflow_phase", run_dir=str(mod_run), layer=layer)
            summaries = phase["memory"]["items"] + phase["memory"].get("convergence", [])
            results["modules"][mod_key] = {
                "scenario": label,
                "stage": phase["memory"]["stage"],
                "cards": [i["id"].rsplit("/", 1)[-1] for i in summaries],
            }
    return results


def run_memory_recall_demo() -> dict[str, Any]:
    """Run the 2-scenario, 6-stage MCP memory recall replay using the migrated PyFluent demos."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        with patch.dict(os.environ, OMP_FLUENT_CONFIG=str(root / "isolated-user" / "config.toml")):
            return asyncio.run(_replay_memory_async(root))


def benchmark_values(case_id, point):
    """Reference source, value and absolute regression bound, in observation units.

    The published figures and historical comparisons supply values, not
    universal pass thresholds. Bounds here are local regression checks and
    never replace a graph's independent conservation tolerances.
    """
    live = load_case_spec(case_id, spec_filename="live_comparison.json")
    if case_id == "01-mixing-elbow":
        data = live["comparison"]
        return {
            "symmetry_velocity_max_m_s": ("official", data["symmetry_velocity_max_m_s"]["official_benchmark"], .005),
            "outlet_temp_mass_avg_k": ("analytic", data["outlet_temp_mass_avg_k"]["analytic_adiabatic_mix_k"], .001),
        }
    if case_id == "03-parametric-static-mixer":
        data = live["design_points"][point]
        velocity = data["outlet_vel_area_avg_m_s"]["official_benchmark"]
        return {
            "outlet_temp_area_avg_k": ("official", data["outlet_temp_area_avg_k"]["official_benchmark"], .05),
            "outlet_temp_mass_avg_k": ("analytic", data["outlet_temp_mass_avg_k"]["analytic_adiabatic_mix_k"], .04),
            "outlet_vel_area_avg_m_s": ("official", velocity, .0036 * velocity),
        }
    if case_id == "02-conjugate-heat-transfer":
        data = live["official_cad_l2_to_l3"]["observables"]
        return {"avg_pressure_drop": ("archive", data["avg_pressure_drop_pa"], .5),
                "outlet_temp": ("archive", data["outlet_temp_k"], .1),
                "tube1_heat_duty": ("archive", data["tube1_heat_duty_w"], .01),
                "tube2_heat_duty": ("archive", data["tube2_heat_duty_w"], .01)}
    if case_id == "04-species-transport":
        data = live["official_combustion_live"]["official_benchmark_comparison"]
        return {"peak_flame_temperature_k": ("official", data["official_peak_flame_temperature_k"], 5.),
                "outlet_mass_weighted_temperature_k": ("official", data["official_outlet_temperature_k"], 7.)}
    if case_id == "05-catalytic-converter":
        data = live["official_cad_l2_to_l3"]["observables"]
        pressure = data["converter_pressure_drop_pa"]
        return {"converter_pressure_drop": ("archive", pressure, pressure * .005),
                "outlet_mass_flow": ("archive", data["outlet_mass_flow_kg_s"], .0001),
                **{key: ("archive", data[key + "_m_s"], data[key + "_m_s"] * .005)
                   for key in ("sub1_mean_speed", "sub2_mean_speed")}}
    if case_id == "06-exhaust-system-ftm":
        data = load_case_spec(case_id, spec_filename="reference.json")["official_benchmark"]
        peak = data["x_038_velocity_max_m_s"]
        return {"x_038_velocity_max_m_s": ("official", peak, .0033 * peak)}
    if case_id == "07-ahmed-body":
        data = live["l3_solve"]["measurements"]
        return {"cd_ahmed": ("archive", data["cd_ahmed"], .0001),
                "cl_ahmed": ("archive", data["cl_ahmed"], .001)}
    if case_id == "08-external-compressible-flow":
        data = live["pbns_sst_sutherland"]
        return {key: ("archive", data[key], .001 * data[key]) for key in ("cd_airfoil", "cl_airfoil")}
    if case_id == "09-transient-compressible-nozzle":
        import csv

        with (case_dir(case_id) / "coupled/time-history.csv").open(encoding="utf-8") as stream:
            final = list(csv.DictReader(stream))[-1]
        return {"throat_p": ("archive", float(final["throat_pa"]), 1.),
                "outlet_p": ("analytic", float(final["command_pa"]), 1e-6),
                "outlet_mdot": ("archive", float(final["outlet_kg_s"]), .0001)}
    raise ValueError("missing benchmark")
