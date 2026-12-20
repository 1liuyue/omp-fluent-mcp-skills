"""Universal Fluent polyhedra ingest script for Gmsh meshes (method: gmsh-hxt-bl-poly).

Imports an externally generated tet/prism `.msh` into Ansys Fluent solver mode and runs
`/mesh/polyhedra/convert-domain` to lift orthogonal quality before saving `.cas.h5`.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def build_ingest_plan(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "method_id": "gmsh-hxt-bl-poly",
        "input_mesh": str(Path(args.mesh).resolve()),
        "output_case": str(Path(args.out_cas).resolve()),
        "precision": args.precision,
        "cores": args.cores,
        "tui_sequence": [
            "file/read-case <input_mesh>",
            "mesh/polyhedra/convert-domain",
            "mesh/check",
            "file/write-case <output_case>",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest Gmsh .msh into Fluent and convert to polyhedra.")
    parser.add_argument("--mesh", required=True, help="Input Gmsh .msh path.")
    parser.add_argument("--out-cas", required=True, help="Output Fluent .cas.h5 path.")
    parser.add_argument("--precision", choices=("double", "single"), default="double")
    parser.add_argument("--cores", type=int, default=2)
    parser.add_argument("--dry-run", action="store_true", help="Print ingest plan JSON without launching Fluent.")
    args = parser.parse_args(argv)

    if args.cores < 1:
        print(json.dumps({"status": "error", "error_code": "invalid_cores", "message": "cores must be >= 1"}), file=sys.stderr)
        return 2

    plan = build_ingest_plan(args)
    if args.dry_run:
        print(json.dumps({"status": "dry_run", "plan": plan}, indent=2, ensure_ascii=False))
        return 0

    mesh_path = Path(args.mesh).resolve()
    if not mesh_path.is_file():
        print(json.dumps({"status": "error", "error_code": "mesh_not_found", "path": str(mesh_path)}), file=sys.stderr)
        return 2

    try:
        import ansys.fluent.core as pyfluent  # type: ignore[import-not-found]
    except ImportError:
        print(
            json.dumps(
                {
                    "status": "unavailable",
                    "error_code": "pyfluent_not_installed",
                    "message": "Install optional `[fluent]` extra to run Fluent polyhedra ingest.",
                    "plan": plan,
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    out_cas = Path(args.out_cas).resolve()
    out_cas.parent.mkdir(parents=True, exist_ok=True)
    solver = pyfluent.launch_fluent(
        mode="solver",
        precision=args.precision,
        processor_count=args.cores,
        ui_mode="no_gui",
    )
    try:
        solver.settings.file.read_mesh(file_name=str(mesh_path))
        solver.tui.mesh.polyhedra.convert_domain()
        solver.tui.mesh.check()
        solver.settings.file.write_case(file_name=str(out_cas))
    finally:
        solver.exit()

    print(json.dumps({"status": "ok", "output_case": str(out_cas), "plan": plan}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
