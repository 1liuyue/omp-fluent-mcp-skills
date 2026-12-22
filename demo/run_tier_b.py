"""Reusable Tier B Fluent 24.2 SP0 demo runner (strictly isolated under demo/.runs/tier-b/).

Modes:
- `--dry-run`: zero-license capability probe, backend status check, and pitfall recall preview.
- `--verify-existing`: zero-license offline HDF5 verification using `omp_platform.post.cff_reader`
  against already solved B01/B02 `.cas.h5`/`.dat.h5` artifacts under `demo/.runs/tier-b/`.
- Default: reports dependency readiness only. Never treats an existing summary as a live run.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from omp_platform.memory import MemoryStore
from omp_platform.post import load_cff_fields, read_cff_sv_y
from omp_platform.store import sha256_file
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends import create_backend
from omp_platform.post.cff_pair import species_order

TIER_B_SPEC_ROOT = REPO_ROOT / "demo" / "tier-b"
TIER_B_RUN_ROOT = REPO_ROOT / "demo" / ".runs" / "tier-b"


def _probe_module(mod_name: str) -> bool:
    try:
        return importlib.util.find_spec(mod_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def probe_capabilities() -> dict[str, str]:
    """Honestly probe optional runtime dependencies required for Tier B execution."""
    mods = {
        "ansys_fluent_core": "ansys.fluent.core",
        "h5py": "h5py",
        "numpy": "numpy",
        "matplotlib": "matplotlib",
        "pillow": "PIL",
        "pyvista": "pyvista",
        "gmsh": "gmsh",
    }
    return {k: ("available" if _probe_module(v) else "unavailable") for k, v in mods.items()}


def load_scenarios() -> dict[str, dict[str, Any]]:
    cases = (
        "01-laminar-channel-exact",
        "02-mixing-elbow-species",
        "03-figures-suite",
    )
    out: dict[str, dict[str, Any]] = {}
    for cid in cases:
        spec_path = TIER_B_SPEC_ROOT / cid / "scenario.json"
        out[cid] = json.loads(spec_path.read_text(encoding="utf-8"))
    return out


def build_plan(caps: dict[str, str]) -> dict[str, Any]:
    mem = MemoryStore(REPO_ROOT / "memory")
    recalled = mem.recall_pitfalls(
        error_text="backflow species mass fraction SV_Y 2D VTK CFF",
        top_k=4,
    )
    bk = create_backend("auto")
    required = ("ansys_fluent_core", "h5py", "numpy", "matplotlib", "pillow")
    missing = [k for k in required if caps.get(k) != "available"]
    return {
        "schema_version": 1,
        "tier": "B",
        "isolated_output_root": str(TIER_B_RUN_ROOT),
        "projects_touched": False,
        "backend_name": bk.backend_name,
        "backend_status": bk.backend_status,
        "capabilities": caps,
        "ready_for_live_solve": len(missing) == 0,
        "missing_required": missing,
        "recalled_pitfalls": [item["id"] for item in recalled],
        "scenarios": load_scenarios(),
    }


def _channel_metrics(scenario, receipt, case, data, reference=None):
    import numpy as np

    from_dir = reference or TIER_B_SPEC_ROOT / scenario["case_id"] / "expected"
    ref = json.loads((from_dir / "reference.json").read_text(encoding="utf-8"))
    h = scenario["geometry"]["H_m"]
    mean = scenario["boundary_conditions"]["inlet_mean_velocity_m_s"]
    gradient = -12 * scenario["fluid"]["viscosity_pa_s"] * mean / h**2
    if not (math.isclose(ref["dp_dx_pa_per_m"], gradient) and math.isclose(ref["u_max_m_s"], 1.5 * mean)):
        raise ValueError("scenario_reference_mismatch")
    field = load_cff_fields(case, data, field_names=("SV_U", "SV_P"))
    u, p = (field["fields"][k].reshape(-1) for k in ("SV_U", "SV_P"))
    x, y = field["centroids"].T
    if not x.size or not all(a.shape == x.shape and np.isfinite(a).all() for a in (x, y, u, p)):
        raise ValueError("invalid_channel_fields")
    validation = scenario["validation"]
    lo, hi = validation["pressure_window_m"]
    target = validation["profile_x_m"]
    if not x.min() <= target <= x.max():
        raise ValueError("profile_outside_mesh")
    station = x[np.argmin(abs(x - target))]
    section = np.isclose(x, station, rtol=0, atol=1e-10)
    exact = 1.5 * mean * (1 - (2 * y[section] / h)**2)
    if section.sum() < 2 or not np.linalg.norm(exact):
        raise ValueError("incomplete_velocity_profile")
    center = (x >= lo) & (x <= hi) & np.isclose(abs(y), abs(y).min())
    if np.unique(x[center]).size < 2:
        raise ValueError("incomplete_pressure_window")
    slope = float(np.polyfit(x[center], p[center], 1)[0])
    flow = receipt["mass_flow"]
    incoming, outgoing = flow["inlet_kg_s"], flow["outlet_kg_s"]
    if not incoming > 0 or not outgoing < 0:
        raise ValueError("invalid_channel_flow_direction")
    return {
        "u_max_rel_err": abs(float(u[section].max()) / ref["u_max_m_s"] - 1),
        "dp_dx_rel_err": abs(slope / gradient - 1),
        "profile_l2_rel_err": float(np.linalg.norm(u[section] - exact) / np.linalg.norm(exact)),
        "mass_balance_rel_err": abs(incoming + outgoing) / incoming,
    }


def _mixing_metrics(scenario, receipt, case, data):
    import h5py
    with h5py.File(case, 'r') as h5:
        names = species_order(h5, scenario['validation']['material'])
    species = scenario['validation']['tracked_species']
    if receipt['tracked_species'] != species:
        raise ValueError('Species evidence mismatch')
    sv = read_cff_sv_y(data, species_index=names.index(species))
    if not (sv["finite_count"] == sv["total_count"] == receipt["mesh_stats"]["n_cells"]
            and sv["total_count"] > 0 and 0 <= sv["min"] <= sv["max"] <= 1):
        raise ValueError("invalid_species_field")
    flows, fractions = receipt["mass_balance"], receipt["species_balance"]
    incoming, injected = 0.0, 0.0
    for name, config in scenario["inlets"].items():
        mass = flows[f"mf_{name}_kg_s"]
        fraction = fractions[f"y0_{name}"]
        if not mass > 0 or not math.isclose(fraction, config["species_0_mass_fraction"], abs_tol=1e-9):
            raise ValueError(f"invalid_inlet:{name}")
        incoming += mass
        injected += mass * fraction
    outgoing, mixed = flows["mf_outlet_kg_s"], fractions["y0_outlet_massavg"]
    if not (injected > 0 and outgoing < 0 and 0 <= mixed <= 1):
        raise ValueError("invalid_species_flux")
    return {
        "mass_balance_rel_err": abs(incoming + outgoing) / incoming,
        "species_balance_rel_err": abs(injected + outgoing * mixed) / injected,
    }


def verify_existing_runs() -> dict[str, Any]:
    """Read fields and hash-matched historical flux reports, not their pass flags."""
    results = {}
    for cid, prefix, extractor, limits in (
        ("01-laminar-channel-exact", "b01", _channel_metrics,
         {"u_max_rel_err": "u_max_rel_err_max", "dp_dx_rel_err": "dp_dx_rel_err_max"}),
        ("02-mixing-elbow-species", "b02", _mixing_metrics,
         {"species_balance_rel_err": "species_balance_rel_tol"}),
    ):
        base = TIER_B_SPEC_ROOT / cid
        run = TIER_B_RUN_ROOT / cid
        try:
            scenario = json.loads((base / "scenario.json").read_text(encoding="utf-8"))
            tol = json.loads((base / "expected" / "tolerances.json").read_text(encoding="utf-8"))
            receipt = json.loads((run / f"{prefix}_summary.json").read_text(encoding="utf-8"))
            if receipt["case_id"] != cid or scenario["case_id"] != cid:
                raise ValueError("case_id_mismatch")
            artifacts = receipt["artifacts"]
            paths = []
            for kind in ("cas", "dat"):
                name = Path(artifacts[f"{kind}_h5"].replace("\\", "/")).name
                path = run / "solve" / "final" / name
                if sha256_file(path) != artifacts[f"{kind}_sha256"]:
                    raise ValueError(f"{kind}_hash_mismatch")
                paths.append(path)
            metrics = extractor(scenario, receipt, *paths)
            limits["mass_balance_rel_err"] = "mass_balance_rel_tol"
            if not all(math.isfinite(v) for v in metrics.values()):
                raise ValueError("non_finite_metric")
            passed = all(metrics[key] <= tol[limit] for key, limit in limits.items())
            results[cid] = {"verdict": (Verdict.EVIDENCE_COMPLETE if passed else Verdict.FAIL).value,
                            "metrics": metrics, "flux_source": f"{prefix}_summary.json"}
        except (FileNotFoundError, KeyError, NotImplementedError) as exc:
            results[cid] = {"verdict": Verdict.UNKNOWN.value, "reason": str(exc)}
        except (OSError, ValueError, IndexError, TypeError, ZeroDivisionError) as exc:
            results[cid] = {"verdict": Verdict.FAIL.value, "reason": str(exc)}
    overall = next(v.value for v in (Verdict.FAIL, Verdict.UNKNOWN, Verdict.EVIDENCE_COMPLETE)
                   if any(row["verdict"] == v.value for row in results.values()))
    return {"schema_version": 2, "mode": "verify_existing", "live_solve": False,
            "overall_verdict": overall, "cases": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OMP Fluent Tier B demo runner (isolated in demo/.runs/tier-b/).")
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--prepare', action='store_true', help='New inputs, runs and pending grant proposals only')
    group.add_argument('--prepare-variant', action='store_true', help='Prepare renamed zones and a different grid')
    group.add_argument('--live', type=Path, metavar='RUN', help='Execute one approved, fresh qualification run')
    group.add_argument("--dry-run", action="store_true", help="Probe capabilities and print plan without launching Fluent.")
    group.add_argument(
        "--verify-existing",
        action="store_true",
        help="Offline h5py verification of existing B01/B02 CFF artifacts via omp_platform.post.cff_reader.",
    )
    args = parser.parse_args(argv)

    if args.prepare or args.prepare_variant or args.live:
        if __package__:
            from .tier_b_live import prepare, live
        else:
            from tier_b_live import prepare, live
        try:
            report = live(args.live) if args.live else prepare(args.prepare_variant)
        except (ValueError, RuntimeError, KeyError, OSError) as exc:
            print(json.dumps({'status': 'blocked', 'reason': str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(bool(args.live) and report['verdict'] != Verdict.EVIDENCE_COMPLETE.value)

    if args.verify_existing:
        rep = verify_existing_runs()
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep["overall_verdict"] == Verdict.EVIDENCE_COMPLETE.value else 1

    caps = probe_capabilities()
    plan = build_plan(caps)

    if args.dry_run:
        print(json.dumps({"status": "dry_run", **plan}, indent=2, ensure_ascii=False))
        return 0

    if not plan["ready_for_live_solve"]:
        print(
            json.dumps(
                {
                    "status": "unavailable",
                    "error_code": "missing_tier_b_dependencies",
                    "missing_required": plan["missing_required"],
                    "hint": "Install isolated venv via `pip install -e .[all,dev]`.",
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 3

    print(json.dumps({"status": "plan_ready", "live_solve": False, **plan}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
