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
        "next_step": "Run scripts/fluent_poly_ingest.py to convert tet/prism domain to polyhedra in Fluent.",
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

    step_file = Path(args.step).resolve()
    if not step_file.is_file():
        print(json.dumps({"status": "error", "error_code": "step_not_found", "path": str(step_file)}), file=sys.stderr)
        return 2

    try:
        import gmsh  # type: ignore[import-not-found]
    except ImportError:
        print(
            json.dumps(
                {
                    "status": "unavailable",
                    "error_code": "gmsh_not_installed",
                    "message": "Install gmsh in an isolated OMP_GMSH_PYTHON environment to run gmsh-hxt-bl-poly.",
                    "plan": plan,
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gmsh.initialize()
    try:
        gmsh.model.add("omp_fluid_domain")
        gmsh.model.occ.importShapes(str(step_file))
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.Algorithm3D", 10)  # HXT
        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", args.lc_min)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", args.lc_max)
        if not args.no_bl:
            all_surfaces = [tag for _dim, tag in gmsh.model.getEntities(dim=2)]
            open_set = set(args.open_faces or [])
            wall_surfaces = [t for t in all_surfaces if t not in open_set]
            f_bl = gmsh.model.mesh.field.add("BoundaryLayer")
            gmsh.model.mesh.field.setNumber(f_bl, "Size", args.h0)
            gmsh.model.mesh.field.setNumber(f_bl, "Ratio", args.growth)
            gmsh.model.mesh.field.setNumber(f_bl, "Thickness", args.total_thickness)
            if wall_surfaces:
                gmsh.model.mesh.field.setNumbers(f_bl, "SurfacesList", wall_surfaces)
            gmsh.model.mesh.field.setAsBoundaryLayer(f_bl)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(out_path))
    finally:
        gmsh.finalize()

    print(json.dumps({"status": "ok", "out_mesh": str(out_path), "plan": plan}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
