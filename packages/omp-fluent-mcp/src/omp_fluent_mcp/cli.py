"""Unified CLI entrypoint (``omp-fluent``) for ``omp-fluent-mcp``."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from . import __version__
from ._resources import checks_dir, contracts_dir, data_dir, render_dir
from .config import DEFAULT_DISTRIBUTED_POLICY, DEFAULT_DISTRIBUTED_TOOL_PROFILE
from .setup_cli import build_mcp_config, run_doctor, run_setup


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


def _cmd_setup(args: argparse.Namespace) -> int:
    report = run_setup(
        ansys_root=args.ansys_root,
        workspace=args.workspace,
        profile_dir=args.profile_dir,
        license_file=args.license_file,
        policy=args.policy,
        tool_profile=args.tool_profile,
        dpf_python=args.dpf_python or "",
        workbench_python=args.workbench_python or "",
        pvpython=args.pvpython or "",
        config_path=Path(args.config) if args.config else None,
        allow_missing_ansys=args.allow_missing_ansys,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("status") in {"OK", "DEGRADED"} else 2


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(config_path=Path(args.config) if args.config else None)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"omp-fluent-mcp {report['version']} | overall={report['status']} | policy={report['policy_mode']} | tools={report['tool_profile']}")
        for item in report["checks"]:
            detail = item.get("detail") or item.get("root") or item.get("path") or ""
            print(f"  [{item['status']:16s}] {item['name']}: {detail}")
    return 0 if report["status"] in {"OK", "DEGRADED"} else 2


def _cmd_mcp_config(args: argparse.Namespace) -> int:
    doc = build_mcp_config(
        client=args.client,
        server=args.server,
        policy=args.policy,
        tool_profile=args.tool_profile,
        config_path=Path(args.config) if args.config else None,
    )
    rendered = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
        print(f"Wrote MCP config to {out_path}")
    else:
        print(rendered, end="")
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

    p_setup = sub.add_parser("setup", help="Detect Ansys v242 and write machine-local config.toml.")
    p_setup.add_argument("--ansys-root", default=None, help="Explicit path to Ansys v242 root.")
    p_setup.add_argument("--workspace", default=None, help="Default workspace directory for runs.")
    p_setup.add_argument("--profile-dir", default=None, help="Directory for v242 runtime profile.")
    p_setup.add_argument("--license-file", default=None, help="Optional ANSYSLMD_LICENSE_FILE value.")
    p_setup.add_argument("--policy", choices=("standard", "strict"), default=DEFAULT_DISTRIBUTED_POLICY)
    p_setup.add_argument("--tool-profile", choices=("core", "full"), default=DEFAULT_DISTRIBUTED_TOOL_PROFILE)
    p_setup.add_argument("--dpf-python", default="", help="Optional DPF venv python executable.")
    p_setup.add_argument("--workbench-python", default="", help="Optional Workbench venv python executable.")
    p_setup.add_argument("--pvpython", default="", help="Optional ParaView pvpython executable.")
    p_setup.add_argument("--config", default=None, help="Override config.toml path.")
    p_setup.add_argument("--allow-missing-ansys", action="store_true", help="Write config even when Ansys v242 is not installed (offline-only machine).")
    p_setup.set_defaults(func=_cmd_setup)

    p_doc = sub.add_parser("doctor", help="Check Ansys v242, license, profile, workspace, and optional extras.")
    p_doc.add_argument("--config", default=None, help="Override config.toml path.")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report.")
    p_doc.set_defaults(func=_cmd_doctor)

    p_mcp = sub.add_parser("mcp-config", help="Generate client-ready MCP JSON config with absolute paths.")
    p_mcp.add_argument("--client", choices=("antigravity", "claude", "vscode"), default="antigravity")
    p_mcp.add_argument("--server", choices=("pyfluent-compat", "toolkit"), default="pyfluent-compat")
    p_mcp.add_argument("--policy", choices=("standard", "strict"), default=None)
    p_mcp.add_argument("--tool-profile", choices=("core", "full"), default=None)
    p_mcp.add_argument("--config", default=None, help="Override config.toml path.")
    p_mcp.add_argument("--out", default=None, help="Write JSON to this file instead of stdout.")
    p_mcp.set_defaults(func=_cmd_mcp_config)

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
