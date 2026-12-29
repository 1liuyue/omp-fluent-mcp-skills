"""CLI handlers for autonomous task admission, gate verdicts, transaction recovery, and solve job scheduling."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx.admission import admit_task as admit_interval
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.profile import DEFAULT_PROFILE, capability_matrix

from .config import load_config


def task_store(run_dir: Path) -> RunStore:
    from pyfluent_mcp_compat.server import resolve_default_allowed_roots

    roots = resolve_default_allowed_roots()
    run = resolve_confined_path(run_dir.absolute(), roots, must_exist=True)
    resolve_confined_path(run.parent.parent, roots, must_exist=True)
    for rel in (".evidence/state.db", "input/spec-snapshot.json"):
        resolve_confined_path(run / rel, [run], must_exist=True)
    return RunStore(run)


def prepare_task_cad(run_dir: Path) -> dict[str, Any]:
    """Explicit external inspection for a requested STEP build, never a preview side effect."""
    import shutil
    from omp_platform.meshing.routing import prepare_cad

    store = task_store(run_dir)
    return prepare_cad(store.run_dir, load_config().freecad_exe or shutil.which("freecadcmd"))


def admit_task(
    run_dir: Path,
    *,
    operation: str | None = None,
    check_only: bool = False,
    verify_selection=None,
) -> dict[str, Any]:
    """Verify frozen inputs, resource budgets, and stop fences without requiring human approval."""
    def capabilities(dimension):
        return capability_matrix(DEFAULT_PROFILE, dimension=dimension, mode="solver", backend_status="available")

    return admit_interval(
        task_store(run_dir),
        operation,
        matrix=capabilities,
        check_only=check_only,
        verify_selection=verify_selection,
    )


def handle_gate_approve(args: Any) -> dict[str, Any]:
    """Record an evidence-checked gate verdict directly."""
    store = RunStore(args.run_dir)
    if store.is_read_only():
        raise RunStoreError("read_only_locked")
    integrity = store.verify_spec_snapshot_integrity()
    if args.verdict in (Verdict.PASS.value, Verdict.EVIDENCE_COMPLETE.value) and integrity.get("anchored"):
        store.require_task_not_stopped(integrity)
    current = None
    if args.gate_id == "environment" or args.verdict == Verdict.PASS.value:
        spec = integrity.get("spec") or {}
        if spec.get("source"):
            current = capability_matrix(
                DEFAULT_PROFILE,
                dimension=spec["source"]["dimension"],
                mode="solver",
                backend_status="available",
            )
    return store.set_gate(
        gate_id=args.gate_id,
        verdict=Verdict(args.verdict),
        reason=args.reason.strip(),
        approver=args.reviewer.strip(),
        approval_method="autonomous",
        current_profile=current,
    )


def handle_recover_tx(args: Any) -> dict[str, Any]:
    """Reconcile a pending (dead-owner) or unknown-interrupted Saga transaction directly."""
    store = RunStore(args.run_dir)
    res = store.recover_transaction(
        tx_id=args.tx,
        resolution=args.resolution,
        operator=args.operator,
        approval_method="autonomous-reconcile",
    )
    res["approval_method"] = "autonomous-reconcile"
    return res


def handle_solve_submit(run_dir: Path, *, backend_mode: str = "auto", task_scope: str = "solve") -> dict[str, Any]:
    """Queue a frozen Run for worker execution directly without human approval."""
    from pyfluent_mcp_compat.server import OmpMcpServer

    if task_scope not in ("full", "solve"):
        raise RunStoreError("operation_outside_task")
    raw_run = Path(run_dir)
    abs_run = raw_run if raw_run.is_absolute() else raw_run.absolute()
    resolved = resolve_confined_path(abs_run, [abs_run.parent], must_exist=True)
    root = resolved.parent.parent if resolved.parent.name == "runs" else resolved.parent
    srv = OmpMcpServer(backend_mode=backend_mode, allowed_roots=[root])
    phase = srv.call_tool("set_workflow_phase", {"run_dir": str(resolved), "layer": "solve"})
    if phase.get("status") != "ok":
        return phase
    if srv.backend.backend_status == "available":
        admit_task(resolved, operation="solve")
    return srv.call_tool("solve_control", {"run_dir": str(resolved), "action": "submit"})


def handle_solve_run(run_dir: Path, *, disk_reference=None, prune_obsolete=False) -> dict[str, Any]:
    """Execute one queued solve job serially in the foreground using omp_fluent_mcp.worker."""
    from omp_fluent_mcp.worker import process_job

    from omp_platform.post.outcomes import completed_job, project_result
    from omp_platform.project.cleanup import CleanupError, cleanup_run
    from omp_platform.project.disk_plan import plan_disk

    run = Path(run_dir).resolve()
    store = RunStore(run)
    with store.read_snapshot() as view:
        job = view.get_kv("solve_job")
    reopened = job and job["state"] == "completed"
    if job and not reopened and job["state"] != "queued":
        from omp_platform.post.assessment import assess_run

        review = assess_run(store, scope="solve")
        reason = next(iter(review["execution"]["reason_codes"]), "job_not_queued")
        return project_result("solve run", dict(job, reason=reason), assessment=review)
    if reopened and not prune_obsolete:
        return completed_job(store)
    plan = plan_disk(run, disk_reference) if disk_reference and not reopened else None
    if plan and not plan["fits_frequent"]:
        return project_result(
            "solve run",
            dict(state="blocked", reason="insufficient_estimated_disk_space", disk_plan=plan),
            store=store,
            scope="solve",
        )
    if reopened:
        result = completed_job(store)
    else:
        options = {"disk_reference": disk_reference, "disk_preflight": plan} if plan is not None else {}
        result = process_job(run, **options)
    if not prune_obsolete:
        return result
    result = project_result("solve run", result, store=store, scope="solve")
    if result["command_outcome"]["met"]:
        try:
            result["cleanup"] = cleanup_run(run, dry_run=False, obsolete_segments=True)
        except (CleanupError, RunStoreError, OSError, ValueError) as exc:
            result["cleanup_error"] = getattr(exc, "code", type(exc).__name__)
            return project_result("solve run", result)
    return result


def handle_run_pipeline(
    target: Path,
    *,
    run_id: str | None = None,
    decision: str = "Autonomous simulation pipeline",
    until: str = "deliver",
    backend_mode: str = "auto",
    prepare_cad: bool = True,
    disk_reference: Path | None = None,
    prune_obsolete: bool = False,
) -> dict[str, Any]:
    """Single-entry autonomous pipeline: check -> freeze -> [mesh] -> [solve] -> [deliver].

    Preserves every mechanical guardrail (immutable inputs, snapshot SHA-256, workstation
    slots, Saga transactions, stop-task, read-only locks, and objective report verification)
    while removing manual preview_sha256 / multi-command hand-offs.
    """
    from omp_platform.post.assessment import assess_run
    from omp_platform.post.report import build_offline_report, check_report_sync
    from omp_platform.project import check_project, init_project_run
    from omp_platform.tx import SagaError
    from omp_platform.tx.binding import BindingError
    from pyfluent_mcp_compat.handlers_solve import preview_transaction
    from pyfluent_mcp_compat.server import OmpMcpServer

    if until not in ("check", "freeze", "mesh", "solve", "deliver"):
        raise ValueError(f"Unsupported --until stage: {until!r}")

    resolved = Path(target).resolve(strict=True)
    stages: dict[str, Any] = {}
    if (resolved / ".evidence" / "state.db").is_file() and resolved.parent.name == "runs":
        run_dir = resolved
        project_dir = run_dir.parent.parent
        check = check_project(project_dir)
        stages["check"] = check
    else:
        project_dir = resolved
        check = check_project(project_dir)
        stages["check"] = check
        if check.get("status") != "ok":
            return {"status": "blocked", "stage": "check", "project_dir": str(project_dir), "stages": stages}
        if until == "check":
            return {"status": "ok", "stage": "check", "project_dir": str(project_dir), "stages": stages}
        created = init_project_run(project_dir, decision=decision, run_id=run_id)
        run_dir = Path(created["run_dir"]).resolve()
        stages["freeze"] = {"run_dir": str(run_dir), "run_id": run_dir.name}
        if until == "freeze":
            return {"status": "ok", "stage": "freeze", "run_dir": str(run_dir), "run_id": run_dir.name, "stages": stages}

    store = RunStore(run_dir)
    if store.is_read_only():
        raise RunStoreError("read_only_locked")
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity["ok"] or not integrity.get("anchored"):
        raise RunStoreError(integrity.get("error_code") or "invalid_spec_snapshot")
    store.require_task_not_stopped(integrity)
    spec = integrity["spec"]

    needs_mesh = bool(spec.get("mesh") and spec.get("source", {}).get("kind") in ("step", "cad"))
    has_committed_mesh = any(t["layer"] == "mesh" and t["status"] == "committed" for t in store.list_transactions())
    if needs_mesh and not has_committed_mesh:
        if spec.get("source", {}).get("kind") == "step" and prepare_cad and not store.get_kv("cad_features"):
            cad_res = prepare_task_cad(run_dir)
            stages["prepare_cad"] = cad_res
            if cad_res.get("status") != "ok":
                return {"status": "blocked", "stage": "prepare_cad", "run_dir": str(run_dir), "stages": stages}
        mesh_backend = "pyfluent" if backend_mode == "auto" else backend_mode
        server = OmpMcpServer(backend_mode=mesh_backend, allowed_roots=[project_dir])
        try:
            preview = preview_transaction(server, store, "mesh", {"build_mesh": True})
        except (BindingError, SagaError) as exc:
            stages["mesh_preview"] = {"status": "blocked", "error_code": exc.code, "reason": str(exc)}
            return {"status": "blocked", "stage": "mesh_preview", "run_dir": str(run_dir), "stages": stages}
        stages["mesh_preview"] = {"status": preview.get("status"), "preview_sha256": preview.get("preview_sha256")}
        if preview.get("status") != "preview":
            return {"status": "blocked", "stage": "mesh_preview", "run_dir": str(run_dir), "stages": stages}
        admit_task(run_dir, operation="mesh")
        phase = server.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "mesh"})
        if phase.get("status") != "ok":
            stages["mesh"] = phase
            return {"status": "blocked", "stage": "mesh", "run_dir": str(run_dir), "stages": stages}
        key = f"mesh:{run_dir.name}:{preview['preview_sha256'][:12]}"
        mesh_res = server.call_tool(
            "cfd_transaction",
            {
                "run_dir": str(run_dir),
                "patch": {"build_mesh": True},
                "dry_run": False,
                "idempotency_key": key,
                "preview_sha256": preview["preview_sha256"],
            },
        )
        stages["mesh"] = mesh_res
        if mesh_res.get("status") != "committed":
            return {"status": "blocked", "stage": "mesh", "run_dir": str(run_dir), "stages": stages}
    if until == "mesh" or not spec.get("solution"):
        return {"status": "ok", "stage": "mesh", "run_dir": str(run_dir), "run_id": run_dir.name, "stages": stages}

    job = store.get_kv("solve_job")
    if not job:
        sub = handle_solve_submit(run_dir, backend_mode=backend_mode, task_scope="solve")
        stages["solve_submit"] = sub
        if sub.get("status") not in ("ok", "queued") and not (sub.get("job") or {}).get("state") == "queued":
            return {"status": "blocked", "stage": "solve_submit", "run_dir": str(run_dir), "stages": stages}
    solve_res = handle_solve_run(run_dir, disk_reference=disk_reference, prune_obsolete=prune_obsolete)
    stages["solve"] = solve_res
    if not (solve_res.get("command_outcome") or {}).get("met"):
        return {"status": "blocked", "stage": "solve", "run_dir": str(run_dir), "stages": stages}
    if until == "solve":
        return {"status": "ok", "stage": "solve", "run_dir": str(run_dir), "run_id": run_dir.name, "stages": stages}

    report = build_offline_report(run_dir)
    sync = check_report_sync(run_dir)
    stages["deliver"] = {"report_path": report.get("report_path"), "report_sync": sync}
    assessment = assess_run(store, scope="full", depth="full")
    return {
        "status": "ok" if sync.get("status") == "ok" else "blocked",
        "stage": "deliver",
        "run_dir": str(run_dir),
        "run_id": run_dir.name,
        "stages": stages,
        "assessment": assessment,
    }
