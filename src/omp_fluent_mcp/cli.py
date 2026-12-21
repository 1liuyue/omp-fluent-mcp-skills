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

from omp_platform.memory import MemoryError, MemoryStore, promote_candidate, resolve_default_memory_root
from omp_platform.post import build_offline_report, check_report_sync
from omp_platform.project import (
    ArtifactView,
    CleanupError,
    ProjectError,
    cleanup_run,
    init_project,
    init_project_run,
    promote_geometry,
    register_input_file,
)
from omp_platform.security import OobAuthError, verify_oob_approval
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.profile import generate_profile, profile_status, verify_profile
from pyfluent_mcp_compat.server import OmpMcpServer

from . import __version__
from .config import load_config, merge_update_config


def _probe_module(mod_name: str) -> str:
    try:
        return "available" if importlib.util.find_spec(mod_name) is not None else "unavailable"
    except (ModuleNotFoundError, ValueError):
        return "unavailable"


def _path_exists_dir(raw: str | None) -> bool:
    return bool(raw and Path(raw).expanduser().is_dir())


def _path_exists_exe(raw: str | None) -> bool:
    if not raw:
        return False
    p = Path(raw).expanduser()
    return p.is_file() or bool(shutil.which(raw))


def run_doctor(*, config_path: Path | None = None) -> dict[str, object]:
    cfg = load_config(config_path)
    ansys_root = cfg.ansys_root or os.environ.get("AWP_ROOT242")
    pvpython_bin = cfg.pvpython or shutil.which("pvpython")
    freecad_bin = cfg.freecad_exe or shutil.which("freecadcmd")
    ansys_ok = _path_exists_dir(ansys_root)
    pv_ok = _path_exists_exe(pvpython_bin)
    fc_ok = _path_exists_exe(freecad_bin)
    checks = [
        {"name": "python", "status": "OK", "detail": sys.version.split()[0]},
        {"name": "sqlite3", "status": "OK", "detail": _probe_module("sqlite3")},
        {"name": "mcp_sdk", "status": _probe_module("mcp"), "detail": "official mcp Python SDK"},
        {"name": "pydantic", "status": _probe_module("pydantic"), "detail": "Pydantic v2 contracts"},
        {"name": "ansys_fluent_core", "status": _probe_module("ansys.fluent.core"), "detail": "optional [fluent]"},
        {"name": "pyvista", "status": _probe_module("pyvista"), "detail": "optional [figures]"},
        {
            "name": "ansys_v242_root",
            "status": "available" if ansys_ok else "unavailable",
            "detail": (
                "config.toml or AWP_ROOT242 env var"
                if ansys_ok or not ansys_root
                else f"configured path not found: {ansys_root}"
            ),
        },
        {
            "name": "paraview_pvpython",
            "status": "available" if pv_ok else "unavailable",
            "detail": (
                "optional ParaView pvpython (config.toml or PATH)"
                if pv_ok or not pvpython_bin
                else f"configured executable not found: {pvpython_bin}"
            ),
        },
        {
            "name": "freecad_cmd",
            "status": "available" if fc_ok else "unavailable",
            "detail": (
                "optional FreeCAD headless CLI (config.toml or PATH)"
                if fc_ok or not freecad_bin
                else f"configured executable not found: {freecad_bin}"
            ),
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
    srv = OmpMcpServer(backend=FakeFluentBackend())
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
    p_cfg.add_argument("--dpf-python", default=None)
    p_cfg.add_argument("--workbench-python", default=None)
    p_cfg.add_argument("--gmsh-python", default=None)
    p_cfg.add_argument("--pvpython", default=None)
    p_cfg.add_argument("--freecad-exe", default=None)
    p_cfg.add_argument("--clear", action="append", default=[], dest="clear_fields")
    p_cfg.add_argument("--reset", action="store_true")
    p_cfg.add_argument("--dry-run", action="store_true")

    p_proj = sub.add_parser("init-project", help="Create a clean project workspace under projects/<slug>/.")
    p_proj.add_argument("projects_root", type=Path)
    p_proj.add_argument("slug")
    p_proj.add_argument("--title", default=None)
    p_proj.add_argument("--physics-regime", default="incompressible-internal-rans")
    p_proj.add_argument(
        "--prompt-file",
        type=Path,
        default=None,
        help="Optional original task prompt file to archive into inputs/prompts/ on initialization.",
    )

    p_reg = sub.add_parser(
        "register-input",
        help="Copy an external source file into immutable inputs/<category>/ and record its SHA-256.",
    )
    p_reg.add_argument("project_dir", type=Path)
    p_reg.add_argument("--file", required=True, type=Path, dest="src_file")
    p_reg.add_argument("--category", choices=["geometry", "drawings", "prompts", "reference"], default="prompts")
    p_reg.add_argument("--name", default=None, dest="target_name")

    p_init = sub.add_parser("init-run", help="Initialize a SQLite-backed run directory (standalone or under a project).")
    p_init.add_argument("run_dir", type=Path, nargs="?", default=None)
    p_init.add_argument("--project-dir", type=Path, default=None)
    p_init.add_argument("--run-id", default=None)
    p_init.add_argument("--from-parent", default=None)
    p_init.add_argument("--parent-checkpoint", default=None)
    p_init.add_argument("--decision", required=True)

    p_prom = sub.add_parser("promote-geometry", help="Promote double-signed geometry from work/geometry/ to inputs/geometry/.")
    p_prom.add_argument("project_dir", type=Path)
    p_prom.add_argument("draft_path", type=Path)
    p_prom.add_argument("--dim-check", type=Path, required=True)
    p_prom.add_argument("--operator", required=True)
    p_prom.add_argument("--name", default=None, dest="target_name")

    p_cln = sub.add_parser("cleanup-run", help="Clean intermediate solve/checkpoints/ after verifying live solve/final/ SHA-256.")
    p_cln.add_argument("run_dir", type=Path)
    p_cln.add_argument("--apply", action="store_true", help="Actually delete checkpoints (default is dry-run preview).")
    p_cln.add_argument("--keep-latest", type=int, default=0)

    p_art = sub.add_parser("inspect-artifacts", help="Read-only ArtifactView over a run's artifacts, stages, and lineage.")
    p_art.add_argument("run_dir", type=Path)
    p_art.add_argument("--role", default=None)
    p_art.add_argument("--verify-hashes", action="store_true")

    p_mem = sub.add_parser("memory", help="Progressive L0/L1/L2 memory recall and pitfall flywheel administration.")
    mem_sub = p_mem.add_subparsers(dest="mem_cmd", required=True)

    p_m_idx = mem_sub.add_parser("index", help="Build dynamic L0 memory index.")
    p_m_idx.add_argument("--memory-root", type=Path, default=None)
    p_m_idx.add_argument("--user-overlay", type=Path, default=None)
    p_m_idx.add_argument("--project-overlay", type=Path, default=None)
    p_m_idx.add_argument("--project-slug", default=None)

    p_m_rec = mem_sub.add_parser("recall", help="Recall Top-K L1 memory cards by stage, tags, or query.")
    p_m_rec.add_argument("--memory-root", type=Path, default=None)
    p_m_rec.add_argument("--stage", default=None)
    p_m_rec.add_argument("--tag", action="append", default=[], dest="tags")
    p_m_rec.add_argument("--kind", default=None)
    p_m_rec.add_argument("--query", default=None)
    p_m_rec.add_argument("--top-k", type=int, default=5)

    p_m_rd = mem_sub.add_parser("read", help="Read full L2 memory card body.")
    p_m_rd.add_argument("card_id")
    p_m_rd.add_argument("--memory-root", type=Path, default=None)

    p_m_pf = mem_sub.add_parser("pitfalls", help="Precision Top-K pitfall recall by error text, code, or tuple.")
    p_m_pf.add_argument("--memory-root", type=Path, default=None)
    p_m_pf.add_argument("--error-text", default=None)
    p_m_pf.add_argument("--code-snippet", default=None)
    p_m_pf.add_argument("--solver-type", default=None)
    p_m_pf.add_argument("--turbulence", default=None)
    p_m_pf.add_argument("--error-code", default=None)
    p_m_pf.add_argument("--top-k", type=int, default=2)

    p_m_pr = mem_sub.add_parser("promote-pitfall", help="Promote a reviewed quarantine candidate into canonical pitfalls/.")
    p_m_pr.add_argument("candidate_path", type=Path)
    p_m_pr.add_argument("--target-dir", type=Path, default=Path("memory/pitfalls"))
    p_m_pr.add_argument("--id", required=True, dest="pitfall_id")
    p_m_pr.add_argument("--reviewer", required=True)
    p_m_pr.add_argument("--keep-candidate", action="store_true")

    p_prof = sub.add_parser("profile", help="Manage Fluent 24.2 SP0 host runtime profile-lock.json.")
    prof_sub = p_prof.add_subparsers(dest="prof_cmd", required=True)
    p_pg = prof_sub.add_parser("generate", help="Generate host-local profile-lock.json.")
    p_pg.add_argument("--out-dir", type=Path, default=Path(".omp/runtime/pyfluent-profiles/v242-sp0"))
    p_pg.add_argument("--ansys-root", type=Path, default=None)
    p_pg.add_argument(
        "--expected-tools",
        type=Path,
        default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json"),
    )
    p_pg.add_argument("--build-id", default=None)

    p_pv = prof_sub.add_parser("verify", help="Verify profile-lock.json integrity and detect hash drift.")
    p_pv.add_argument("--lock-path", type=Path, default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json"))
    p_pv.add_argument(
        "--expected-tools",
        type=Path,
        default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json"),
    )

    p_ps = prof_sub.add_parser("status", help="Show current profile-lock.json status.")
    p_ps.add_argument("--lock-path", type=Path, default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json"))

    p_grant = sub.add_parser("grant", help="Out-of-band Permission Grant administration.")
    grant_sub = p_grant.add_subparsers(dest="grant_cmd", required=True)
    p_ga = grant_sub.add_parser("approve", help="Approve a pending grant using its challenge_nonce.")
    p_ga.add_argument("run_dir", type=Path)
    p_ga.add_argument("--nonce", required=True)
    p_ga.add_argument("--grantor", required=True)
    p_ga.add_argument("--approval-token", default=None, help="Host HMAC-SHA256 approval token when OMP_FLUENT_APPROVAL_SECRET is set.")
    p_ga.add_argument("--require-tty", action="store_true", help="Require interactive human TTY confirmation.")

    p_gate = sub.add_parser("gate", help="Out-of-band human gate sign-off (including Physical PASS).")
    gate_sub = p_gate.add_subparsers(dest="gate_cmd", required=True)
    p_gate_app = gate_sub.add_parser("approve", help="Issue an out-of-band gate verdict (including Physical PASS).")
    p_gate_app.add_argument("run_dir", type=Path)
    p_gate_app.add_argument("--gate", required=True, dest="gate_id")
    p_gate_app.add_argument(
        "--verdict",
        choices=(
            Verdict.PASS.value,
            Verdict.EVIDENCE_COMPLETE.value,
            Verdict.FAIL.value,
            Verdict.FAIL_ACCEPTED.value,
        ),
        required=True,
    )
    p_gate_app.add_argument("--reviewer", required=True)
    p_gate_app.add_argument("--reason", required=True)
    p_gate_app.add_argument("--approval-token", default=None, help="Host HMAC-SHA256 approval token when OMP_FLUENT_APPROVAL_SECRET is set.")
    p_gate_app.add_argument("--require-tty", action="store_true", help="Require interactive human TTY confirmation.")

    p_rec = sub.add_parser("recover-tx", help="Explicitly reconcile an unknown-interrupted transaction.")
    p_rec.add_argument("run_dir", type=Path)
    p_rec.add_argument("--tx", required=True)
    p_rec.add_argument("--resolution", choices=("rollback-verified", "mark-aborted", "reconciled"), required=True)
    p_rec.add_argument("--operator", required=True)
    p_rec.add_argument("--approval-token", default=None, help="Host HMAC-SHA256 approval token when OMP_FLUENT_APPROVAL_SECRET is set.")
    p_rec.add_argument("--require-tty", action="store_true", help="Require interactive human TTY confirmation.")

    p_rep = sub.add_parser("build-report", help="Generate offline Markdown evidence report.")
    p_rep.add_argument("run_dir", type=Path)
    p_rep.add_argument(
        "--check",
        action="store_true",
        help="Read-only check verifying auto-sync markers and figure SHA-256 prefixes.",
    )
    p_rep.add_argument("--report", type=Path, default=None, help="Optional Markdown report path for --check.")
    p_rep.add_argument("--manifest", type=Path, default=None, help="Optional figure_manifest.json path for --check.")

    p_m0 = sub.add_parser("walk-m0", help="Run the M0 vertical slice end-to-end on the fake backend.")
    p_m0.add_argument("run_dir", type=Path)
    return parser


def _emit_json(payload: object, *, stream: object | None = None) -> None:
    target = stream if stream is not None else sys.stdout
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        print(text, file=target)  # type: ignore[arg-type]
    except UnicodeEncodeError:
        print(json.dumps(payload, ensure_ascii=True, indent=2), file=target)  # type: ignore[arg-type]


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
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
            "dpf_python": args.dpf_python,
            "workbench_python": args.workbench_python,
            "gmsh_python": args.gmsh_python,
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
    try:
        if args.command == "init-project":
            res = init_project(
                args.projects_root,
                args.slug,
                title=args.title,
                physics_regime=args.physics_regime,
            )
            if args.prompt_file is not None:
                res["registered_prompt"] = register_input_file(
                    res["project_dir"],
                    args.prompt_file,
                    category="prompts",
                )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "register-input":
            res = register_input_file(
                args.project_dir,
                args.src_file,
                category=args.category,
                target_name=args.target_name,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "init-run":
            if args.project_dir is not None:
                res = init_project_run(
                    args.project_dir,
                    decision=args.decision,
                    run_id=args.run_id,
                    from_parent=args.from_parent,
                    parent_checkpoint_rel=args.parent_checkpoint,
                )
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.run_dir is None:
                print(json.dumps({"status": "error", "error_code": "missing_run_dir"}), file=sys.stderr)
                return 2
            meta = RunStore(args.run_dir).init_run(decision=args.decision, run_id=args.run_id)
            print(json.dumps(meta, ensure_ascii=False, indent=2))
            return 0
        if args.command == "promote-geometry":
            res = promote_geometry(
                args.project_dir,
                args.draft_path,
                dimension_check_path=args.dim_check,
                operator=args.operator,
                target_name=args.target_name,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "cleanup-run":
            res = cleanup_run(
                args.run_dir,
                dry_run=not args.apply,
                keep_latest_checkpoints=args.keep_latest,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "inspect-artifacts":
            view = ArtifactView(args.run_dir)
            out = {
                "artifacts": view.list_artifacts(role=args.role, verify_hashes=args.verify_hashes),
                "stages": view.get_stage_summary(),
                "lineage": view.get_lineage(),
                "final_integrity": view.verify_final_integrity(),
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.command == "memory":
            mem_root = args.memory_root if getattr(args, "memory_root", None) else resolve_default_memory_root()
            if args.mem_cmd == "index":
                store = MemoryStore(
                    mem_root,
                    user_overlay=args.user_overlay,
                    project_overlay=args.project_overlay,
                    project_slug=args.project_slug,
                )
                _emit_json(store.build_l0_index())
                return 0
            if args.mem_cmd == "recall":
                store = MemoryStore(mem_root)
                res = store.recall_l1(
                    stage=args.stage,
                    tags=args.tags,
                    kind=args.kind,
                    query=args.query,
                    top_k=args.top_k,
                )
                _emit_json(res)
                return 0
            if args.mem_cmd == "read":
                store = MemoryStore(mem_root)
                _emit_json(store.read_l2(args.card_id))
                return 0
            if args.mem_cmd == "pitfalls":
                store = MemoryStore(mem_root)
                res = store.recall_pitfalls(
                    error_text=args.error_text,
                    code_snippet=args.code_snippet,
                    solver_type=args.solver_type,
                    turbulence=args.turbulence,
                    error_code=args.error_code,
                    top_k=args.top_k,
                )
                _emit_json(res)
                return 0
            if args.mem_cmd == "promote-pitfall":
                res = promote_candidate(
                    candidate_path=args.candidate_path,
                    target_pitfalls_dir=args.target_dir,
                    pitfall_id=args.pitfall_id,
                    reviewer=args.reviewer,
                    remove_candidate=not args.keep_candidate,
                )
                _emit_json(res)
                return 0
        if args.command == "profile":
            if args.prof_cmd == "generate":
                res = generate_profile(
                    args.out_dir,
                    ansys_root=args.ansys_root,
                    expected_tools_path=args.expected_tools,
                    build_id=args.build_id,
                )
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.prof_cmd == "verify":
                res = verify_profile(args.lock_path, expected_tools_path=args.expected_tools)
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0 if res.get("verdict") == MECHANICAL_MAX_VERDICT.value else 1
            if args.prof_cmd == "status":
                res = profile_status(args.lock_path)
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
        if args.command == "grant" and args.grant_cmd == "approve":
            store = RunStore(args.run_dir)
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            auth = verify_oob_approval(
                action="grant_approve",
                target_id=args.nonce,
                actor=args.grantor,
                run_id=run_id,
                approval_token=args.approval_token,
                require_tty=args.require_tty,
            )
            res = store.approve_grant_oob(
                nonce=args.nonce,
                grantor=args.grantor,
                approval_method=auth["approval_method"],
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "gate" and args.gate_cmd == "approve":
            store = RunStore(args.run_dir)
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            auth = verify_oob_approval(
                action="gate_approve",
                target_id=f"{args.gate_id}:{args.verdict}",
                actor=args.reviewer,
                run_id=run_id,
                approval_token=args.approval_token,
                require_tty=args.require_tty,
            )
            verdict_enum = Verdict(args.verdict)
            res = store.set_gate(
                gate_id=args.gate_id,
                verdict=verdict_enum,
                reason=args.reason.strip(),
                allow_physical_pass=True,
                approver=args.reviewer.strip(),
                approval_method=auth["approval_method"],
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "recover-tx":
            store = RunStore(args.run_dir)
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            auth = verify_oob_approval(
                action="recover_tx",
                target_id=f"{args.tx}:{args.resolution}",
                actor=args.operator,
                run_id=run_id,
                approval_token=args.approval_token,
                require_tty=args.require_tty,
            )
            res = store.recover_transaction(
                tx_id=args.tx,
                resolution=args.resolution,
                operator=args.operator,
                approval_method=auth["approval_method"],
            )
            res["approval_method"] = auth["approval_method"]
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "build-report":
            if args.check:
                res = check_report_sync(
                    args.run_dir,
                    report_md_path=args.report,
                    manifest_path=args.manifest,
                )
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0 if res.get("status") == "ok" else 1
            res = build_offline_report(args.run_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "walk-m0":
            res = run_walk_m0(args.run_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except OobAuthError as exc:
        print(json.dumps({"status": "error", "error_code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (ProjectError, CleanupError, MemoryError) as exc:
        print(json.dumps({"status": "error", "error_code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (RunStoreError, ValueError, FileNotFoundError) as exc:
        print(json.dumps({"status": "error", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
