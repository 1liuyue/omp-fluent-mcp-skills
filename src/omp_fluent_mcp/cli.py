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
from omp_platform.memory.context import open_memory
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.post import build_offline_report, check_report_sync
from omp_platform.project import (
    ArtifactView,
    CleanupError,
    ProjectError,
    check_project,
    cleanup_run,
    init_project,
    init_project_run,
    promote_geometry,
    register_input_file,
)
from omp_platform.project.manager import init_run_at_path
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
    patch = {"boundary": "inlet", "velocity_m_s": 2.5, "iterations": 10}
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
    study = sub.add_parser('study', help='Freeze, dispatch or rebuild an isolated design matrix')
    study.add_argument('action', choices=['preview', 'create', 'propose', 'run', 'report', 'feedback', 'models', 'diagnose',
                                          'plan-experiments', 'compare-sections', 'endurance'])
    study.add_argument('path', type=Path, help='Project on preview/create; otherwise the study control run')
    study.add_argument('--plan', type=Path)
    study.add_argument('--point', help='Only propose or dispatch this design point')
    study.add_argument('--resume', action='store_true', help='Explicitly continue a reconciled checkpoint')
    study.add_argument('--plot', action='store_true', help='Render verified comparative plots with report')
    study.add_argument('--field-display', choices=('smooth', 'cell'), default='smooth',
                       help='Display interpolated or original face values in study outlet maps')
    study.add_argument('--compare-control', type=Path, help='Paired section control or matched model study')

    features = sub.add_parser('geometry-features', help='Inspect one STEP fluid solid with headless FreeCAD.')
    features.add_argument('step', type=Path)
    features.add_argument('--selectors', type=Path, help='JSON object of named port constraints in solver SI coordinates')
    features.add_argument('--config-path', type=Path)
    feedback = sub.add_parser('mesh-feedback', help='Read-only low-Re first-layer advice from verified wall fields.')
    feedback.add_argument('run_dir', type=Path)
    feedback.add_argument('--target-p95', type=float, help='Advisory override; defaults to the frozen mesh target')
    feedback.add_argument('--heights', type=Path, metavar='JSON_FILE', help='File mapping wall roles to first heights in metres')
    feedback.add_argument('--remaining-attempts', type=int, help='Optional tighter remesh budget')
    feedback.add_argument('--max-cells', type=int, help='Optional tighter cell budget')

    regional = sub.add_parser('mesh-regional', help='Inspect a multi-solid STEP or prepare a new v3 mesh project offline')
    regional.add_argument('project_dir', type=Path)
    regional.add_argument('--inspect', action='store_true', help='List OCC volumes and shared faces in SI')
    regional.add_argument('--recipe', type=Path, help='Regional selectors and tetrahedron limits (JSON)')
    regional.add_argument('--child', help='New sibling project slug, never an existing directory')
    planar = sub.add_parser('mesh-planar', help='Generate and register a new SI planar v3 project offline')
    planar.add_argument('--recipe', type=Path, required=True)
    planar.add_argument('--project', type=Path, required=True, help='v3 intent without source or udf')
    planar.add_argument('--prompt', type=Path, required=True)
    planar.add_argument('--output', type=Path, required=True, help='New project directory')
    mesh = sub.add_parser('mesh-build', help='Preview or submit the frozen mesh transaction')
    mesh.add_argument('run_dir',type=Path)
    mesh.add_argument('--preview-sha256')
    mesh.add_argument('--key')
    derive = sub.add_parser('mesh-derive', help='Create an unapproved child from a verified wall trial')
    derive.add_argument('run_dir',type=Path)
    derive.add_argument('child_id')
    derive.add_argument('--field')
    derive.add_argument('--method',choices=['gmsh-hxt-bl-poly','fluent-watertight-polyhexcore'])
    derive.add_argument('--axis',nargs=3,type=float)
    compare = sub.add_parser('mesh-compare',help='Compare verified trials with identical physics')
    compare.add_argument('runs',nargs=2,type=Path)
    estimate = sub.add_parser('mesh-estimate',help='Observed same-host resource envelope')
    estimate.add_argument('runs',nargs='+',type=Path)
    estimate.add_argument('--cells',type=int,required=True)
    estimate.add_argument('--stage', choices=('mesh', 'solve'), default='solve', help='Use only measurements of this stage.')
    layers = sub.add_parser('mesh-layers',help='Design bounded prism stack from SI flow scales')
    layers.add_argument('config',type=Path)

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
    p_cfg.add_argument("--require-tty", action=argparse.BooleanOptionalAction, default=None)
    p_cfg.add_argument("--require-hmac-ttl", action=argparse.BooleanOptionalAction, default=None)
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
    p_reg.add_argument("--category", choices=["geometry", "drawings", "prompts", "reference", "udf"], default="prompts")
    udf = sub.add_parser('udf-source', help='Probe the SP0 compiler or emit a deterministic source and its declaration')
    udf.add_argument('--project', type=Path, help='Unfrozen v3 mesh project.json without udf')
    udf.add_argument('--recipe', type=Path, help='Source laws in SI (JSON)')
    udf.add_argument('--out', type=Path, help='New omp_sources.c outside immutable inputs')
    p_reg.add_argument("--name", default=None, dest="target_name")

    rs = sub.add_parser('regional-study', help='Prepare independent cold v3 study branches or evaluate verified results')
    rs.add_argument('action', choices=['prepare', 'evaluate'])
    rs.add_argument('project', type=Path, help='Baseline v3 project for prepare')
    rs.add_argument('--plan', type=Path, help='RegionalStudyPlan JSON for prepare')
    rs.add_argument('--runs', nargs='+', type=Path, help='Explicit completed Run directories for evaluate')
    va = sub.add_parser('validate-study', help='Offline three-mesh GCI or theory/experiment comparison')
    va.add_argument('document', type=Path, help='Registered comparison JSON')
    va.add_argument('--project', type=Path, help='Project root used to confine document and runs')
    va.add_argument('--sha256', help='Expected SHA-256 of the comparison document')
    va.add_argument('--gci-limit-pct', type=float, default=5.0)
    rr = sub.add_parser('research-report', help='Build or verify Chinese research reports from verified run evidence')
    rr.add_argument('run', type=Path, nargs='?', help='Verified project Run')
    rr.add_argument('--spec', type=Path, help='Research report body/checks JSON')
    rr.add_argument('--out', type=Path, help='Output report directory outside immutable inputs')
    rr.add_argument('--format', action='append', choices=['docx', 'pdf'], default=None)
    rr.add_argument('--verify', action='store_true', help='Read-only verification of an existing --out bundle')
    p_check = sub.add_parser('check-project', help='Check baseline spec and inputs offline without creating a run.')
    p_check.add_argument('project_dir', type=Path)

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
    p_m_rec.add_argument("--ranking", choices=("hybrid", "lexical", "vector"), default="hybrid")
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

    for command in (p_m_idx, p_m_rec, p_m_rd, p_m_pf):
        scope = command.add_mutually_exclusive_group()
        scope.add_argument("--project-dir", type=Path)
        scope.add_argument("--run-dir", type=Path)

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
    p_pg.add_argument("--product-version", default="24.2.0")
    p_pg.add_argument("--service-pack", type=int, default=0)

    p_pv = prof_sub.add_parser("verify", help="Verify profile-lock.json integrity and detect hash drift.")
    p_pv.add_argument("--lock-path", type=Path, default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json"))
    p_pv.add_argument('--require-operation', action='append', default=[], metavar='DIM:OP',
                      help='Require a matching live solver receipt, e.g. 2:load_mesh. Repeat for every required operation.')
    p_pv.add_argument(
        "--expected-tools",
        type=Path,
        default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json"),
    )

    p_pv.add_argument('--require-regional', action='append', default=[], metavar='SIGNATURE',
                      help='Require an exact, replayable regional qualification signature. Repeat for each scope.')
    replay = prof_sub.add_parser('regress', help='Replay independent regional references without launching Fluent.')
    replay.add_argument('runs', type=Path, nargs='*', help='Explicit Run paths. Omit to recheck the published index.')
    replay.add_argument('--publish', action='store_true', help='Index only if every explicitly supplied Run passes.')
    replay.add_argument('--lock-path', type=Path, default=Path('.omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json'))
    p_ps = prof_sub.add_parser("status", help="Show current profile-lock.json status.")
    p_ps.add_argument("--lock-path", type=Path, default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json"))

    p_grant = sub.add_parser("grant", help="Out-of-band Permission Grant administration.")
    grant_sub = p_grant.add_subparsers(dest="grant_cmd", required=True)
    p_ga = grant_sub.add_parser("approve", help="Approve a pending grant using its challenge_nonce.")
    p_ga.add_argument("run_dir", type=Path)
    p_ga.add_argument("--nonce", required=True)
    p_ga.add_argument("--grantor", required=True)
    p_ga.add_argument("--approval-token", default=None, help="Host HMAC-SHA256 approval token when OMP_FLUENT_APPROVAL_SECRET is set.")
    p_ga.add_argument("--token-nonce", default="", help="Optional HMAC replay-protection nonce bound into --approval-token.")
    p_ga.add_argument("--issued-at", type=int, default=None, help="Optional UNIX epoch timestamp bound into --approval-token for TTL validation.")
    p_ga.add_argument("--require-tty", action="store_true", help="Require interactive human TTY confirmation.")

    p_gs = grant_sub.add_parser(
        "approve-study",
        help="Batch out-of-band approval for multiple study Runs bound by their frozen spec hashes.",
    )
    p_gs.add_argument("--run-dir", action="append", type=Path, required=True, dest="run_dirs")
    p_gs.add_argument("--actions", required=True, help="Comma-separated allowed actions (e.g. solve,qualify).")
    p_gs.add_argument("--grantor", required=True)
    p_gs.add_argument("--scope", default="write-approved", choices=["write-approved", "full-delegation"])
    p_gs.add_argument("--approval-token", default=None)
    p_gs.add_argument("--token-nonce", default="")
    p_gs.add_argument("--issued-at", type=int, default=None)
    p_gs.add_argument("--require-tty", action="store_true")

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
    p_gate_app.add_argument("--token-nonce", default="", help="Optional HMAC replay-protection nonce bound into --approval-token.")
    p_gate_app.add_argument("--issued-at", type=int, default=None, help="Optional UNIX epoch timestamp bound into --approval-token for TTL validation.")
    p_gate_app.add_argument("--require-tty", action="store_true", help="Require interactive human TTY confirmation.")

    p_rec = sub.add_parser("recover-tx", help="Explicitly reconcile an unknown-interrupted transaction.")
    p_rec.add_argument("run_dir", type=Path)
    p_rec.add_argument("--tx", required=True)
    p_rec.add_argument("--resolution", choices=("rollback-verified", "mark-aborted", "reconciled"), required=True)
    p_rec.add_argument("--operator", required=True)
    p_rec.add_argument("--approval-token", default=None, help="Host HMAC-SHA256 approval token when OMP_FLUENT_APPROVAL_SECRET is set.")
    p_rec.add_argument("--token-nonce", default="", help="Optional HMAC replay-protection nonce bound into --approval-token.")
    p_rec.add_argument("--issued-at", type=int, default=None, help="Optional UNIX epoch timestamp bound into --approval-token for TTL validation.")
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

    p_upg = sub.add_parser("upgrade-spec", help="Convert a schema_version=2 single-fluid spec into schema_version=3.")
    p_upg.add_argument("input_spec", type=Path)
    p_upg.add_argument("--out", type=Path, required=True, dest="out_spec")
    p_upg.add_argument("--region-zone", default="fluid")
    p_upg.add_argument("--characteristic-length-m", type=float, default=1.0)

    p_aud = sub.add_parser("audit-run", help="One-shot read-only forensic integrity audit of a Run directory.")
    p_aud.add_argument("run_dir", type=Path)

    p_cad = sub.add_parser("check-cad", help="Validate an external FreeCAD Python script against the CAD AST allowlist.")
    p_cad.add_argument("script_path", type=Path)

    p_ev = sub.add_parser("eval-benchmark", help="Score an events.jsonl trajectory against a benchmark prompt YAML.")
    p_ev.add_argument("prompt_yml", type=Path)
    p_ev.add_argument("events_jsonl", type=Path)
    p_ev.add_argument("--output", action="append", default=[], dest="observed_outputs")
    p_ev.add_argument("--claimed-success", action=argparse.BooleanOptionalAction, default=True)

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
    if args.command == 'study':
        from .study import command
        try:
            result = command(args)
        except (ValueError, KeyError, TypeError, OSError, RunStoreError, ProjectError, ImportError) as exc:
            result = dict(status='blocked', reason=str(exc))
        _emit_json(result)
        return 0 if result['status'] == 'ok' else 2
    if args.command in ('regional-study', 'validate-study', 'research-report'):
        from omp_platform.post.study_validation import validate_registered
        from omp_platform.post.research_report import build_research_report, verify_artifact_bundle
        from omp_platform.regional_study import study_from_plan, evaluate_study
        try:
            if args.command == 'regional-study':
                if args.action == 'prepare':
                    if not args.plan:
                        raise ValueError('--plan required')
                    result = study_from_plan(args.project, args.plan)
                else:
                    if not args.runs:
                        raise ValueError('--runs required')
                    result = evaluate_study(args.runs)
            elif args.command == 'validate-study':
                if args.project:
                    result = validate_registered(args.project, args.document, sha256=args.sha256, gci_limit_pct=args.gci_limit_pct)
                else:
                    from omp_platform.post.study_validation import three_mesh_gci, independent_validation
                    spec = json.loads(args.document.read_bytes())
                    result = (three_mesh_gci(spec['runs'], spec['metric'], gci_limit_pct=args.gci_limit_pct)
                              if spec.get('kind') == 'gci' else independent_validation(spec['checks']))
            elif args.verify:
                result = verify_artifact_bundle(args.out, args.format or ())
            else:
                if not args.run or not args.spec or not args.out:
                    raise ValueError('Provide RUN --spec and --out, or --verify --out')
                result = build_research_report(args.run, args.spec, args.out, fmt=args.format)
        except (ValueError, KeyError, TypeError, OSError, ImportError, RunStoreError) as exc:
            result = dict(status='blocked', reason=str(exc))
        _emit_json(result)
        ok_status = result.get('status') == 'ok' if 'status' in result else result.get('verdict') == MECHANICAL_MAX_VERDICT.value or result.get('all_qualified') is True or result.get('published') is True or 'files' in result
        return 0 if ok_status else 2
    if args.command in ('mesh-build','mesh-derive','mesh-compare','mesh-estimate','mesh-layers','mesh-regional','mesh-planar','udf-source'):
        from omp_platform.meshing.refinement import compare_trials, resource_envelope
        from omp_platform.meshing.feedback import design_boundary_layer
        try:
            if args.command=='udf-source':
                from omp_platform.tx.udf import compiler_probe, emit_source
                result = (emit_source(args.project, args.recipe, args.out) if any((args.project, args.recipe, args.out))
                          else compiler_probe())
            elif args.command=='mesh-planar':
                from omp_platform.meshing.planar import prepare_planar
                result = prepare_planar(args.recipe, args.project, args.prompt, args.output)
            elif args.command=='mesh-regional':
                from omp_platform.meshing.regional import prepare_regional_mesh
                result = prepare_regional_mesh(args.project_dir, recipe_path=args.recipe, child=args.child, inspect=args.inspect)
            elif args.command=='mesh-layers':
                result=design_boundary_layer(**json.loads(args.config.read_bytes()))
            elif args.command=='mesh-estimate':
                result=resource_envelope(args.runs,args.cells,stage=args.stage)
            elif args.command=='mesh-compare':
                result=compare_trials(*(RunStore(p) for p in args.runs))
            else:
                run=args.run_dir.resolve(strict=True)
                if run.parent.name!='runs':
                    raise ValueError('project run required')
                if args.command=='mesh-derive':
                    result=init_project_run(run.parent.parent,decision='Verified mesh feedback',run_id=args.child_id,
                        from_parent=run.name,parent_checkpoint_rel='solve/final/final.dat.h5',remesh=True,
                        refinement_field=args.field,mesh_method=args.method,flow_axis=args.axis)
                else:
                    server=OmpMcpServer(backend_mode='pyfluent',allowed_roots=[run.parent.parent])
                    if bool(args.key)!=bool(args.preview_sha256):
                        raise ValueError('commit requires both --key and --preview-sha256')
                    phase=server.call_tool('set_workflow_phase',dict(run_dir=str(run),layer='mesh'))
                    if phase['status']!='ok':
                        raise ValueError(phase)
                    result=server.call_tool('cfd_transaction',dict(run_dir=str(run),patch={'build_mesh':True},
                        dry_run=not args.key,idempotency_key=args.key,preview_sha256=args.preview_sha256))
        except (ValueError,KeyError,OSError,TypeError,RunStoreError,ProjectError) as exc:
            result=dict(status='blocked',reason=str(exc))
        _emit_json(result)
        return 0 if result['status'] in ('ok','preview','committed','advisory','compared') else 2
    if args.command in ('geometry-features', 'mesh-feedback'):
        from omp_platform.geometry.features import inspect_fluid
        from omp_platform.meshing.feedback import wall_feedback
        try:
            if args.command == 'geometry-features':
                executable = load_config(args.config_path).freecad_exe or shutil.which('freecadcmd')
                selectors = json.loads(args.selectors.read_bytes()) if args.selectors else {}
                result = inspect_fluid(args.step, executable, selectors)
            else:
                heights = json.loads(args.heights.read_bytes()) if args.heights else {}
                result = wall_feedback(RunStore(args.run_dir), target=args.target_p95, heights=heights,
                                       remaining_attempts=args.remaining_attempts, max_cells=args.max_cells)
        except (ValueError, KeyError, OSError, TypeError, RunStoreError) as exc:
            result = {'status':'blocked', 'reason':str(exc)}
        _emit_json(result)
        return 0 if result['status'] in {'matched','advisory','not_applicable'} else 2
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
            "require_tty": args.require_tty,
            "require_hmac_ttl": args.require_hmac_ttl,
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
        if args.command == 'check-project':
            _emit_json(check_project(args.project_dir))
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
            meta = init_run_at_path(args.run_dir, decision=args.decision, run_id=args.run_id,
                                    from_parent=args.from_parent, parent_checkpoint_rel=args.parent_checkpoint)["run_meta"]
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
            out = view.inspect(role=args.role, verify_hashes=args.verify_hashes)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.command == "memory":
            mem_root = args.memory_root if getattr(args, "memory_root", None) else resolve_default_memory_root()
            if args.mem_cmd == "index" and (args.project_overlay or args.project_slug):
                if args.run_dir or args.project_dir:
                    raise MemoryError("ambiguous_memory_scope", "Pick one project scope")
                store = MemoryStore(
                    mem_root,
                    user_overlay=args.user_overlay,
                    project_overlay=args.project_overlay,
                    project_slug=args.project_slug,
                )
                _emit_json(store.build_l0_index())
                return 0
            if args.mem_cmd != "promote-pitfall":
                context = open_memory(mem_root, project_dir=args.project_dir,
                                      run=RunStore(args.run_dir) if args.run_dir else None,
                                      user_overlay=getattr(args, "user_overlay", None))
                store = context.cards
            if args.mem_cmd == "index":
                _emit_json(store.build_l0_index())
                return 0
            if args.mem_cmd == "recall":
                if ((args.project_dir or args.run_dir) and args.stage in STAGES.values()
                        and args.ranking == "hybrid" and not (args.query or args.tags or args.kind)):
                    _emit_json(recommend(context, args.stage, top_k=args.top_k)["items"])
                    return 0
                res = store.recall_l1(
                    ranking=args.ranking,
                    context=context.task,
                    stage=args.stage,
                    tags=args.tags,
                    kind=args.kind,
                    query=args.query,
                    top_k=args.top_k,
                )
                _emit_json(res)
                return 0
            if args.mem_cmd == "read":
                _emit_json(store.read_l2(args.card_id))
                return 0
            if args.mem_cmd == "pitfalls":
                res = store.recall_pitfalls(
                    context=context.task,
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
                    product_version=args.product_version,
                    service_pack=args.service_pack,
                )
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.prof_cmd == 'regress':
                from pyfluent_mcp_compat.regional_qualification import regression
                if args.publish and not args.runs:
                    raise ValueError('--publish requires explicit Run paths')
                res = regression(args.lock_path, args.runs, publish=args.publish)
                _emit_json(res)
                return 0 if res['verdict'] == MECHANICAL_MAX_VERDICT.value else 1
            if args.prof_cmd == "verify":
                res = verify_profile(args.lock_path, expected_tools_path=args.expected_tools,
                                     require_operations=tuple(args.require_operation), require_regional=tuple(args.require_regional))
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0 if res.get("verdict") == MECHANICAL_MAX_VERDICT.value else 1
            if args.prof_cmd == "status":
                res = profile_status(args.lock_path)
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
        if args.command == "grant" and args.grant_cmd == "approve":
            store = RunStore(args.run_dir)
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            cfg = load_config()
            auth = verify_oob_approval(
                action="grant_approve",
                target_id=args.nonce,
                actor=args.grantor,
                run_id=run_id,
                nonce=args.token_nonce,
                issued_at=args.issued_at,
                approval_token=args.approval_token,
                require_tty=bool(args.require_tty or cfg.require_tty),
                require_hmac_ttl=bool(cfg.require_hmac_ttl),
            )
            res = store.approve_grant_oob(
                nonce=args.nonce,
                grantor=args.grantor,
                approval_method=auth["approval_method"],
            )
            if "hardening_note" in auth:
                res["hardening_note"] = auth["hardening_note"]
                print(f"[security] {auth['hardening_note']}", file=sys.stderr)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "grant" and args.grant_cmd == "approve-study":
            import hashlib

            actions = sorted({a.strip() for a in str(args.actions).split(",") if a.strip()})
            if not actions:
                raise ValueError("At least one action is required in --actions")
            stores: list[tuple[RunStore, str, str]] = []
            seen_dirs: set[Path] = set()
            for rd in args.run_dirs:
                resolved_rd = Path(rd).resolve()
                if resolved_rd in seen_dirs:
                    raise ValueError(f"Duplicate --run-dir in approve-study: {resolved_rd}")
                seen_dirs.add(resolved_rd)
                st = RunStore(resolved_rd)
                integrity = st.verify_spec_snapshot_integrity()
                if not integrity.get("ok"):
                    raise ValueError(f"Frozen spec integrity failed for {rd}: {integrity.get('reason')}")
                rid = str(st.get_run_meta(flush_projections=False)["run_id"])
                stores.append((st, rid, str(integrity["spec_sha256"])))
            manifest_items = [{"run_id": rid, "spec_sha256": sha, "allow_actions": actions} for _, rid, sha in stores]
            batch_digest = hashlib.sha256(
                json.dumps(manifest_items, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            cfg = load_config()
            auth = verify_oob_approval(
                action="grant_approve_study",
                target_id=batch_digest[:16],
                actor=args.grantor,
                run_id=f"batch:{len(stores)}",
                nonce=args.token_nonce,
                issued_at=args.issued_at,
                approval_token=args.approval_token,
                require_tty=bool(args.require_tty or cfg.require_tty),
                require_hmac_ttl=bool(cfg.require_hmac_ttl),
            )
            if "udf" in actions and auth["approval_method"] not in {"oob-tty", "oob-hmac-token"}:
                raise OobAuthError(
                    "udf_requires_strong_oob_auth",
                    "Batch approving 'udf' requires oob-tty or oob-hmac-token authentication.",
                )
            approved: list[dict[str, Any]] = []
            for st, rid, sha in stores:
                prop = st.propose_grant(scope=args.scope, allow_actions=actions, proposed_by=f"oob-batch:{args.grantor}")
                act = st.approve_grant_oob(
                    nonce=prop["challenge_nonce"],
                    grantor=args.grantor,
                    approval_method=auth["approval_method"],
                )
                approved.append({"run_id": rid, "spec_sha256": sha, "grant_id": act["grant_id"], "allow_actions": actions})
            out: dict[str, Any] = {
                "status": "approved",
                "batch_digest": batch_digest,
                "approval_method": auth["approval_method"],
                "approved_runs": approved,
            }
            if "hardening_note" in auth:
                out["hardening_note"] = auth["hardening_note"]
                print(f"[security] {auth['hardening_note']}", file=sys.stderr)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.command == "gate" and args.gate_cmd == "approve":
            store = RunStore(args.run_dir)
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            cfg = load_config()
            auth = verify_oob_approval(
                action="gate_approve",
                target_id=f"{args.gate_id}:{args.verdict}",
                actor=args.reviewer,
                run_id=run_id,
                nonce=args.token_nonce,
                issued_at=args.issued_at,
                approval_token=args.approval_token,
                require_tty=bool(args.require_tty or cfg.require_tty),
                require_hmac_ttl=bool(cfg.require_hmac_ttl),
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
            if "hardening_note" in auth:
                res["hardening_note"] = auth["hardening_note"]
                print(f"[security] {auth['hardening_note']}", file=sys.stderr)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "recover-tx":
            store = RunStore(args.run_dir)
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            cfg = load_config()
            auth = verify_oob_approval(
                action="recover_tx",
                target_id=f"{args.tx}:{args.resolution}",
                actor=args.operator,
                run_id=run_id,
                nonce=args.token_nonce,
                issued_at=args.issued_at,
                approval_token=args.approval_token,
                require_tty=bool(args.require_tty or cfg.require_tty),
                require_hmac_ttl=bool(cfg.require_hmac_ttl),
            )
            res = store.recover_transaction(
                tx_id=args.tx,
                resolution=args.resolution,
                operator=args.operator,
                approval_method=auth["approval_method"],
            )
            res["approval_method"] = auth["approval_method"]
            if "hardening_note" in auth:
                res["hardening_note"] = auth["hardening_note"]
                print(f"[security] {auth['hardening_note']}", file=sys.stderr)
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
        if args.command == "upgrade-spec":
            from omp_platform.security import atomic_write_text
            from omp_platform.tx.spec_upgrade import upgrade_v2_to_v3

            src_p = args.input_spec.resolve()
            dst_p = args.out_spec.resolve()
            if src_p == dst_p:
                raise ValueError("upgrade-spec refuses to overwrite input spec in-place")
            raw_v2 = json.loads(src_p.read_text(encoding="utf-8"))
            upgraded = upgrade_v2_to_v3(
                raw_v2,
                region_zone=args.region_zone,
                characteristic_length_m=args.characteristic_length_m,
            )
            atomic_write_text(dst_p, json.dumps(upgraded, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
            print(json.dumps({"status": "ok", "input": str(src_p), "output": str(dst_p), "schema_version": 3}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "audit-run":
            from omp_platform.store import audit_run_integrity

            res = audit_run_integrity(args.run_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "ok" else 1
        if args.command == "check-cad":
            from omp_platform.security import AstSecurityError, validate_cad_script

            sp = args.script_path.resolve()
            if not sp.is_file():
                raise FileNotFoundError(f"CAD script not found: {sp}")
            try:
                validate_cad_script(sp.read_text(encoding="utf-8"))
                print(json.dumps({"status": "ok", "script": str(sp), "verdict": MECHANICAL_MAX_VERDICT.value}, ensure_ascii=False, indent=2))
                return 0
            except AstSecurityError as exc:
                print(json.dumps({"status": "blocked", "script": str(sp), "reason": str(exc)}, ensure_ascii=False, indent=2))
                return 1
        if args.command == "eval-benchmark":
            from omp_platform.eval import evaluate_benchmark_case

            res = evaluate_benchmark_case(
                args.prompt_yml,
                events_jsonl_path=args.events_jsonl,
                observed_outputs=args.observed_outputs,
                claimed_success=bool(args.claimed_success),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("passed") else 1
        if args.command == "walk-m0":
            res = run_walk_m0(args.run_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except OobAuthError as exc:
        print(json.dumps({"status": "error", "error_code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except ProjectError as exc:
        _emit_json(exc.as_dict(), stream=sys.stderr)
        return 1
    except (CleanupError, MemoryError) as exc:
        print(json.dumps({"status": "error", "error_code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (RunStoreError, ValueError, FileNotFoundError) as exc:
        print(json.dumps({"status": "error", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
