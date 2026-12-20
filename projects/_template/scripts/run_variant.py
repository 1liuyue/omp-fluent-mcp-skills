"""Thin project-local driver skeleton for resuming one verified Case/Data variant.

Copy and customize only physics-specific parameters (node path, value, target,
reason, stop criteria). Never hardcode machine paths, license endpoints, or
cross-project imports.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from omp_platform.memory_store import resolve_pack
from omp_platform.project_inputs import resolve_case_pair


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True, help="Project dir or project.json path.")
    parser.add_argument("--pair-id", required=True, help="Declared pair_id in project.json inputs.")
    parser.add_argument("--run-dir", type=Path, required=True, help="Prepared run directory (via init_run).")
    parser.add_argument("--time-model", choices=("steady", "transient"), default="steady")
    parser.add_argument("--max-tokens", type=int, default=800)
    parser.add_argument(
        "--verify-sha256",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Verify declared Case/Data SHA-256 digests before use (default: enabled).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Resolve inputs and memory pack without launching Fluent.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    pair = resolve_case_pair(args.project, args.pair_id, verify_sha256=args.verify_sha256)
    memory_pack = resolve_pack({"stage": "solve", "time_model": args.time_model}, max_tokens=args.max_tokens)
    summary = {
        "mode": "dry-run" if args.dry_run else "ready",
        "run_dir": str(args.run_dir),
        "pair_id": pair["pair_id"],
        "case": pair["case"]["path"],
        "data": pair["data"]["path"],
        "memory_status": memory_pack["status"],
        "memory_tokens": memory_pack["estimated_tokens"],
        "memory_refs": memory_pack["refs"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0
    # When executing live: open GuardedFluentRun(args.run_dir, ...), call
    # guard.launch_fluent(), then guard.resume_variant(args.project, args.pair_id, ...).
    raise SystemExit("Customize live GuardedFluentRun parameters before running without --dry-run.")


if __name__ == "__main__":
    raise SystemExit(main())
