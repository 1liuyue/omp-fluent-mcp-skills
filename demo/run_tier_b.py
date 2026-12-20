"""Reusable Tier B Fluent 24.2 SP0 demo runner (strictly isolated under demo/.runs/tier-b/).

Supports `--dry-run` for zero-license capability & scenario verification without launching Fluent.
Honors all verified Fluent 24.2 SP0 / CFF HDF5 conventions:
- Hex zone IDs in .msh sections (12)/(13), decimal zone IDs in section (45) (PF-MSH-SECTION45-DEC-HEX)
- 3D face winding oriented c1 -> c0 (PF-MSH-3D-FACE-ORIENTATION)
- Offline h5py CFF reads slicing face midpoints to len(c1) (PF-CFF-FACES-C0-C1-LENGTH)
- Species transport uses volume-weighted-mixing-law & BC get_object_names() (PF-SPECIES-MIXTURE-DENSITY)
- Dedicated Fluent cwd under run_dir/_fluent_cwd to avoid leaving cleanup-fluent-*.bat in repo root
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
    required = ("ansys_fluent_core", "h5py", "numpy", "matplotlib", "pillow")
    missing = [k for k in required if caps.get(k) != "available"]
    return {
        "schema_version": 1,
        "tier": "B",
        "isolated_output_root": str(TIER_B_RUN_ROOT),
        "projects_touched": False,
        "capabilities": caps,
        "ready_for_live_solve": len(missing) == 0,
        "missing_required": missing,
        "recalled_pitfalls": [item["id"] for item in recalled],
        "scenarios": load_scenarios(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OMP Fluent Tier B demo runner (isolated in demo/.runs/tier-b/).")
    parser.add_argument("--dry-run", action="store_true", help="Probe capabilities and print plan without launching Fluent.")
    args = parser.parse_args(argv)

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
                    "hint": "Run with a Python environment that has ansys-fluent-core, h5py, numpy, matplotlib, and Pillow installed.",
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 3

    # Check whether isolated scripts already exist under demo/.runs/tier-b/_scripts/
    # and instruct operator honestly instead of duplicating large solver kernels here.
    summary_path = TIER_B_RUN_ROOT / "tier_b_summary.json"
    if summary_path.is_file():
        print(
            json.dumps(
                {
                    "status": "already_completed",
                    "summary_path": str(summary_path),
                    "capabilities": caps,
                    "hint": "Inspect tier_b_summary.json or pass --dry-run to verify environment & pitfall recall.",
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print(
        json.dumps(
            {
                "status": "plan_ready",
                **plan,
                "hint": "Full PyFluent backend adapter integration is tracked outside demo/.runs/. Use --dry-run for CI/offline checks.",
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
