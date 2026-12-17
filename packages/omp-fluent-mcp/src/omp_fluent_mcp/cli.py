"""Unified CLI entrypoint (``omp-fluent``) for ``omp-fluent-mcp``."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from . import __version__
from ._resources import checks_dir, contracts_dir, data_dir, render_dir


def _cmd_info(_args: argparse.Namespace) -> int:
    payload = {
        "package": "omp-fluent-mcp",
        "version": __version__,
        "data_dir": str(data_dir()),
        "contracts_dir": str(contracts_dir()),
        "checks_dir": str(checks_dir()),
        "render_dir": str(render_dir()),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_validate_run(args: argparse.Namespace) -> int:
    from omp_platform.checks import validate_run

    return int(validate_run.main(list(args.extra)))


def _cmd_init_run(args: argparse.Namespace) -> int:
    from omp_platform.checks import init_run

    return int(init_run.main(list(args.extra)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omp-fluent",
        description="Ansys Fluent 2024 R2 (v242) MCP toolkit CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="Print installed package paths and version.")
    p_info.set_defaults(func=_cmd_info)

    p_val = sub.add_parser("validate-run", help="Validate a Fluent run directory.")
    p_val.add_argument("extra", nargs=argparse.REMAINDER)
    p_val.set_defaults(func=_cmd_validate_run)

    p_init = sub.add_parser("init-run", help="Initialize a Fluent run directory.")
    p_init.add_argument("extra", nargs=argparse.REMAINDER)
    p_init.set_defaults(func=_cmd_init_run)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
