"""Reusable Tier B Fluent 24.2 SP0 demo runner (strictly isolated under demo/.runs/tier-b/).

Modes:
- `--dry-run`: zero-license capability probe, backend status check, and pitfall recall preview.
- `--verify-existing`: zero-license offline HDF5 verification using `omp_platform.post.cff_reader`
  against already solved B01/B02 `.cas.h5`/`.dat.h5` artifacts under `demo/.runs/tier-b/`.
- Default: verifies environment readiness via `create_backend('pyfluent')` without silent fake fallback.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from omp_platform.memory import MemoryStore
from omp_platform.post import load_cff_fields, read_cff_sv_y
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends import create_backend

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


def verify_existing_runs() -> dict[str, Any]:
    """Zero-license offline HDF5 verification using shared `omp_platform.post.cff_reader`."""
    results: dict[str, Any] = {}
    all_ok = True

    b01_cas = TIER_B_RUN_ROOT / "01-laminar-channel-exact" / "solve" / "final" / "b01_channel.cas.h5"
    b01_dat = TIER_B_RUN_ROOT / "01-laminar-channel-exact" / "solve" / "final" / "b01_channel.dat.h5"
    if b01_cas.is_file() and b01_dat.is_file():
        b01_fields = load_cff_fields(b01_cas, b01_dat, field_names=("SV_U", "SV_P"))
        u_arr = b01_fields["fields"]["SV_U"].reshape(-1)
        cent = b01_fields["centroids"]
        x_c = cent[:, 0]
        target_x = float(x_c[np.argmin(np.abs(x_c - 0.70))])
        sl_mask = np.abs(x_c - target_x) < 0.0025
        u_max_slice = float(u_arr[sl_mask].max())
        u_rel_err = abs(u_max_slice - 0.075) / 0.075
        b01_ok = u_rel_err <= 0.01 and int(np.isnan(u_arr).sum()) == 0
        all_ok = all_ok and b01_ok
        results["01-laminar-channel-exact"] = {
            "verdict": Verdict.EVIDENCE_COMPLETE.value if b01_ok else Verdict.FAIL.value,
            "n_cells": b01_fields["n_cells"],
            "centroid_shape": list(cent.shape),
            "slice_x_m": target_x,
            "u_max_slice_m_s": round(u_max_slice, 6),
            "u_max_rel_err": u_rel_err,
        }
    else:
        all_ok = False
        results["01-laminar-channel-exact"] = {"verdict": Verdict.UNKNOWN.value, "reason": "missing_cas_or_dat"}

    b02_dat = TIER_B_RUN_ROOT / "02-mixing-elbow-species" / "solve" / "final" / "b02_mixing_elbow.dat.h5"
    if b02_dat.is_file():
        sv_y = read_cff_sv_y(b02_dat, species_index=0)
        b02_ok = sv_y["nan_count"] == 0 and sv_y["inf_count"] == 0 and (sv_y["max"] or 0.0) > 0.9
        all_ok = all_ok and b02_ok
        results["02-mixing-elbow-species"] = {
            "verdict": Verdict.EVIDENCE_COMPLETE.value if b02_ok else Verdict.FAIL.value,
            "shape": sv_y["shape"],
            "finite_count": sv_y["finite_count"],
            "nan_count": sv_y["nan_count"],
            "inf_count": sv_y["inf_count"],
            "sp0_min": sv_y["min"],
            "sp0_max": sv_y["max"],
            "sp0_mean": sv_y["mean"],
        }
    else:
        all_ok = False
        results["02-mixing-elbow-species"] = {"verdict": Verdict.UNKNOWN.value, "reason": "missing_dat"}

    return {
        "schema_version": 1,
        "mode": "verify_existing",
        "overall_verdict": Verdict.EVIDENCE_COMPLETE.value if all_ok else Verdict.FAIL.value,
        "cases": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OMP Fluent Tier B demo runner (isolated in demo/.runs/tier-b/).")
    parser.add_argument("--dry-run", action="store_true", help="Probe capabilities and print plan without launching Fluent.")
    parser.add_argument(
        "--verify-existing",
        action="store_true",
        help="Offline h5py verification of existing B01/B02 CFF artifacts via omp_platform.post.cff_reader.",
    )
    args = parser.parse_args(argv)

    if args.verify_existing:
        global np
        import numpy as np  # noqa: PLC0415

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

    summary_path = TIER_B_RUN_ROOT / "tier_b_summary.json"
    if summary_path.is_file():
        print(
            json.dumps(
                {
                    "status": "already_completed",
                    "summary_path": str(summary_path),
                    "backend_name": plan["backend_name"],
                    "backend_status": plan["backend_status"],
                    "capabilities": caps,
                    "hint": "Pass --verify-existing for zero-license CFF re-check or --dry-run for capability probe.",
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print(json.dumps({"status": "plan_ready", **plan}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
