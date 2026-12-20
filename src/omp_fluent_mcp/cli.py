"""Unified CLI entrypoint (`omp-fluent`) — M0 walking skeleton."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Sequence

from omp_platform.post import build_offline_report
from omp_platform.store import RunStore
from pyfluent_mcp_compat.server import OmpMcpServer

from . import __version__
from .config import load_config, merge_update_config


def _probe_module(mod_name: str) -> str:
    try:
        return "available" if importlib.util.find_spec(mod_name) is not None else "unavailable"
    except (ModuleNotFoundError, ValueError):
        return "unavailable"


def run_doctor(*, config_path: Path | None = None) -> dict[str, object]:
    cfg = load_config(config_path)
    ansys_root = cfg.ansys_root or os.environ.get("AWP_ROOT242")
    pvpython_bin = cfg.pvpython or shutil.which("pvpython")
    freecad_bin = cfg.freecad_exe or shutil.which("freecadcmd")
    checks = [
        {"name": "python", "status": "OK", "detail": sys.version.split()[0]},
        {"name": "sqlite3", "status": "OK", "detail": _probe_module("sqlite3")},
        {"name": "mcp_sdk", "status": _probe_module("mcp"), "detail": "official mcp Python SDK"},
        {"name": "pydantic", "status": _probe_module("pydantic"), "detail": "Pydantic v2 contracts"},
        {"name": "ansys_fluent_core", "status": _probe_module("ansys.fluent.core"), "detail": "optional [fluent]"},
        {"name": "pyvista", "status": _probe_module("pyvista"), "detail": "optional [figures]"},
        {
            "name": "ansys_v242_root",
            "status": "available" if ansys_root else "unavailable",
            "detail": "config.toml or AWP_ROOT242 env var",
        },
        {
            "name": "paraview_pvpython",
            "status": "available" if pvpython_bin else "unavailable",
            "detail": "optional ParaView pvpython (config.toml or PATH)",
        },
        {
            "name": "freecad_cmd",
            "status": "available" if freecad_bin else "unavailable",
            "detail": "optional FreeCAD headless CLI (config.toml or PATH)",
        },
    ]
    # Core offline capability works without Fluent; missing optional adapters report DEGRADED, never FAIL
    fluent_ready = any(c["name"] == "ansys_v242_root" and c["status"] == "available" for c in checks)
    overall = "OK" if fluent_ready else "DEGRADED"
    return {
        "schema_version": 1,
        "package": "omp-fluent-mcp",
        "version": __version__,
        "overall": overall,
        "checks": checks,
    }


def run_walk_m0(run_dir: Path) -> dict[str, object]:
    """Execute the complete M0 vertical slice end-to-end on the offline fake backend."""
    doc = run_doctor()
    srv = OmpMcpServer()
    srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "M0 vertical slice verification"})
    srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "frame"})
    proposed = srv.call_tool("grant_manage", {"run_dir": str(run_dir), "action": "propose", "scope": "write-approved"})

    # Out-of-band human approval via RunStore (cannot be performed via MCP)
    store = RunStore(run_dir)
    approved = store.approve_grant_oob(nonce=str(proposed["challenge_nonce"]), grantor="m0-operator")

    conn = srv.call_tool("connect", {})
    before = srv.backend.read_state()
    srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
    patch = {"inlet_velocity_m_s": 2.5, "iterations": 10}
    preview = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
    tx_res = srv.call_tool(
        "cfd_transaction",
        {
            "run_dir": str(run_dir),
            "dry_run": False,
            "idempotency_key": "m0-tx-001",
            "patch": patch,
            "preview_sha256": preview["preview_sha256"],
        },
    )
    saved = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "save_reload"})
    disc = srv.call_tool("disconnect", {})
    srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
    report = srv.call_tool("report_build", {"run_dir": str(run_dir)})
    return {
        "schema_version": 1,
        "doctor_overall": doc["overall"],
        "grant": approved,
        "connected": conn,
        "before_state": before,
        "transaction": tx_res,
        "save_reload": saved,
        "disconnected": disc,
        "report": report,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omp-fluent", description="OMP Fluent unified CLI (v4.2).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check runtime environment and optional external adapters.")
    p_doc.add_argument("--json", action="store_true", dest="as_json")
    p_doc.add_argument("--config-path", type=Path, default=None)

    p_cfg = sub.add_parser("config", help="Merge-safe machine-local config.toml administration.")
    p_cfg.add_argument("--config-path", type=Path, default=None)
    p_cfg.add_argument("--ansys-root", default=None)
    p_cfg.add_argument("--license-file", default=None)
    p_cfg.add_argument("--profile-dir", default=None)
    p_cfg.add_argument("--workspace-root", default=None)
    p_cfg.add_argument("--pvpython", default=None)
    p_cfg.add_argument("--freecad-exe", default=None)
    p_cfg.add_argument("--clear", action="append", default=[], dest="clear_fields")
    p_cfg.add_argument("--reset", action="store_true")
    p_cfg.add_argument("--dry-run", action="store_true")

    p_init = sub.add_parser("init-run", help="Initialize a SQLite-backed run directory.")
    p_init.add_argument("run_dir", type=Path)
    p_init.add_argument("--decision", required=True)

    p_grant = sub.add_parser("grant", help="Out-of-band Permission Grant administration.")
    grant_sub = p_grant.add_subparsers(dest="grant_cmd", required=True)
    p_ga = grant_sub.add_parser("approve", help="Approve a pending grant using its challenge_nonce.")
    p_ga.add_argument("run_dir", type=Path)
    p_ga.add_argument("--nonce", required=True)
    p_ga.add_argument("--grantor", required=True)

    p_rec = sub.add_parser("recover-tx", help="Explicitly reconcile an unknown-interrupted transaction.")
    p_rec.add_argument("run_dir", type=Path)
    p_rec.add_argument("--tx", required=True)
    p_rec.add_argument("--resolution", choices=("rollback-verified", "mark-aborted", "reconciled"), required=True)
    p_rec.add_argument("--operator", required=True)

    p_rep = sub.add_parser("build-report", help="Generate offline Markdown evidence report.")
    p_rep.add_argument("run_dir", type=Path)

    p_m0 = sub.add_parser("walk-m0", help="Run the M0 vertical slice end-to-end on the fake backend.")
    p_m0.add_argument("run_dir", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        rep = run_doctor(config_path=args.config_path)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    if args.command == "config":
        updates = {
            "ansys_root": args.ansys_root,
            "license_file": args.license_file,
            "profile_dir": args.profile_dir,
            "workspace_root": args.workspace_root,
            "pvpython": args.pvpython,
            "freecad_exe": args.freecad_exe,
        }
        res = merge_update_config(
            config_path=args.config_path,
            updates=updates,
            clear_fields=args.clear_fields,
            reset=args.reset,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "init-run":
        meta = RunStore(args.run_dir).init_run(decision=args.decision)
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return 0
    if args.command == "grant" and args.grant_cmd == "approve":
        res = RunStore(args.run_dir).approve_grant_oob(nonce=args.nonce, grantor=args.grantor)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "recover-tx":
        res = RunStore(args.run_dir).recover_transaction(
            tx_id=args.tx, resolution=args.resolution, operator=args.operator
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "build-report":
        res = build_offline_report(args.run_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "walk-m0":
        res = run_walk_m0(args.run_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
