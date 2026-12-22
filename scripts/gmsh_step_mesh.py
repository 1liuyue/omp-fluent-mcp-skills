"""Universal offline Gmsh HXT + optional BoundaryLayer meshing script (method: gmsh-hxt-bl-poly).

NOTICE: Gmsh Plugin(BoundaryLayer) is distributed under AGPLv3. Review compliance before redistribution.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def build_plan(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "method_id": "gmsh-hxt-bl-poly",
        "license_notice": "Gmsh Plugin(BoundaryLayer) is AGPLv3; verify compliance before redistribution.",
        "step_path": str(Path(args.step).resolve()),
        "out_mesh": str(Path(args.out).resolve()),
        "lc_min": args.lc_min,
        "lc_max": args.lc_max,
        "boundary_layer": {
            "enabled": not args.no_bl,
            "h0": args.h0,
            "growth": args.growth,
            "total_thickness": args.total_thickness,
            "open_faces": args.open_faces,
        },
        "next_step": "Use omp-fluent mesh-build <run_dir> with a frozen gmsh-hxt-bl-poly recipe.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Universal Gmsh HXT + BoundaryLayer STEP mesher.")
    parser.add_argument("--step", required=True, help="Path to clean ASCII STEP file.")
    parser.add_argument("--out", required=True, help="Output .msh file path.")
    parser.add_argument("--lc-min", type=float, default=0.002)
    parser.add_argument("--lc-max", type=float, default=0.02)
    parser.add_argument("--h0", type=float, default=0.0005, help="First boundary layer height.")
    parser.add_argument("--growth", type=float, default=1.2, help="Boundary layer growth ratio.")
    parser.add_argument("--total-thickness", type=float, default=0.005)
    parser.add_argument("--open-faces", nargs="*", type=int, default=[], help="Surface tags excluded from BL (inlet/outlet).")
    parser.add_argument("--no-bl", action="store_true", help="Disable Plugin(BoundaryLayer).")
    parser.add_argument("--dry-run", action="store_true", help="Print meshing plan JSON without invoking Gmsh.")
    args = parser.parse_args(argv)

    if args.lc_min <= 0 or args.lc_max <= 0 or args.lc_min > args.lc_max:
        print(json.dumps({"status": "error", "error_code": "invalid_mesh_size", "message": "Require 0 < lc_min <= lc_max"}), file=sys.stderr)
        return 2
    if not args.no_bl and (args.h0 <= 0 or args.growth <= 1.0 or args.total_thickness <= 0):
        print(json.dumps({"status": "error", "error_code": "invalid_bl_params", "message": "Require h0 > 0, growth > 1.0, total_thickness > 0"}), file=sys.stderr)
        return 2

    plan = build_plan(args)
    if args.dry_run:
        print(json.dumps({"status": "dry_run", "plan": plan}, indent=2, ensure_ascii=False))
        return 0

    parser.error('Use omp-fluent mesh-build <run_dir> for 3D prism extrusion, HXT and verified Fluent conversion')


if __name__ == "__main__":
    raise SystemExit(main())
