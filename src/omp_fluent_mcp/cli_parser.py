"""Argument parser builder for the unified `omp-fluent` CLI."""
from __future__ import annotations

import argparse
from pathlib import Path

from omp_platform.verdicts import Verdict


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omp-fluent", description="OMP Fluent unified CLI (v4.2).")
    sub = parser.add_subparsers(dest="command", required=True)
    workflow = sub.add_parser("workflow", help="Design, mesh and review a three-dimensional network")
    workflow.add_argument("action", choices=["design", "build", "restart", "plan", "schedule", "advance", "progress",
                                              "steady", "verify-steady", "replay", "verify"])
    workflow.add_argument("request", type=Path, help="Explicit Run directory for progress, otherwise an index under --root")
    workflow.add_argument("--root", type=Path, required=True)
    workflow.add_argument("--request-sha256", required=True, help="Frozen spec-snapshot.json digest for progress, otherwise the index digest")
    workflow.add_argument("--plan-sha256", help="Design pin for build or campaign plan pin for scheduling, restart and review")
    workflow.add_argument("--output", type=Path, help="Project family or review directory below --root and outside the source projects")
    workflow.add_argument("--run-id", help="Advance only this exact next authorized run")
    workflow.add_argument("--disk-reference", help="Explicit completed storage reference below --root")
    workflow.add_argument("--prune-obsolete-segments", action="store_true",
                          help="Plan or apply post-solve retention for this run only. Requires deliver.")
    workflow.add_argument("--manifest-sha256", help="Required for independent regeneration")
    workflow.add_argument("--require-numerical", action="store_true",
                          help="Exit 2 unless steady grid, time step, relative RMS and sampling checks all hold")
    workflow.add_argument("--require-experiment", action="store_true",
                          help="Exit 2 unless this registered first prediction is within engineering tolerance")
    workflow.add_argument("--ledger", type=Path, help="Externally sealed first round, only for explicit release")
    workflow.add_argument("--ledger-sha256")
    workflow.add_argument("--release", type=Path, help="Explicit independent release for this trial only")
    next_time = sub.add_parser("prepare-time-step", help="Freeze a refined or extended sibling, without a grant")
    next_time.add_argument("parent_run", type=Path)
    next_time.add_argument("project_slug")
    change = next_time.add_mutually_exclusive_group()
    change.add_argument("--extend-stride", type=int, help="Extend sampling in place of halving the step")
    change.add_argument("--tighten-residuals", type=float, metavar="FACTOR",
                        help="Divide all verified residual limits by FACTOR > 1, keeping the clock and fields fixed")
    time_study = sub.add_parser("time-step-study", help="Replay internal-flow transient levels, coarsest first")
    time_study.add_argument("runs", type=Path, nargs="+")
    time_study.add_argument("--require-statistics", action="store_true",
                            help="Require five two-turnover blocks, sampling and relative RMS checks for exit code 0")
    time_study.add_argument("--common-stride", type=int, metavar="N",
                            help="Plan five matched blocks at a nested interval of N coarse steps for three runs")
    time_study.add_argument("--extend-stride", type=int, help="Propose a longer schedule sampled every N steps")
    for command in (next_time, time_study):
        command.add_argument("--blocks", type=int, help="With --extend-stride, align N blocks of at least two turnovers each")
    study = sub.add_parser('study', help='Freeze, dispatch or rebuild an isolated design matrix')
    study.add_argument('action', choices=['preview', 'create', 'propose', 'approve', 'run', 'report', 'feedback', 'models', 'diagnose',
                                          'plan-experiments', 'compare-sections', 'endurance'])
    study.add_argument('path', type=Path, help='Project on preview/create; otherwise the study control run')
    study.add_argument('--plan', type=Path)
    study.add_argument('--point', help='Only propose, approve, or dispatch this design point')
    study.add_argument('--grantor', help='Human grantor identity for `study approve`')
    study.add_argument('--require-tty', action='store_true', help='Require interactive TTY confirmation for `study approve`')
    study.add_argument('--approval-token', help='HMAC approval token bound to definition_sha256[:16] for `study approve`')
    study.add_argument('--issued-at', type=int, help='Unix timestamp for HMAC TTL verification on `study approve`')
    study.add_argument('--resume', action='store_true', help='Explicitly continue a reconciled checkpoint')
    study.add_argument('--plot', action='store_true', help='Render verified comparative plots with report')
    study.add_argument('--field-display', choices=('smooth', 'cell'), default='smooth',
                       help='Display interpolated or original face values in study outlet maps')
    study.add_argument('--compare-control', type=Path, help='Paired section control or matched model study')

    features = sub.add_parser('geometry-features', help='Inspect a STEP/STP or ASCII IGES/IGS domain with FreeCAD.')
    features.add_argument('step', type=Path)
    domain = features.add_mutually_exclusive_group()
    domain.add_argument('--sealed-cavity', action='store_true', help='Inspect an enclosed void (sole cavity by default)')
    features.add_argument('--cavity-point-m', type=float, nargs=3, metavar=('X', 'Y', 'Z'),
                          help='Select a sealed cavity by a strictly interior point in global metres')
    domain.add_argument('--through-passage', action='store_true', help='Cap planar openings to extract a connected passage')
    features.add_argument('--draft-project', type=Path, help='Write a new verified STEP draft in the source project')
    features.add_argument('--selectors', type=Path, help='JSON object of named port constraints in solver SI coordinates')
    features.add_argument('--config-path', type=Path)

    cont = sub.add_parser('continue', help='Prepare an immutable continuation Run (+N iterations) from a finished v2 Run.')
    cont.add_argument('run_dir', type=Path, help='Source Run directory containing solve/final/final.cas.h5 and final.dat.h5')
    cont.add_argument('--extra-iterations', type=int, required=True, help='Positive iteration count for the continuation stage')
    cont.add_argument('--out-project', type=Path, help='Optional target sibling project directory path')
    cont.add_argument('--decision', help='Optional engineering decision note recorded in the continuation Run')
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
    route = sub.add_parser('mesh-route', help='Check STEP meshing compatibility, optionally freeze a separate Run')
    route.add_argument('run_dir', type=Path)
    route.add_argument('--config-path', type=Path)
    route.add_argument('--refinements', type=Path, help='Additional SI sizing balls as a JSON list')
    route.add_argument('--new-run', help='Freeze the compatible recipe without activating a grant')
    route.add_argument('--review-features', type=Path, help='Review registered STEP features offline using frozen mesh evidence')
    route.add_argument('--evidence-run', type=Path, help='An explicit second Run in the same project for offline review')
    local = sub.add_parser('mesh-local-check', help='Audit paired local sizing in a round duct or multiport plenum')
    local.add_argument('--plan', type=Path, required=True)
    local.add_argument('--plan-sha256', required=True)
    for option in ('--baseline', '--refined'):
        local.add_argument(option, type=Path, nargs=3, required=True, metavar=('RUN', 'PREVIEW', 'FOLDER'))
    mesh = sub.add_parser('mesh-build', help='Preview or submit the frozen mesh transaction')
    mesh.add_argument('run_dir', type=Path)
    mesh.add_argument('--preview-sha256')
    mesh.add_argument('--key')
    derive = sub.add_parser('mesh-derive', help='Create an unapproved child from a verified wall trial')
    derive.add_argument('run_dir', type=Path)
    derive.add_argument('child_id')
    derive.add_argument('--field')
    derive.add_argument('--method', choices=['gmsh-hxt-bl-poly', 'fluent-watertight-polyhexcore'])
    derive.add_argument('--axis', nargs=3, type=float)
    compare = sub.add_parser('mesh-compare', help='Compare verified trials with identical physics')
    compare.add_argument('runs', nargs=2, type=Path)
    estimate = sub.add_parser('mesh-estimate', help='Observed same-host resource envelope')
    estimate.add_argument('runs', nargs='+', type=Path)
    estimate.add_argument('--cells', type=int, required=True)
    estimate.add_argument('--stage', choices=('mesh', 'solve'), default='solve', help='Use only measurements of this stage.')
    layers = sub.add_parser('mesh-layers', help='Design bounded prism stack from SI flow scales')
    layers.add_argument('config', type=Path)

    p_doc = sub.add_parser("doctor", help="Check runtime environment and optional external adapters.")
    p_doc.add_argument("--json", action="store_true", dest="as_json")
    p_doc.add_argument("--check-license", action="store_true",
                       help="Launch and exit one isolated, single-core Fluent solver to verify checkout")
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
    p_cln.add_argument("--keep-latest", type=int, default=1)
    selection = p_cln.add_mutually_exclusive_group()
    selection.add_argument("--target-free-gb", type=float, help="Select only old verified worker sets until the free-space target in GB")
    selection.add_argument("--obsolete-segments", action="store_true", help="Select verified unreferenced older worker segments only")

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
    qualify = prof_sub.add_parser('qualify', help='Replay individual solver operations against verified cold reloads.')
    qualify.add_argument('runs', type=Path, nargs='+', help='Explicit completed solver Runs.')
    qualify.add_argument('--publish', action='store_true', help='Write qualified observations to the host evidence index.')
    qualify.add_argument('--delegated', action='store_true',
                         help='Allow recorded noninteractive CLI grants for complete v2 solver evidence only.')
    qualify.add_argument('--lock-path', type=Path, default=Path('.omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json'))
    replay.add_argument('runs', type=Path, nargs='*', help='Explicit Run paths. Omit to recheck the published index.')
    replay.add_argument('--publish', action='store_true', help='Index only if every explicitly supplied Run passes.')
    replay.add_argument('--lock-path', type=Path, default=Path('.omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json'))
    p_ps = prof_sub.add_parser("status", help="Show current profile-lock.json status.")
    p_ps.add_argument("--lock-path", type=Path, default=Path(".omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json"))

    p_grant = sub.add_parser("grant", help="Out-of-band Permission Grant administration.")
    grant_sub = p_grant.add_subparsers(dest="grant_cmd", required=True)
    p_gp = grant_sub.add_parser("propose", help="Create a pending-human Permission Grant proposal for a Run.")
    p_gp.add_argument("run_dir", type=Path)
    p_gp.add_argument("--actions", default=None, help="Comma-separated allowed actions (defaults to compute_required_actions).")
    p_gp.add_argument("--scope", default="write-approved", choices=["read-only", "write-approved", "full-delegation"])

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

    p_solve = sub.add_parser("solve", help="Queue or execute an authorized Run through the solve worker.")
    solve_sub = p_solve.add_subparsers(dest="solve_cmd", required=True)
    p_ss = solve_sub.add_parser("submit", help="Preview and enqueue a frozen solve job (requires active grant).")
    p_ss.add_argument("run_dir", type=Path)
    p_ss.add_argument("--backend", default="auto", choices=["auto", "pyfluent", "fake"])
    p_sr = solve_sub.add_parser("run", help="Run a queued solve job via the isolated worker.")
    p_sr.add_argument("run_dir", type=Path)
    p_sr.add_argument("--disk-reference", type=Path, help="Check space against a completed comparable Run before claiming")
    p_sr.add_argument("--prune-obsolete-segments", action="store_true",
                      help="After completion, prune verified old segments only with active deliver permission")
    p_disk = solve_sub.add_parser("disk-plan", help="Estimate file sizes for normal and frequent checkpointing")
    p_disk.add_argument("run_dir", type=Path)
    p_disk.add_argument("--reference", type=Path, required=True)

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

    p_mc = sub.add_parser("mesh-check", help="Run native Fluent 24.2 SP0 mesh.check() and mesh.quality() on any .msh/.cas.h5.")
    p_mc.add_argument("mesh_path", type=Path)
    p_mc.add_argument("--dimension", type=int, choices=(2, 3), default=3)
    from omp_platform.meshing.h5_audit import MESH_PROFILES
    p_mc.add_argument("--profile", choices=sorted(MESH_PROFILES), default="internal-steady-rans")
    p_mc.add_argument("--cores", type=int, default=1)
    p_mc.add_argument("--inventory", action="store_true", help="Require native bounds, volume and zone counts in 3D")

    p_rc = sub.add_parser("reopen-check", help="Cold-reopen .cas.h5/.dat.h5 in a fresh isolated Fluent process and verify N steps.")
    p_rc.add_argument("cas_path", type=Path)
    p_rc.add_argument("dat_path", type=Path)
    mode = p_rc.add_mutually_exclusive_group()
    mode.add_argument("--iterations", type=int, default=5)
    mode.add_argument("--inventory-only", action="store_true",
                      help="Measure fluid mass and, when enabled, total energy on the reloaded fields without iterating.")
    p_rc.add_argument("--dimension", type=int, choices=(2, 3), default=3)
    p_rc.add_argument("--cores", type=int, default=1)

    p_ing = sub.add_parser("ingest-run", help="Register external/custom-script Fluent outputs into RunStore audit chain.")
    p_ing.add_argument("run_dir", type=Path)
    p_ing.add_argument("--cas", type=Path, required=True, dest="cas_path")
    p_ing.add_argument("--dat", type=Path, default=None, dest="dat_path")
    p_ing.add_argument("--trn", type=Path, default=None, dest="trn_path")
    p_ing.add_argument("--decision", default="Ingested external Fluent run into RunStore audit chain")
    p_ing.add_argument("--producer", default="external-script")
    return parser
