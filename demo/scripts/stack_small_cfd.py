"""Reproducible 1:50 scaled stack-chimney demo CFD pipeline.

Stages:
  all    mesh + solve + post (default)
  mesh   Fluent Meshing Watertight Geometry -> case/stack_small.msh.h5
  solve  read mesh, apply BCs, recover convergence, write case/data/summary
  post   render figures from derived/sections.npz and verify them

The pipeline records a light-policy run (``--policy-mode standard``) when
``--init-run`` is used, and never modifies the source STEP or existing runs.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

DEFAULT_CONFIG = ROOT / "demo" / "examples" / "stack_small_1to50.json"
DEFAULT_RUN_ROOT = ROOT / "projects" / "sandbox" / "runs"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_mcp_env() -> None:
    for cfg in (ROOT / ".mcp.json", ROOT / ".vscode" / "mcp.json"):
        if not cfg.is_file():
            continue
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
        except Exception:
            continue
        servers = data.get("mcpServers") or data.get("servers") or {}
        for entry in servers.values():
            if not isinstance(entry, dict):
                continue
            for key, value in (entry.get("env") or {}).items():
                if value is not None:
                    os.environ.setdefault(str(key), str(value))


def load_config(path: Path, similarity_override: str | None = None) -> dict[str, Any]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    for key in ("source_step", "test_md", "model_step", "model_fcstd"):
        if cfg.get(key):
            cfg[key] = str((ROOT / cfg[key]).resolve())
    if similarity_override:
        cfg["similarity_mode"] = similarity_override
    cfg["config_path"] = str(path.resolve())
    cfg["config_sha256"] = _sha256(path)
    return cfg


def _compute_reynolds(cfg: dict[str, Any]) -> dict[str, Any]:
    fluid = cfg["fluid"]
    inlet = cfg["inlet"]
    scale = float(cfg["scale"])
    dh_scaled = float(inlet["hydraulic_diameter_m"])
    dh_proto = dh_scaled / scale
    v_proto = float(inlet["velocity_m_s"])
    rho = float(fluid["rho_kg_m3"])
    mu = float(fluid["mu_pa_s"])
    re_proto = rho * v_proto * dh_proto / mu
    mode = str(cfg.get("similarity_mode") or "geometric-only")
    if mode == "reynolds-matched":
        v_model = v_proto * (dh_proto / dh_scaled)
    else:
        v_model = v_proto
    re_model = rho * v_model * dh_scaled / mu
    return {
        "similarity_mode": mode,
        "prototype_hydraulic_diameter_m": dh_proto,
        "model_hydraulic_diameter_m": dh_scaled,
        "prototype_inlet_velocity_m_s": v_proto,
        "model_inlet_velocity_m_s": v_model,
        "reynolds_prototype": re_proto,
        "reynolds_model": re_model,
        "note": (
            "geometric-only keeps prototype velocity; Re_model is lower by the scale ratio"
            if mode == "geometric-only"
            else "reynolds-matched scales velocity by Dh_proto/Dh_model to preserve Re"
        ),
    }


def _init_light_run(run_dir: Path, cfg: dict[str, Any], policy_mode: str) -> None:
    evidence = run_dir / ".evidence"
    if (evidence / "run.json").is_file():
        return
    from omp_platform.checks.init_run import init_run

    inputs = [
        f"source_step={cfg['source_step']}",
        f"model_step={cfg['model_step']}",
        f"bc={cfg['test_md']}",
        f"config={cfg['config_path']}",
    ]
    init_run(
        run_dir,
        mode="fresh-solve",
        decision="Run 1:50 scaled stack-chimney demo CFD (SST k-omega, steady)",
        deliverables=["demo summary", "velocity section figures"],
        inputs=inputs,
        policy_mode=policy_mode,
    )


def _record_light_execution(run_dir: Path, cfg: dict[str, Any], summary: dict[str, Any]) -> None:
    evidence = run_dir / ".evidence"
    run_path = evidence / "run.json"
    if not run_path.is_file():
        return
    from omp_platform.evidence_io import atomic_write_json

    run_doc = json.loads(run_path.read_text(encoding="utf-8"))
    run_doc["status"] = "executing" if summary.get("status") == "ok" else "blocked"
    run_doc["conclusion_level"] = "unverified"
    atomic_write_json(run_path, run_doc)
    event = {
        "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seq": 2,
        "phase": "execute",
        "action": "demo_stack_small_cfd",
        "target": "derived/simulation_summary.json",
        "mutating": False,
        "before": None,
        "after": None,
        "units": "",
        "reason": f"demo pipeline finished with status={summary.get('status')}",
        "validation": "observed-only",
        "readback": None,
        "checkpoint": None,
        "status": "success" if summary.get("status") == "ok" else "failed",
        "retry_of": None,
    }
    events = evidence / "events.jsonl"
    with events.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
    atomic_write_json(run_dir / "derived" / "run_config.json", {
        "similarity": _compute_reynolds(cfg),
        "limitations": cfg.get("limitations", []),
        "source_step": {"path": cfg["source_step"], "sha256": _sha256(Path(cfg["source_step"]))},
        "model_step": {"path": cfg["model_step"], "sha256": _sha256(Path(cfg["model_step"]))},
        "config": {"path": cfg["config_path"], "sha256": cfg["config_sha256"]},
    })


def _as_centroids(sd: Any) -> np.ndarray:
    for attr in ("face_centroids", "centroid", "centroids"):
        val = getattr(sd, attr, None)
        if val is not None:
            return np.asarray(val, dtype=float).reshape(-1, 3)
    if isinstance(sd, dict):
        for key in ("face_centroids", "centroid", "centroids"):
            if key in sd and sd[key] is not None:
                return np.asarray(sd[key], dtype=float).reshape(-1, 3)
    return np.asarray(sd, dtype=float).reshape(-1, 3)


def _extract_planes(solver: Any, plane_names: list[str]) -> dict[str, dict[str, np.ndarray]]:
    from ansys.fluent.core import ScalarFieldDataRequest, SurfaceDataType, SurfaceFieldDataRequest

    fd = solver.fields.field_data
    out: dict[str, dict[str, np.ndarray]] = {}
    for pname in plane_names:
        s_req = SurfaceFieldDataRequest(surfaces=[pname], data_types=[SurfaceDataType.FacesCentroid])
        vx_req = ScalarFieldDataRequest(surfaces=[pname], field_name="x-velocity", node_value=False)
        vy_req = ScalarFieldDataRequest(surfaces=[pname], field_name="y-velocity", node_value=False)
        vz_req = ScalarFieldDataRequest(surfaces=[pname], field_name="z-velocity", node_value=False)
        vm_req = ScalarFieldDataRequest(surfaces=[pname], field_name="velocity-magnitude", node_value=False)
        batch = fd.new_batch()
        batch.add_requests(s_req, vx_req, vy_req, vz_req, vm_req)
        resp = batch.get_response()
        centroids = _as_centroids(resp.get_field_data(s_req)[pname])
        out[pname] = {
            "x": centroids[:, 0],
            "y": centroids[:, 1],
            "z": centroids[:, 2],
            "vx": np.asarray(resp.get_field_data(vx_req)[pname], dtype=float).ravel(),
            "vy": np.asarray(resp.get_field_data(vy_req)[pname], dtype=float).ravel(),
            "vz": np.asarray(resp.get_field_data(vz_req)[pname], dtype=float).ravel(),
            "vmag": np.asarray(resp.get_field_data(vm_req)[pname], dtype=float).ravel(),
        }
    return out


def _parse_flux(text: str, inlet: str, outlet: str) -> dict[str, Any]:
    values: dict[str, float] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(\S+)\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?)\s*$", line)
        if not m:
            continue
        name, value = m.group(1), float(m.group(2))
        if name == inlet:
            values["inlet_kg_s"] = value
        elif name == outlet:
            values["outlet_kg_s"] = value
    if "inlet_kg_s" in values and "outlet_kg_s" in values:
        net = values["inlet_kg_s"] + values["outlet_kg_s"]
        ref = 0.5 * (abs(values["inlet_kg_s"]) + abs(values["outlet_kg_s"]))
        values["net_kg_s"] = net
        values["relative_imbalance"] = abs(net) / ref if ref else None
    return values


def _render_contours(planes: dict[str, dict[str, np.ndarray]], sections: dict[str, dict[str, float]], fig_dir: Path) -> list[str]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.tri as mtri

    fig_dir.mkdir(parents=True, exist_ok=True)
    all_v = np.concatenate([d["vmag"] for d in planes.values()])
    vmin, vmax = float(all_v.min()), float(all_v.max())
    shared_levels = np.linspace(vmin, vmax, 21) if vmax > vmin else 20
    cmap = "viridis"
    saved: list[str] = []
    for pname, data in planes.items():
        fig, ax = plt.subplots(figsize=(5.4, 4.5), dpi=150, layout="constrained")
        x, z, v = data["x"], data["z"], data["vmag"]
        tri = mtri.Triangulation(x, z)
        try:
            cs = ax.tricontourf(tri, v, levels=shared_levels, cmap=cmap, vmin=vmin, vmax=vmax)
        except Exception:
            cs = ax.scatter(x, z, c=v, s=8, cmap=cmap, vmin=vmin, vmax=vmax)
        fig.colorbar(cs, ax=ax, label="velocity magnitude (m/s)")
        ax.set_aspect("equal", adjustable="box")
        ax.set_xlabel("x (m)")
        ax.set_ylabel("z (m)")
        ax.set_title(
            f"1:50 scaled stack, y={sections[pname]['scaled_y_m']:.2f} m "
            f"(prototype y={sections[pname]['prototype_y_m']:.0f} m)"
        )
        out = fig_dir / f"velocity_{pname}.png"
        fig.savefig(out)
        plt.close(fig)
        saved.append(str(out))
    fig, axes = plt.subplots(2, 2, figsize=(10.6, 8.4), dpi=150, layout="constrained")
    for ax, (pname, data) in zip(axes.ravel(), planes.items()):
        x, z, v = data["x"], data["z"], data["vmag"]
        tri = mtri.Triangulation(x, z)
        try:
            cs = ax.tricontourf(tri, v, levels=shared_levels, cmap=cmap, vmin=vmin, vmax=vmax)
        except Exception:
            cs = ax.scatter(x, z, c=v, s=5, cmap=cmap, vmin=vmin, vmax=vmax)
        ax.set_aspect("equal", adjustable="box")
        ax.set_title(
            f"y={sections[pname]['scaled_y_m']:.2f} m (proto {sections[pname]['prototype_y_m']:.0f} m)"
        )
        ax.set_xlabel("x (m)")
        ax.set_ylabel("z (m)")
    fig.colorbar(cs, ax=axes.ravel().tolist(), label="velocity magnitude (m/s)", shrink=0.85)
    out = fig_dir / "velocity_sections_combined.png"
    fig.savefig(out)
    plt.close(fig)
    saved.append(str(out))
    return saved


def _verify_figures(paths: list[str]) -> list[dict[str, Any]]:
    from PIL import Image

    checks: list[dict[str, Any]] = []
    for raw in paths:
        path = Path(raw)
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
            bbox = image.convert("RGB").getbbox()
        checks.append({
            "path": str(path),
            "bytes": path.stat().st_size,
            "width": width,
            "height": height,
            "non_blank": bbox is not None,
        })
    return checks


def _probe_attr(root: Any, dotted: str) -> Any:
    from omp_platform.setting_probe import resolve_setting

    return resolve_setting(root, dotted)


def _residual_tail(session: Any) -> dict[str, float]:
    _, res = session.monitors.get_monitor_set_data(monitor_set_name="residual")
    return {str(k): float(v[-1]) for k, v in res.items() if len(v) > 0}


def mesh_stage(run_dir: Path, cfg: dict[str, Any], summary: dict[str, Any]) -> Path:
    import ansys.fluent.core as pyfluent
    from ansys.fluent.core import FluentMode, FluentVersion, UIMode

    work = run_dir / "work" / "meshing"
    work.mkdir(parents=True, exist_ok=True)
    model_step = Path(cfg["model_step"])
    if not model_step.is_file():
        raise FileNotFoundError(f"model STEP not found: {model_step}; run demo/scripts/stack_small_model.py first")
    mesh_path = run_dir / "case" / "stack_small.msh.h5"
    mesh_path.parent.mkdir(parents=True, exist_ok=True)
    mesh_cfg = cfg["mesh"]
    meshing = pyfluent.launch_fluent(
        product_version=FluentVersion.v242,
        mode=FluentMode.MESHING,
        precision="double",
        processor_count=1,
        ui_mode=UIMode.NO_GUI,
        cwd=str(work),
    )
    try:
        wf = meshing.workflow
        wf.InitializeWorkflow(WorkflowType="Watertight Geometry")
        imp = wf.TaskObject["Import Geometry"]
        imp.Arguments.set_state({
            "FileName": str(model_step),
            "LengthUnit": cfg.get("length_unit", "mm"),
            "CadImportOptions": {"OneZonePer": "Face"},
        })
        imp.Execute()
        surf = wf.TaskObject["Generate the Surface Mesh"]
        surf.Arguments.set_state({
            "CFDSurfaceMeshControls": {
                "MinSize": float(mesh_cfg["min_size_mm"]),
                "MaxSize": float(mesh_cfg["max_size_mm"]),
                "GrowthRate": float(mesh_cfg["growth_rate"]),
                "CurvatureNormalAngle": float(mesh_cfg["curvature_normal_angle"]),
            },
            "SeparationRequired": "Yes",
            "SeparationAngle": float(mesh_cfg["separation_angle"]),
            "CadImportOptions": {"OneZonePer": "Face"},
        })
        surf.Execute()
        desc = wf.TaskObject["Describe Geometry"]
        desc.UpdateChildTasks(SetupTypeChanged=False)
        desc.Arguments.set_state({
            "SetupType": "The geometry consists of only fluid regions with no voids",
            "WallToInternal": "No",
            "InvokeShareTopology": "No",
            "Multizone": "No",
        })
        desc.UpdateChildTasks(SetupTypeChanged=True)
        desc.Execute()
        wf.TaskObject["Update Boundaries"].Execute()
        wf.TaskObject["Update Regions"].Execute()
        bl = wf.TaskObject["Add Boundary Layers"]
        bl.Arguments.set_state({
            "AddChild": "yes",
            "NumberOfLayers": int(mesh_cfg["bl_layers"]),
            "TransitionRatio": float(mesh_cfg["bl_transition_ratio"]),
            "Rate": float(mesh_cfg["bl_rate"]),
        })
        bl.InsertCompoundChildTask()
        bl.Execute()
        vol = wf.TaskObject["Generate the Volume Mesh"]
        vol.Arguments.set_state({"VolumeFill": mesh_cfg["volume_fill"]})
        vol.Execute()
        meshing.tui.file.write_mesh(str(mesh_path).replace("\\", "/"))
        from pyfluent_mcp_compat.tool_mesh import audit_mesh_h5_tool

        audit = asyncio.run(audit_mesh_h5_tool(None, mesh_path=str(mesh_path)))
        summary["mesh"] = {
            "path": str(mesh_path),
            "sha256": _sha256(mesh_path),
            "audit": audit,
            "settings": mesh_cfg,
            "cad_face_zones": "CadImportOptions.OneZonePer=Face",
        }
        print("[mesh] generated & audited", mesh_path, "cells", audit.get("total_cells"), flush=True)
    finally:
        try:
            meshing.exit()
        except Exception:
            pass
    return mesh_path


def _detect_boundaries(solver: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    from ansys.fluent.core import SurfaceDataType, SurfaceFieldDataRequest

    bc = solver.settings.setup.boundary_conditions
    wall_names = list(bc.wall.get_object_names())
    fd = solver.fields.field_data

    def collect(names: list[str]) -> list[dict[str, Any]]:
        per: dict[str, np.ndarray] = {}
        try:
            req = SurfaceFieldDataRequest(surfaces=list(names), data_types=[SurfaceDataType.FacesCentroid])
            resp = fd.get_field_data(req)
            per = {z: _as_centroids(resp[z]) for z in names}
        except Exception:
            for z in names:
                req = SurfaceFieldDataRequest(surfaces=[z], data_types=[SurfaceDataType.FacesCentroid])
                resp = fd.get_field_data(req)
                per[z] = _as_centroids(resp[z])
        rows = []
        for z, pts in per.items():
            rows.append({
                "name": z,
                "area_m2": None,
                "x_min": round(float(pts[:, 0].min()), 5),
                "x_max": round(float(pts[:, 0].max()), 5),
                "y_min": round(float(pts[:, 1].min()), 5),
                "y_max": round(float(pts[:, 1].max()), 5),
                "z_min": round(float(pts[:, 2].min()), 5),
                "z_max": round(float(pts[:, 2].max()), 5),
                "xc": round(float(pts[:, 0].mean()), 5),
                "yc": round(float(pts[:, 1].mean()), 5),
                "zc": round(float(pts[:, 2].mean()), 5),
            })
        return rows

    def area(name: str) -> float:
        return float(solver.fields.reduction.area(locations=[name]))

    rows = collect(wall_names)
    gz = cfg["geometry_zones"]
    outlet_candidates = [
        g for g in rows
        if abs(g["y_max"] - g["y_min"]) < 0.02
        and g["yc"] > float(gz["outlet_plane_y_m"]) - float(gz["outlet_y_tolerance_m"]) - 0.18
    ]
    if not outlet_candidates:
        raise RuntimeError("could not identify planar outlet face near configured y plane")
    for g in outlet_candidates:
        g["area_m2"] = round(area(g["name"]), 8)
    outlet_zone = max(outlet_candidates, key=lambda g: g["area_m2"])["name"]
    inlet_candidates = [
        g for g in rows
        if g["name"] != outlet_zone
        and abs(g["x_max"] - g["x_min"]) < 0.01
        and abs(g["xc"] - float(gz["inlet_plane_x_m"])) < float(gz["inlet_x_tolerance_m"])
    ]
    for g in inlet_candidates:
        g["area_m2"] = round(area(g["name"]), 8)
    inlet_candidates = [g for g in inlet_candidates if (g["area_m2"] or 0) > 0.04]
    if not inlet_candidates:
        raise RuntimeError("could not isolate planar inlet face at configured x plane")
    inlet_zone = max(inlet_candidates, key=lambda g: g["area_m2"])["name"]
    inlet_area = next(g["area_m2"] for g in rows if g["name"] == inlet_zone)
    outlet_area = next(g["area_m2"] for g in rows if g["name"] == outlet_zone)
    tol = float(gz["area_relative_tolerance"])
    checks = {
        "inlet_area_relative_error": abs(inlet_area - float(gz["expected_inlet_area_m2"])) / float(gz["expected_inlet_area_m2"]),
        "outlet_area_relative_error": abs(outlet_area - float(gz["expected_outlet_area_m2"])) / float(gz["expected_outlet_area_m2"]),
        "area_relative_tolerance": tol,
        "area_check_ok": (
            abs(inlet_area - float(gz["expected_inlet_area_m2"])) / float(gz["expected_inlet_area_m2"]) <= tol
            and abs(outlet_area - float(gz["expected_outlet_area_m2"])) / float(gz["expected_outlet_area_m2"]) <= tol
        ),
    }
    return {"inlet": inlet_zone, "outlet": outlet_zone, "zones": rows, "checks": checks}


def solve_stage(run_dir: Path, cfg: dict[str, Any], summary: dict[str, Any], mesh_path: Path, *, deadline: float | None = None) -> None:
    import ansys.fluent.core as pyfluent
    from ansys.fluent.core import FluentMode, FluentVersion, UIMode

    if not mesh_path.is_file():
        raise FileNotFoundError(f"mesh not found: {mesh_path}")
    work = run_dir / "work" / "solver"
    work.mkdir(parents=True, exist_ok=True)
    fluid = cfg["fluid"]
    inlet = cfg["inlet"]
    outlet = cfg["outlet"]
    reynolds = _compute_reynolds(cfg)
    v_inlet = float(reynolds["model_inlet_velocity_m_s"])
    if cfg.get("similarity_mode") == "reynolds-matched" and v_inlet > 100.0:
        summary.setdefault("warnings", []).append(
            f"reynolds-matched requires inlet velocity {v_inlet:.2f} m/s (Mach effects likely); demo default is geometric-only"
        )
    solver = pyfluent.launch_fluent(
        product_version=FluentVersion.v242,
        mode=FluentMode.SOLVER,
        precision="double",
        processor_count=1,
        ui_mode=UIMode.NO_GUI,
        cwd=str(work),
    )
    try:
        solver.settings.file.read_mesh(file_name=str(mesh_path).replace("\\", "/"))
        boundaries = _detect_boundaries(solver, cfg)
        summary["boundaries"] = {"inlet": boundaries["inlet"], "outlet": boundaries["outlet"]}
        summary["zones"] = boundaries["zones"]
        summary["zone_checks"] = boundaries["checks"]
        print("[boundaries]", summary["boundaries"], "checks", boundaries["checks"], flush=True)
        if not boundaries["checks"]["area_check_ok"]:
            summary.setdefault("warnings", []).append("boundary area check exceeded configured tolerance")
        bc = solver.settings.setup.boundary_conditions
        bc.set_zone_type(zone_list=[boundaries["inlet"]], new_type="velocity-inlet")
        bc.set_zone_type(zone_list=[boundaries["outlet"]], new_type="pressure-outlet")
        solver.settings.setup.materials.fluid["air"].set_state({
            "density": {"option": "constant", "value": float(fluid["rho_kg_m3"])},
            "viscosity": {"option": "constant", "value": float(fluid["mu_pa_s"])},
        })
        turb = cfg["turbulence"]
        solver.settings.setup.models.viscous.model.set_state(turb["model"])
        solver.settings.setup.models.viscous.k_omega_model.set_state(turb["option"])
        vi = bc.velocity_inlet[boundaries["inlet"]]
        try:
            vi.momentum.velocity_specification_method.set_state("Magnitude, Normal to Boundary")
        except Exception:
            vi.momentum.velocity_specification_method = "Magnitude, Normal to Boundary"
        try:
            vi.momentum.velocity = {"option": "value", "value": v_inlet}
        except Exception:
            vi.momentum.velocity.value.set_state(v_inlet)
        vi.turbulence.turbulent_specification.set_state("Intensity and Hydraulic Diameter")
        vi.turbulence.turbulent_intensity.set_state(float(inlet["turbulence_intensity"]))
        vi.turbulence.hydraulic_diameter.set_state(float(inlet["hydraulic_diameter_m"]))
        po = bc.pressure_outlet[boundaries["outlet"]]
        po.momentum.gauge_pressure.value.set_state(float(outlet["gauge_pressure_pa"]))
        po.turbulence.turbulent_specification.set_state("Intensity and Hydraulic Diameter")
        po.turbulence.backflow_turbulent_intensity.set_state(float(outlet["backflow_turbulence_intensity"]))
        po.turbulence.backflow_hydraulic_diameter.set_state(float(outlet["hydraulic_diameter_m"]))
        summary["bc"] = {
            "fluid": fluid,
            "inlet": {**inlet, "applied_velocity_m_s": v_inlet},
            "outlet": outlet,
            "turbulence": turb,
            "steady": bool(cfg.get("steady", True)),
            "similarity": reynolds,
        }
        methods = solver.settings.solution.methods
        from omp_platform.setting_probe import set_setting_checked

        set_setting_checked(methods, "p_v_coupling.flow_scheme", "SIMPLE")
        disc = _probe_attr(methods, "discretization_scheme")
        disc_keys = list(disc.get_state().keys())
        disc_first = {k: ("second-order" if k == "pressure" else "first-order-upwind") for k in disc_keys}
        disc_second = {k: ("second-order" if k == "pressure" else "second-order-upwind") for k in disc_keys}
        section_cfg = cfg["sections"]
        plane_names = list(section_cfg)
        for pname in plane_names:
            solver.settings.results.surfaces.iso_surface[pname] = {
                "field": "y-coordinate",
                "iso_values": [float(section_cfg[pname]["scaled_y_m"])],
            }
        solver.settings.solution.initialization.hybrid_initialize()
        sc = cfg["solver"]
        tol = float(sc["residual_tolerance"])
        history: list[dict[str, Any]] = []

        def run_batch(label: str, count: int, scheme: str, disc_label: str, reason: str) -> bool:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"solver stage exceeded timeout before {label}")
            solver.settings.solution.run_calculation.iterate(iter_count=int(count))
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"solver stage exceeded timeout after {label}")
            residuals = _residual_tail(solver)
            converged = bool(residuals) and max(residuals.values()) <= tol
            history.append({
                "label": label,
                "scheme": scheme,
                "discretization": disc_label,
                "iterations": int(count),
                "reason": reason,
                "residuals": residuals,
                "converged": converged,
            })
            print(f"[solve] {label}: {scheme} {disc_label} iters={count} max_res={max(residuals.values()) if residuals else None}", flush=True)
            return converged

        disc.set_state(disc_first)
        run_batch("first-order", int(sc["first_order_iters"]), "SIMPLE", "first-order-upwind", "startup stability")
        # Always promote to second-order upwind after first-order startup.
        disc.set_state(disc_second)
        converged = False
        for batch_idx in range(int(sc["simple_max_batches"])):
            converged = run_batch(f"simple-second-{batch_idx + 1}", int(sc["second_order_batch"]), "SIMPLE", "second-order-upwind", "second-order SIMPLE continuation")
            if converged:
                break
        if not converged:
            # checkpoint before switching scheme
            checkpoint = run_dir / "case" / "stack_small_simple_checkpoint.cas.h5"
            solver.settings.file.write_case_data(file_name=str(checkpoint).replace("\\", "/"))
            summary["simple_checkpoint"] = str(checkpoint)
            set_setting_checked(methods, "p_v_coupling.flow_scheme", "SIMPLEC")
            for batch_idx in range(int(sc["simplec_max_batches"])):
                converged = run_batch(f"simplec-second-{batch_idx + 1}", int(sc["second_order_batch"]), "SIMPLEC", "second-order-upwind", "SIMPLEC recovery after SIMPLE residual plateau")
                if converged:
                    break
        summary["solver_history"] = history
        summary["converged_residuals_le_tol"] = converged
        summary["residual_tolerance"] = tol
        summary["final_residuals"] = history[-1]["residuals"] if history else {}
        summary["iterations"] = {
            "first_order": int(sc["first_order_iters"]),
            "total_iterations": sum(item["iterations"] for item in history),
            "batches": len(history),
        }
        flux_txt = run_dir / "derived" / "flux_report.txt"
        solver.settings.results.report.fluxes.mass_flow(
            zones=[boundaries["inlet"], boundaries["outlet"]],
            write_to_file=True,
            file_name=str(flux_txt).replace("\\", "/"),
        )
        flux_content = flux_txt.read_text(encoding="gbk", errors="replace") if flux_txt.is_file() else ""
        summary["flux_report_text"] = flux_content
        summary["flux"] = _parse_flux(flux_content, boundaries["inlet"], boundaries["outlet"])
        planes = _extract_planes(solver, plane_names)
        npz_path = run_dir / "derived" / "sections.npz"
        np.savez_compressed(npz_path, **{f"{p}__{k}": v for p, d in planes.items() for k, v in d.items()})
        summary["sections_npz"] = str(npz_path)
        summary["sections"] = {
            pname: {
                "scaled_y_m": float(section_cfg[pname]["scaled_y_m"]),
                "prototype_y_m": float(section_cfg[pname]["prototype_y_m"]),
                "points": int(len(d["vmag"])),
                "vmag_min_m_s": round(float(d["vmag"].min()), 4),
                "vmag_mean_m_s": round(float(d["vmag"].mean()), 4),
                "vmag_max_m_s": round(float(d["vmag"].max()), 4),
                "vy_mean_m_s": round(float(d["vy"].mean()), 4),
            }
            for pname, d in planes.items()
        }
        figures = _render_contours(planes, section_cfg, run_dir / "figures")
        summary["figures"] = figures
        summary["figure_checks"] = _verify_figures(figures)
        case_stem = "stack_small_converged" if converged else "stack_small_not_converged"
        case_out = run_dir / "case" / f"{case_stem}.cas.h5"
        solver.settings.file.write_case_data(file_name=str(case_out).replace("\\", "/"))
        summary["case_file"] = str(case_out)
        data_path = run_dir / "case" / f"{case_stem}.dat.h5"
        summary["data_file"] = str(data_path)
        summary["case_sha256"] = _sha256(case_out)
        summary["data_sha256"] = _sha256(data_path) if data_path.is_file() else None
    finally:
        try:
            solver.exit()
        except Exception:
            pass


def post_stage(run_dir: Path, cfg: dict[str, Any], summary: dict[str, Any]) -> None:
    npz_path = run_dir / "derived" / "sections.npz"
    if not npz_path.is_file():
        raise FileNotFoundError(f"sections npz not found: {npz_path}")
    data = np.load(npz_path)
    planes: dict[str, dict[str, np.ndarray]] = {}
    for pname in cfg["sections"]:
        planes[pname] = {k: data[f"{pname}__{k}"] for k in ("x", "y", "z", "vx", "vy", "vz", "vmag") if f"{pname}__{k}" in data}
    figures = _render_contours(planes, cfg["sections"], run_dir / "figures")
    summary["figures"] = figures
    summary["figure_checks"] = _verify_figures(figures)
    print("[post] rendered", len(figures), "figures", flush=True)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--run-dir", type=Path, default=None)
    parser.add_argument("--stage", choices=("all", "mesh", "solve", "post"), default="all")
    parser.add_argument("--policy-mode", choices=("standard", "strict"), default="standard")
    parser.add_argument("--similarity", choices=("geometric-only", "reynolds-matched"), default=None)
    parser.add_argument("--no-init-run", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=1800.0, help="overall solve timeout; owned Fluent session is closed on timeout")
    args = parser.parse_args(argv)
    _load_mcp_env()
    cfg = load_config(args.config, args.similarity)
    run_dir = (args.run_dir or (DEFAULT_RUN_ROOT / f"demo-stack-small-{_utc()}")).resolve()
    for sub in ("case", "derived", "figures", "work"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    if not args.no_init_run:
        _init_light_run(run_dir, cfg, args.policy_mode)
    summary: dict[str, Any] = {
        "run_dir": str(run_dir),
        "stage": args.stage,
        "config": cfg,
        "similarity": _compute_reynolds(cfg),
        "limitations": cfg.get("limitations", []),
    }
    t0 = time.perf_counter()
    deadline = t0 + float(args.timeout_seconds) if args.timeout_seconds > 0 else None
    try:
        mesh_path = run_dir / "case" / "stack_small.msh.h5"
        if args.stage in {"all", "mesh"}:
            mesh_path = mesh_stage(run_dir, cfg, summary)
            if args.stage == "mesh":
                summary["status"] = "ok"
        if args.stage in {"all", "solve"}:
            if not mesh_path.is_file() and args.stage == "solve":
                raise FileNotFoundError(f"mesh not found for solve stage: {mesh_path}")
            solve_stage(run_dir, cfg, summary, mesh_path, deadline=deadline)
            if args.stage == "solve":
                summary["status"] = "ok" if summary.get("converged_residuals_le_tol") else "not_converged"
        if args.stage == "post":
            post_stage(run_dir, cfg, summary)
            summary["status"] = "ok"
        if args.stage == "all":
            summary["status"] = "ok" if summary.get("converged_residuals_le_tol") else "not_converged"
        summary["elapsed_s"] = round(time.perf_counter() - t0, 2)
    except Exception as exc:
        summary["status"] = "error"
        summary["error"] = f"{type(exc).__name__}: {exc}"
        summary["traceback"] = traceback.format_exc()
        print("SIM ERROR:", summary["error"], flush=True)
    finally:
        (run_dir / "derived" / "simulation_summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
        )
        if not args.no_init_run:
            _record_light_execution(run_dir, cfg, summary)
        print("[summary]", run_dir / "derived" / "simulation_summary.json", flush=True)
    return 0 if summary.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
