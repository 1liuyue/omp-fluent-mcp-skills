"""Inspect a proposed ingest. Live import and conversion require a frozen L2 transaction."""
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

    parser.error('Use omp-fluent mesh-build <run_dir> with a frozen gmsh-hxt-bl-poly recipe and mesh grant')


if __name__ == "__main__":
    raise SystemExit(main())
