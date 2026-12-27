"""Run the basic PyFluent demos and replay both public demo categories offline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from demo.pyfluent_cases import (
    AERO_CATEGORY,
    AERO_INPUTS,
    CASE_ORDER,
    CATEGORY_SLUG,
    CATEGORY_TITLE_ZH,
    DOWNLOAD_CACHE_ROOT,
    LIVE_RUN_ROOT,
    OFFLINE_RUN_ROOT,
    PYFLUENT_CASES,
    case_dir,
    download_official_input,
    prepare_case_project,
    prepare_live_run,
)
from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.memory import MemoryStore
from omp_platform.meshing import evaluate_mesh_quality
from omp_platform.physics import audit_yplus, compute_gci
from omp_platform.post import finite_stats, sample_vector_rows
from omp_platform.project import check_project, init_project_run, prepare_continuation_run
from omp_platform.store import RunStore
from omp_platform.spec_identity import identity_fields, normalized_identity
from omp_platform.studies.study import create as create_study, prepare as preview_study
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.regional_setup import setup_issues
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.viz import (
    audit_figure_manifest,
    check_image_content,
    check_shared_colorbar_consistency,
    check_text_bbox_collisions,
    render_figure_contract,
)
from pyfluent_mcp_compat.server import OmpMcpServer

_ZERO_SHA256 = "0" * 64
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\((assets/[^)\s]+)\)")
_INLINE_NON_ASCII_STEP = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('Exhaust Manifold Test'),'2;1');
FILE_NAME('排气歧管_sample.step','2026-01-01',('OMP'),('OMP'),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#2 = PRODUCT('排气歧管','Exhaust Duct','',(#3));
#3 = MANIFOLD_SOLID_BREP('排气歧管壳体',#4);
#4 = CLOSED_SHELL('外壳',());
ENDSEC;
END-ISO-10303-21;
"""


def _audit_archived_demo_artifacts(case_id: str) -> dict[str, Any]:
    """Verify archived live_comparison.json, official spec hygiene, README sync, and >=300 dpi PNG QC."""
    cdir = case_dir(case_id)
    meta = PYFLUENT_CASES[case_id]

    # 1. Verify spec.json (and mesh_spec.json when applicable) use clean placeholder sha256
    spec_files = ["spec.json"] + (["mesh_spec.json"] if meta.has_mesh_spec else [])
    for sf in spec_files:
        sp = cdir / sf
        if not sp.is_file():
            raise RuntimeError(f"Missing required official spec {sf} for {case_id}")
        raw_spec = json.loads(sp.read_text(encoding="utf-8"))
        if raw_spec.get("source", {}).get("sha256") != _ZERO_SHA256:
            raise RuntimeError(f"Archived demo spec must use zero placeholder sha256: {case_id}/{sf}")

    # 2. Verify live_comparison.json verdict & declared figure list
    comp_path = cdir / "live_comparison.json"
    if not comp_path.is_file():
        raise RuntimeError(f"Missing archived live_comparison.json for {case_id}")
    comp = json.loads(comp_path.read_text(encoding="utf-8"))
    if comp.get("case_id") != case_id:
        raise RuntimeError(f"live_comparison.json case_id mismatch for {case_id}")
    verdicts: list[str] = []
    if "flux_audit_verdict" in comp:
        verdicts.append(str(comp["flux_audit_verdict"]))
    for dp in (comp.get("design_points") or {}).values():
        if isinstance(dp, dict) and "flux_audit_verdict" in dp:
            verdicts.append(str(dp["flux_audit_verdict"]))
    if not verdicts or any(v != "EVIDENCE-COMPLETE" for v in verdicts):
        raise RuntimeError(f"Unexpected archived flux_audit_verdict for {case_id}: {verdicts}")

    # 3. Verify 1-to-1 sync across assets/*.png, live_comparison.json['figures'], and README.md
    pngs = sorted((cdir / "assets").glob("*.png"))
    if not pngs:
        raise RuntimeError(f"Missing archived visual assets for {case_id}")
    disk_rels = {f"assets/{p.name}" for p in pngs}
    declared_rels = set(comp.get("figures") or [])
    if declared_rels != disk_rels:
        raise RuntimeError(
            f"Asset mismatch between disk and live_comparison.json for {case_id}: disk={sorted(disk_rels)} vs json={sorted(declared_rels)}"
        )
    readme_text = (cdir / "README.md").read_text(encoding="utf-8")
    readme_rels = set(_MD_IMG_RE.findall(readme_text))
    if readme_rels != disk_rels:
        raise RuntimeError(
            f"Asset mismatch between disk and README.md for {case_id}: disk={sorted(disk_rels)} vs readme={sorted(readme_rels)}"
        )

    return {"live_comparison_verdicts": verdicts, "assets_verified": {
        png.name: _check_archived_png(png) for png in pngs
    }}


def _check_archived_png(path: Path) -> dict[str, Any]:
    """Check both print axes and visible content on a white page, including transparent plots."""
    from PIL import Image

    with Image.open(path) as img:
        dpi = img.info.get("dpi")
        if img.format != "PNG" or not dpi or len(dpi) != 2 or not all(np.isfinite(d) and d >= 299.9 for d in dpi):
            raise RuntimeError(f"Invalid PNG or print resolution for {path.name}: {dpi}")
        size = img.size
        img.thumbnail((1400, 1400))
        page = Image.new("RGB", img.size, "white")
        rgba = img.convert("RGBA")
        page.paste(rgba, mask=rgba.getchannel("A"))
        qc = check_image_content(np.asarray(page))
    if qc["verdict"] != "EVIDENCE-COMPLETE":
        raise RuntimeError(f"Archived asset failed pixel QC for {path.name}: {qc}")
    return {"verdict": qc["verdict"], "dpi": round(dpi[0]),
            "dimensions_mm": [round(25.4 * px / d, 2) for px, d in zip(size, dpi)]}


def _audit_aero_figures(folder: Path) -> dict[str, Any]:
    """A diagnostic archive may include failed solver comparisons. Check file integrity separately."""
    text = (folder / "README.md").read_text(encoding="utf-8")
    linked = set(re.findall(r"!?\[[^\]]*\]\(((?:assets|coupled)/[^)\s]+\.png)\)", text))
    files = {p.relative_to(folder).as_posix(): p for name in ("assets", "coupled")
             for p in (folder / name).glob("*.png")}
    if not files or linked != set(files):
        raise RuntimeError(f"Image links differ from files in {folder.name}: {linked ^ set(files)}")
    checked = {}
    for header in (*sorted(folder.glob("live*.json")), folder / "coupled-verification.json"):
        if not header.is_file():
            continue
        data = json.loads(header.read_bytes())
        directory = "coupled" if header.name == "coupled-verification.json" else "assets"
        for group in (data.get("figure_sha256", {}), data.get("solve", {}).get("assets_sha256", {})):
            for name, digest in group.items():
                path = folder / directory / name
                if (Path(name).name != name or path.resolve().parent != (folder / directory).resolve()
                        or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
                    raise RuntimeError(f"Invalid or changed asset in {header.name}: {name}")
                checked[path.relative_to(folder).as_posix()] = digest
    return {"assets_verified": {k: _check_archived_png(p) for k, p in files.items()},
            "verified_sha256": checked}


def _preview_case(project: Path, *, root: Path, patch: dict[str, Any], layer: str = "solve") -> dict[str, Any]:
    checked = check_project(project)
    if not checked.get("required_actions"):
        raise RuntimeError(f"check_project must compute required_actions for {project.name}")
    run = init_project_run(project, decision="offline PyFluent demo gate")
    server = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
    args = {"run_dir": run["run_dir"]}
    phase = server.call_tool("set_workflow_phase", {**args, "layer": layer})
    preview = server.call_tool("cfd_transaction", {**args, "patch": patch, "dry_run": True})
    if "build_mesh" in patch and preview.get("error_code") == "fresh_pyfluent_backend_required":
        # Zero-license offline mode: build_mesh honestly refuses fake backend; verify direct IR compilation.
        raw_spec = json.loads((project / "project.json").read_text(encoding="utf-8"))
        norm_spec, _ = normalize_project(raw_spec)
        src_path = project / norm_spec["source"]["rel_path"]
        plan = compile_transaction_plan(norm_spec, patch, registered_source=str(src_path))
        compiled_op_types = [op.op_type for op in plan.ops]
        preview_sha = hashlib.sha256(json.dumps(plan.to_summary_dict(), sort_keys=True, default=str).encode("utf-8")).hexdigest()
    else:
        if preview.get("status") != "preview":
            raise RuntimeError(f"Transaction preview failed for {project.name}: {preview}")
        if "host_budget_advisory" not in preview:
            raise RuntimeError(f"Dry-run preview must include host_budget_advisory: {project.name}")
        compiled_op_types = [op["op_type"] for op in preview["compiled_ops"]]
        preview_sha = preview["preview_sha256"]
    server.call_tool("set_workflow_phase", {**args, "layer": "frame"})
    proposal = server.call_tool("grant_manage", {**args, "action": "propose", "scope": "write-approved"})
    if proposal.get("status") != "pending-human":
        raise RuntimeError(f"Grant proposal must remain pending-human: {proposal}")
    if set(proposal["allow_actions"]) != set(checked["required_actions"]):
        raise RuntimeError(
            f"Proposed actions mismatch required_actions for {project.name}: "
            f"{proposal['allow_actions']} vs {checked['required_actions']}"
        )
    if "host_budget_advisory" not in proposal:
        raise RuntimeError(f"Grant proposal must include host_budget_advisory: {project.name}")
    store = RunStore(run["run_dir"])
    if store.get_active_grant() is not None or store.list_transactions():
        raise RuntimeError(f"Offline preview must not mutate grants or transactions: {project.name}")
    return {
        "route": checked["route"],
        "required_actions": checked["required_actions"],
        **identity_fields(checked),
        "preview_sha256": preview_sha,
        "compiled_op_types": compiled_op_types,
        "host_budget_advisory_present": True,
        "memory_stage": phase["memory"]["stage"],
        "memory_count": len(phase["memory"]["items"]),
        "run_dir": run["run_dir"],
    }


def _offline_plans(case_id: str) -> dict[str, Any]:
    folder = ROOT / "demo" / AERO_CATEGORY / case_id
    plans = {}
    for name in AERO_INPUTS[case_id]:
        spec, physical = normalize_project(json.loads((folder / name).read_bytes()))
        patch = {"build_mesh" if spec["source"]["kind"] in ("cad", "step") else "solve_spec": True}
        plan = compile_transaction_plan(spec, patch, registered_source=spec["source"]["rel_path"])
        if not plan.ops:
            raise ValueError(f"{case_id}/{name}: empty execution plan")
        plans[name] = {"compiled_op_types": [op.op_type for op in plan.ops],
                       **normalized_identity(spec, physical)}
    return {"category": AERO_CATEGORY, "route": "offline_compile", "plans": plans,
            "archived_live": _audit_aero_figures(folder)}


def run_all_offline() -> dict[str, Any]:
    """Run the six basic workflows and compile the three aerodynamic demos without Fluent."""
    OFFLINE_RUN_ROOT.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}
    mem = MemoryStore(ROOT / "memory")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp).resolve()

        # 01 — Mixing Elbow: v2 freeze + MCP transaction preview + deterministic figure QC
        p01 = prepare_case_project(tmp_root, "01-mixing-elbow")
        c01_tx = _preview_case(p01, root=tmp_root, patch={"solve_spec": True})
        fig_dir = OFFLINE_RUN_ROOT / "01-mixing-elbow-figures"
        white_img = np.full((64, 64, 3), 255, dtype=np.uint8)
        grad_img = np.zeros((64, 64, 3), dtype=np.uint8)
        grad_img[:, :, 0] = np.linspace(0, 255, 64, dtype=np.uint8)[None, :]
        recipe_out = render_figure_contract(
            fig_dir,
            figure_id="mixing_elbow_sections",
            template="geometry_locator_sections",
            backend="auto",
            panel_data=[[293.15, 303.0, 313.15], [295.0, 305.0, 312.0]],
        )
        results["01-mixing-elbow"] = {
            **c01_tx,
            "archived_live": _audit_archived_demo_artifacts("01-mixing-elbow"),
            "figure_qc": {
                "all_white_check": check_image_content(white_img),
                "gradient_check": check_image_content(grad_img),
                "collision_check": check_text_bbox_collisions(
                    [
                        {"label": "(a)", "x0": 10, "y0": 10, "x1": 40, "y1": 25},
                        {"label": "title", "x0": 30, "y0": 15, "x1": 80, "y1": 35},
                    ]
                ),
                "colorbar_clip_check": check_shared_colorbar_consistency([(293.15, 310.0), (295.0, 313.15)], (293.15, 310.0)),
                "colorbar_ok_check": check_shared_colorbar_consistency([(293.15, 310.0), (295.0, 313.15)], (293.15, 313.15)),
                "manifest_audit": audit_figure_manifest(recipe_out["manifest_path"]),
            },
        }

        # 02 — Conjugate Heat Transfer: 1:1 official L2 periodic Watertight + L3 14-region periodic CHT
        p02_l2 = prepare_case_project(tmp_root, "02-conjugate-heat-transfer", spec_filename="mesh_spec.json")
        c02_l2 = _preview_case(p02_l2, root=tmp_root, patch={"build_mesh": True}, layer="mesh")
        p02 = prepare_case_project(tmp_root, "02-conjugate-heat-transfer")
        c02_tx = _preview_case(p02, root=tmp_root, patch={"solve_spec": True})
        raw02 = json.loads((p02 / "project.json").read_text(encoding="utf-8"))
        _, phys_without_fig = normalize_project(raw02)
        raw02_fig = {**raw02, "figures": ["convergence_dashboard"]}
        norm02_fig, phys_with_fig = normalize_project(raw02_fig)
        if phys_without_fig != phys_with_fig or norm02_fig.get("figures") != ["convergence_dashboard"]:
            raise RuntimeError("v3 figures must not alter physical_sha256")
        results["02-conjugate-heat-transfer"] = {
            **c02_tx,
            "l2_mesh_route": c02_l2["route"],
            "l2_compiled_op_types": c02_l2["compiled_op_types"],
            "periodic_pair_count": len(raw02.get("periodic_pairs", {})),
            "region_count": len(raw02.get("regions", {})),
            "archived_live": _audit_archived_demo_artifacts("02-conjugate-heat-transfer"),
            "v3_figures_physical_invariant": True,
            "mesh_quality_ok": evaluate_mesh_quality(
                {"min_cell_volume": 1.2e-9, "min_orthogonal_quality": 0.0727, "max_skewness": 0.9273},
                profile="ftm-dirty-geometry",
            ),
        }

        # 03 — Parametric Static Mixer: v2 freeze + explicit DP + Sobol + matrix-level OOB study approve
        p03 = prepare_case_project(tmp_root, "03-parametric-static-mixer")
        c03_tx = _preview_case(p03, root=tmp_root, patch={"solve_spec": True})
        study_plan = json.loads((case_dir("03-parametric-static-mixer") / "study_plan.json").read_text(encoding="utf-8"))
        sampling_plan = json.loads((case_dir("03-parametric-static-mixer") / "sampling_plan.json").read_text(encoding="utf-8"))
        dp_preview = preview_study(p03, study_plan)
        sobol_preview = preview_study(p03, sampling_plan)
        created_study = create_study(p03, study_plan)
        from omp_fluent_mcp.study import command as study_command
        batch_approved = study_command(
            SimpleNamespace(
                action="approve",
                path=Path(created_study["control"]),
                plan=None,
                point=None,
                grantor="suite-a-operator",
                require_tty=False,
                approval_token=None,
                issued_at=None,
                resume=False,
                plot=False,
                field_display="smooth",
                compare_control=None,
            )
        )
        if batch_approved.get("status") != "ok" or len(batch_approved["points"]) != len(dp_preview["points"]):
            raise RuntimeError(f"Matrix-level study approve failed: {batch_approved}")
        results["03-parametric-static-mixer"] = {
            **c03_tx,
            "archived_live": _audit_archived_demo_artifacts("03-parametric-static-mixer"),
            "explicit_dp_count": len(dp_preview["points"]),
            "study_batch_approved_points": len(batch_approved["points"]),
            "sobol_selected_count": len(sobol_preview["points"]),
            "sobol_rejected_count": len(sobol_preview["sampling_audit"]["rejected"]),
            "gci_valid": compute_gci(327.94, 326.5, 325.765306, 1.4, 1.4),
            "gci_out_of_range": compute_gci(329.0, 325.2, 325.0, 1.2, 1.2),
        }

        # 04 — Species Transport: 1:1 official gascomb.msh.gz 2D axisymmetric methane-air combustion
        p04 = prepare_case_project(tmp_root, "04-species-transport")
        c04_tx = _preview_case(p04, root=tmp_root, patch={"solve_spec": True})
        raw04 = json.loads((p04 / "project.json").read_text(encoding="utf-8"))
        norm04, _ = normalize_project(raw04)
        results["04-species-transport"] = {
            **c04_tx,
            "archived_live": _audit_archived_demo_artifacts("04-species-transport"),
            "reactions": norm04["physics"]["reactions"],
            "two_dim_space": norm04["physics"]["two_dim_space"],
            "species": raw04["materials"]["methane_air"]["species"],
            "pitfall_hits": [item["id"] for item in mem.recall_pitfalls(error_text="压力出口回流组分设置报错", top_k=2)],
            "l1_yplus_hits": [item["id"] for item in mem.recall_l1(stage="L2", query="y+", top_k=3)],
        }

        # 05 — Catalytic Converter: 1:1 official L2 Watertight + L3 5-zone chained porous + auto 2nd-order k/epsilon
        p05_l2 = prepare_case_project(tmp_root, "05-catalytic-converter", spec_filename="mesh_spec.json")
        c05_l2 = _preview_case(p05_l2, root=tmp_root, patch={"build_mesh": True}, layer="mesh")
        p05 = prepare_case_project(tmp_root, "05-catalytic-converter")
        c05_tx = _preview_case(p05, root=tmp_root, patch={"solve_spec": True})
        raw05 = json.loads((p05 / "project.json").read_text(encoding="utf-8"))
        raw05["solution"]["stages"][0].pop("discretization", None)
        norm05, _ = normalize_project(raw05)
        auto_disc = norm05["solution"]["stages"][-1]["discretization"]
        if auto_disc.get("k") != "second-order-upwind" or auto_disc.get("epsilon") != "second-order-upwind":
            raise RuntimeError(f"Expected auto second-order k/epsilon discretization, got {auto_disc}")
        if setup_issues(norm05):
            raise RuntimeError(f"Official 5-zone conformal fluid-continuity chain blocked: {setup_issues(norm05)}")
        vec = np.array([[1.0, 2.0, 125.0], [4.0, float("nan"), 62.0], [0.5, 0.2, 48.0]], dtype=np.float64)
        results["05-catalytic-converter"] = {
            **c05_tx,
            "l2_mesh_route": c05_l2["route"],
            "l2_compiled_op_types": c05_l2["compiled_op_types"],
            "region_count": len(raw05.get("regions", {})),
            "archived_live": _audit_archived_demo_artifacts("05-catalytic-converter"),
            "auto_ke_second_order": auto_disc,
            "conformal_fluid_continuity_supported": True,
            "vector_sample_limit_1": sample_vector_rows(vec, limit=1),
            "finite_stats": finite_stats(vec, chunk_size=2),
            "yplus_audit": audit_yplus([0.6, 0.8, 1.1, 2.5, 45.0, 120.0], wall_treatment="low_re"),
        }

        # 06 — Exhaust System FTM: 1:1 official exhaust_system.fmd L2->L3 + continuation + STEP/negative-vol guardrails
        p06 = prepare_case_project(tmp_root, "06-exhaust-system-ftm")
        c06_tx = _preview_case(p06, root=tmp_root, patch={"build_mesh": True}, layer="mesh")
        # Verify immutable `omp-fluent continue` on a solved mesh-based checkpoint
        p06_cont_src = prepare_case_project(tmp_root, "01-mixing-elbow", slug="cont-06-check")
        r06 = init_project_run(p06_cont_src, decision="continuation check")
        r06_final = Path(r06["run_dir"]) / "solve" / "final"
        r06_final.mkdir(parents=True, exist_ok=True)
        (r06_final / "final.cas.h5").write_bytes(b"synthetic-case-checkpoint")
        (r06_final / "final.dat.h5").write_bytes(b"synthetic-data-checkpoint")
        cont06 = prepare_continuation_run(r06["run_dir"], extra_iterations=200)
        if cont06.get("status") != "ok" or cont06["extra_iterations"] != 200:
            raise RuntimeError(f"Continuation run preparation failed: {cont06}")
        raw_step = tmp_root / "sample_exhaust_duct.step"
        raw_step.write_text(_INLINE_NON_ASCII_STEP, encoding="utf-8")
        clean_step = OFFLINE_RUN_ROOT / "06-exhaust-system-ftm" / "sample_exhaust_duct_ascii.step"
        raw_audit = audit_step_file(raw_step)
        clean_step_non_ascii(raw_step, clean_step)
        clean_audit = audit_step_file(clean_step)
        results["06-exhaust-system-ftm"] = {
            **c06_tx,
            "archived_live": _audit_archived_demo_artifacts("06-exhaust-system-ftm"),
            "continuation_ready": {
                "extra_iterations": cont06["extra_iterations"],
                "required_actions": cont06["required_actions"],
                "pending_human": cont06["grant_proposal"]["status"] == "pending-human",
            },
            "step_audit": {
                "raw_verdict": raw_audit["verdict"],
                "raw_pitfalls": raw_audit["pitfalls"],
                "cleaned_verdict": clean_audit["verdict"],
                "length_unit": clean_audit["length_unit"],
            },
            "mesh_quality_healthy": evaluate_mesh_quality(
                {"min_cell_volume": 2.5e-8, "min_orthogonal_quality": 0.0791, "max_skewness": 0.9200, "max_aspect_ratio": 18.0},
                profile="ftm-dirty-geometry",
            ),
            "mesh_quality_negative_volume": evaluate_mesh_quality(
                {"min_cell_volume": -1.0e-12, "min_orthogonal_quality": 0.35, "max_skewness": 0.72, "max_aspect_ratio": 18.0},
                profile="internal-steady-rans",
            ),
        }

    results.update({case_id: _offline_plans(case_id) for case_id in AERO_INPUTS})
    summary_path = OFFLINE_RUN_ROOT / "offline_summary.json"
    summary_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "status": "ok",
        "category": CATEGORY_SLUG,
        "category_title": CATEGORY_TITLE_ZH,
        "categories": [CATEGORY_SLUG, AERO_CATEGORY],
        "case_count": len(results),
        "summary_path": str(summary_path),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay nine PyFluent demos and prepare the six basic workflows.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Run zero-license offline verification for all nine cases (default).")
    group.add_argument("--list", action="store_true", help="List both PyFluent demo categories.")
    group.add_argument("--download", metavar="CASE|all", help="Download official PyFluent inputs via ansys.fluent.core.examples.")
    group.add_argument("--prepare", metavar="CASE|all", help="Prepare live Run proposals requiring out-of-band human approval.")
    group.add_argument("--verify-existing", action="store_true", help="Replay the nine pinned demo cases from RunStore.")
    parser.add_argument("--archive-root", type=Path, default=LIVE_RUN_ROOT.parent,
                        help="Local RunStore archive for --verify-existing (default demo/.runs).")
    parser.add_argument(
        "--stage",
        choices=("solve", "mesh"),
        default="solve",
        help="With --prepare, select 'mesh' for L2 CAD meshing (mesh_spec.json on 02/05) or 'solve' (default spec.json).",
    )
    args = parser.parse_args(argv)

    if args.list:
        payload = [
            {
                "case_id": m.case_id,
                "category": m.category,
                "title": m.title,
                "upstream_slug": m.upstream_slug,
                "spec_version": m.spec_version,
                "expected_route": m.expected_route,
                "has_mesh_spec": m.has_mesh_spec,
                "official_url": m.official_url,
            }
            for m in PYFLUENT_CASES.values()
        ]
        for case_id, files in AERO_INPUTS.items():
            spec = json.loads((ROOT / "demo" / AERO_CATEGORY / case_id / "spec.json").read_bytes())
            payload.append(dict(case_id=case_id, category=AERO_CATEGORY, title=spec["title"],
                                spec_version=spec["schema_version"], expected_route="offline_compile",
                                has_mesh_spec="mesh_spec.json" in files, specs=files))
        print(json.dumps({"status": "ok", "category": CATEGORY_SLUG, "category_title": CATEGORY_TITLE_ZH,
                          "categories": [CATEGORY_SLUG, AERO_CATEGORY], "cases": payload}, indent=2, ensure_ascii=False))
        return 0

    if (args.download or args.prepare) in AERO_INPUTS:
        parser.error("Automated download and preparation cover demos 01–06. See the selected demo README for its input workflow.")

    if args.download:
        targets = CASE_ORDER if args.download == "all" else (args.download,)
        out = [download_official_input(cid) for cid in targets]
        print(json.dumps({"status": "ok", "downloads": out}, indent=2, ensure_ascii=False))
        return 0

    if args.prepare:
        targets = CASE_ORDER if args.prepare == "all" else (args.prepare,)
        LIVE_RUN_ROOT.mkdir(parents=True, exist_ok=True)
        prepared = []
        for cid in targets:
            meta = PYFLUENT_CASES[cid]
            spec_filename = "mesh_spec.json" if (args.stage == "mesh" and meta.has_mesh_spec) else "spec.json"
            cache_dir = DOWNLOAD_CACHE_ROOT / cid
            official_file = None
            for cand_name in (meta.download_filename_windows, meta.download_filename_other):
                cand = cache_dir / cand_name
                if cand.is_file():
                    official_file = cand
                    break
            proj = prepare_case_project(LIVE_RUN_ROOT, cid, official_file=official_file, spec_filename=spec_filename)
            run_info = prepare_live_run(proj, decision=f"Live PyFluent demo {cid} ({args.stage})")
            prepared.append(
                {
                    "case_id": cid,
                    "stage": args.stage,
                    "spec_filename": spec_filename,
                    "project_dir": str(proj),
                    "source_origin": "official_downloaded" if official_file else "offline_stub",
                    "official_file": str(official_file) if official_file else None,
                    **run_info,
                }
            )
        print(json.dumps({"status": "pending-human", "runs": prepared}, indent=2, ensure_ascii=False))
        return 0

    if args.verify_existing:
        from demo.replay_live import replay_archive
        res = replay_archive(args.archive_root)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["overall_verdict"] == "EVIDENCE-COMPLETE" else 1

    out = run_all_offline()
    print(json.dumps({key: out[key] for key in ("status", "category", "categories", "case_count", "summary_path")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
