"""Unified CLI entrypoint (``omp-fluent``) for ``omp-fluent-mcp``."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from . import __version__
from ._resources import checks_dir, contracts_dir, data_dir, render_dir
from .config import DEFAULT_DISTRIBUTED_POLICY, DEFAULT_DISTRIBUTED_TOOL_PROFILE, VALID_TOOL_PROFILES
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
    try:
        report = run_setup(
            ansys_root=args.ansys_root,
            workspace=args.workspace,
            profile_dir=args.profile_dir,
            license_file=args.license_file,
            policy=args.policy,
            tool_profile=args.tool_profile,
            dpf_python=args.dpf_python,
            workbench_python=args.workbench_python,
            pvpython=args.pvpython,
            clear_fields=args.clear or None,
            reset=args.reset,
            dry_run=args.dry_run,
            config_path=Path(args.config) if args.config else None,
            allow_missing_ansys=args.allow_missing_ansys,
        )
    except ValueError as exc:
        report = {"status": "FAIL", "error": str(exc)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("status") in {"OK", "DEGRADED"} else 2


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(config_path=Path(args.config) if args.config else None, target=args.target,
                        handshake=args.handshake, server=args.server)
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
    if args.client == "codex":
        key, entry = next(iter(doc["mcpServers"].items()))
        lines = [f"[mcp_servers.{key}]", "command = " + json.dumps(entry["command"], ensure_ascii=False),
                 "args = " + json.dumps(entry.get("args", []), ensure_ascii=False),
                 f"[mcp_servers.{key}.env]"]
        lines.extend(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in entry["env"].items())
        rendered = "\n".join(lines) + "\n"
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with out_path.open("x", encoding="utf-8") as stream:
                stream.write(rendered)
        except FileExistsError:
            print("Existing configuration preserved. Print and merge the service entry.", file=sys.stderr)
            return 2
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


def _cmd_audit_legacy_run(args: argparse.Namespace) -> int:
    from omp_platform.light_audit import audit_legacy_run, write_legacy_audit

    report = audit_legacy_run(args.run_dir)
    if args.write:
        report["written"] = str(write_legacy_audit(args.run_dir, report))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_compile_flow(args: argparse.Namespace) -> int:
    from omp_platform.scenario_dsl import compile_scenario_flow

    text = args.file.read_text(encoding="utf-8")
    report = compile_scenario_flow(
        text,
        run_dir=str(args.run_dir),
        revision=args.revision,
        idempotency_key=args.idempotency_key,
        step_id=args.step_id,
        capability=args.capability,
        write_scope=args.write_scope,
        reason=args.reason,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("status") == "ok" else 2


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
    p_setup.add_argument("--policy", choices=("standard", "strict"), default=None, help="Omit to keep the existing policy (or default on first setup).")
    p_setup.add_argument("--tool-profile", choices=sorted(VALID_TOOL_PROFILES), default=None, help="Omit to keep the existing tool profile (or default on first setup).")
    p_setup.add_argument("--dpf-python", default=None, help="Optional DPF venv python executable; omit to preserve.")
    p_setup.add_argument("--workbench-python", default=None, help="Optional Workbench venv python executable; omit to preserve.")
    p_setup.add_argument("--pvpython", default=None, help="Optional ParaView pvpython executable; omit to preserve.")
    p_setup.add_argument(
        "--clear",
        action="append",
        choices=sorted(
            ("license", "license-file", "dpf-python", "workbench-python", "pvpython", "profile-manifest")
        ),
        default=None,
        help="Explicitly clear one optional reference field (repeatable).",
    )
    p_setup.add_argument("--reset", action="store_true", help="Ignore the existing config and rebuild from defaults plus explicit options.")
    p_setup.add_argument("--dry-run", action="store_true", help="Show the redacted config diff without writing files or creating directories.")
    p_setup.add_argument("--config", default=None, help="Override config.toml path.")
    p_setup.add_argument("--allow-missing-ansys", action="store_true", help="Write config even when Ansys v242 is not installed (offline-only machine).")
    p_setup.set_defaults(func=_cmd_setup)

    p_doc = sub.add_parser("doctor", help="Check Ansys v242, license, profile, workspace, and optional extras.")
    p_doc.add_argument("--config", default=None, help="Override config.toml path.")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report.")
    p_doc.add_argument("--target", choices=("live", "offline"), default="live")
    p_doc.add_argument("--handshake", action="store_true")
    p_doc.add_argument("--server", choices=("pyfluent-compat", "toolkit"), default="pyfluent-compat")
    p_doc.set_defaults(func=_cmd_doctor)

    p_mcp = sub.add_parser("mcp-config", help="Generate client-ready MCP JSON config with absolute paths.")
    p_mcp.add_argument("--client", choices=("antigravity", "claude", "vscode", "codex"), default="antigravity")
    p_mcp.add_argument("--server", choices=("pyfluent-compat", "toolkit"), default="pyfluent-compat")
    p_mcp.add_argument("--policy", choices=("standard", "strict"), default=None)
    p_mcp.add_argument("--tool-profile", choices=sorted(VALID_TOOL_PROFILES), default=None)
    p_mcp.add_argument("--config", default=None, help="Override config.toml path.")
    p_mcp.add_argument("--out", default=None, help="Create a new JSON or Codex TOML file instead of printing.")
    p_mcp.set_defaults(func=_cmd_mcp_config)

    p_val = sub.add_parser("validate-run", help="Validate a Fluent run directory.")
    p_val.add_argument("extra", nargs=argparse.REMAINDER)
    p_val.set_defaults(func=_cmd_validate_run)

    p_init = sub.add_parser("init-run", help="Initialize a Fluent run directory.")
    p_init.add_argument("extra", nargs=argparse.REMAINDER)
    p_init.set_defaults(func=_cmd_init_run)

    p_audit = sub.add_parser(
        "audit-legacy-run",
        help="Write a truthful non-destructive sidecar audit for legacy or light-policy run evidence.",
    )
    p_audit.add_argument("run_dir", type=Path, help="Run directory containing .evidence/run.json (or legacy run.json).")
    p_audit.add_argument("--write", action="store_true", help="Write legacy_audit.json next to run evidence.")
    p_audit.set_defaults(func=_cmd_audit_legacy_run)

    p_flow = sub.add_parser(
        "compile-flow",
        help="Compile a compact scenario flow into a canonical apply_cfd_transaction request (offline).",
    )
    p_flow.add_argument("file", type=Path, help="Flow DSL file to compile.")
    p_flow.add_argument("--run-dir", required=True, help="Run directory for the generated request.")
    p_flow.add_argument("--revision", type=int, default=None, help="Optional expected run revision.")
    p_flow.add_argument("--idempotency-key", default=None, help="Optional idempotency key.")
    p_flow.add_argument("--step-id", default=None, help="Optional step id (default execute_solve).")
    p_flow.add_argument("--capability", default=None, help="Optional capability (default fluent-write).")
    p_flow.add_argument("--write-scope", default=None, help="Optional write scope (default solution).")
    p_flow.add_argument("--reason", default=None, help="Optional human reason for the transaction.")
    p_flow.set_defaults(func=_cmd_compile_flow)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(argv) if argv is not None else sys.argv[1:]
    if raw and raw[0] in {"init-run", "validate-run"}:
        if raw[0] == "init-run":
            from omp_platform.checks import init_run

            return int(init_run.main(raw[1:]))
        from omp_platform.checks import validate_run

        return int(validate_run.main(raw[1:]))
    parser = build_parser()
    args = parser.parse_args(raw)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
