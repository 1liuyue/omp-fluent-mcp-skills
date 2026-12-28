"""One explicit, pinned scheduling decision at a time. Never issue or activate a grant."""
from pathlib import Path

from omp_platform.jobs.supervision import host_budget_advisory
from omp_platform.post.internal_flow import _load
from omp_platform.project.disk_plan import plan_disk
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.studies.workflow import _snapshot, digest, match_seed, prepare
from omp_platform.studies.workflow_timing import time_advisory
from omp_platform.tx.permissions import required_solve_actions
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

from .cli_ops import handle_solve_run, handle_solve_submit


def _next(group):
    completed = []
    for stage, runs in (("steady",group.steady),("transient",group.clocks)):
        if stage == "transient" and runs:
            match_seed(group.plan["restart"],completed)
        for path in runs:
            store = RunStore(path)
            if (store.get_recovery_state() or {}).get("halted"):
                raise ValueError("halted_workflow_member")
            job = store.get_kv("solve_job")
            if job is None or job.get("state") == "queued":
                return store,stage,job
            if job.get("state") != "completed":
                raise ValueError("existing_job_requires_supervision")
            _,_,anchor,receipt,_,_,_ = _load(path)
            completed.append(dict(run_id=path.name, cells=anchor["spec"]["source"]["cell_count"],
                                  cas_sha256=receipt["cas_sha256"],dat_sha256=receipt["dat_sha256"]))
    return None,None,None


def _required(spec, prune):
    actions = required_solve_actions(spec,delivery=True)
    if prune and "deliver" not in actions:
        actions.append("deliver")
    return actions


def _blockers(spec, job, grant, disk, host, *, prune=False):
    issues = []
    if not disk["fits_frequent"]:
        issues.append("insufficient_estimated_disk_space")
    if not host["would_pass_admission"]:
        issues.append("worker_budget_unavailable")
    actions = _required(spec,prune)
    if (not grant or grant["scope"] not in ("write-approved","full-delegation")
            or grant.get("approval_method") not in ("oob-cli","oob-hmac-token","oob-tty")
            or not set(actions).issubset(grant["allow_actions"])
            or (job is not None and job["grant_id"] != grant["grant_id"])):
        issues.append("independent_grant_required")
    return issues


def _advance(store, job, reference, grant, *, prune=False):
    path = store.run_dir
    if prune and "deliver" not in grant["allow_actions"]:
        raise ValueError("pruning_requires_delivery")
    if store.get_kv("solve_job") != job or store.get_active_grant() != grant:
        raise ValueError("workflow_job_or_grant_changed")
    if job is None:
        result = handle_solve_submit(path,backend_mode="pyfluent")
        if result.get("status") != "ok" or (result.get("job") or {}).get("state") != "queued":
            raise ValueError("solve_submit_blocked")
        job = result["job"]
    current = store.get_kv("solve_job")
    if (not current or current["state"] != "queued" or current["job_id"] != job["job_id"]
            or current["grant_id"] != grant["grant_id"] or store.get_active_grant() != grant):
        raise ValueError("workflow_queue_changed")
    options = {"prune_obsolete": True} if prune else {}
    outcome = handle_solve_run(path,disk_reference=reference,**options)
    if outcome.get("state") != "completed":
        raise ValueError("solve_did_not_complete")
    *_, verified, _ = _load(path)
    if verified["job_id"] != job["job_id"]:
        raise ValueError("workflow_terminal_job_mismatch")
    result = dict(job_id=job["job_id"],state="completed",transaction_id=verified["detail"])
    if prune:
        cleanup = outcome.get("cleanup") or {}
        removed = cleanup.get("deleted")
        size = cleanup.get("deleted_file_bytes")
        if (cleanup.get("status") == "cleaned" and cleanup.get("dry_run") is False
                and cleanup.get("verdict") == MECHANICAL_MAX_VERDICT.value and not outcome.get("cleanup_error")
                and isinstance(removed,list) and type(size) is int and size >= 0):
            result["retention"] = dict(status="cleaned", removed_files=len(removed), reclaimed_bytes=size)
        else:
            result["retention"] = dict(status="unconfirmed",
                                       reason=outcome.get("cleanup_error") or "missing_cleanup_receipt")
    return result


def schedule(args):
    if (not args.plan_sha256 or not args.disk_reference or (args.action == "advance") != bool(args.run_id)
            or any(v is not None for v in (args.output,args.manifest_sha256,args.ledger,
                                           args.ledger_sha256,args.release))):
        raise ValueError("invalid_schedule_arguments")
    root = Path(args.root).resolve(strict=True)
    group = prepare(root,args.request,args.request_sha256)
    if digest(group.plan) != args.plan_sha256:
        raise ValueError("workflow_plan_changed")
    result = dict(plan_sha256=args.plan_sha256,physical_verdict=Verdict.UNKNOWN.value)
    store,stage,job = _next(group)
    if store is None:
        if args.action == "advance":
            raise ValueError("no_remaining_solve")
        group.recheck()
        return dict(result,status="complete_for_plan",
                    next_action="prepare_time_levels" if group.plan["missing_time_levels"] else "replay")
    run = store.run_dir
    if args.action == "advance" and args.run_id != run.name:
        raise ValueError("unexpected_next_run")
    target = Path(args.disk_reference)
    if target.anchor or ".." in target.parts:
        raise ValueError("relative_disk_reference_required")
    ref = resolve_confined_path(target,[root],must_exist=True)
    anchor = _snapshot(run)
    spec = anchor["spec"]
    if stage == "transient":
        index = group.clocks.index(run)
        result["time_advisory"] = (time_advisory(group.clocks[index-1], spec) if index else
                                   dict(status="unavailable", reason="first_time_level"))
    budget = host_budget_advisory(run,spec["resource_limits"],cell_count=spec["source"]["cell_count"])
    disk = plan_disk(run,ref)
    if disk["snapshot_sha256"] != group.sources[run]:
        raise ValueError("disk_plan_for_different_run")
    grant = store.get_active_grant()
    prune = args.prune_obsolete_segments
    reasons = _blockers(spec,job,grant,disk,budget,prune=prune)
    group.recheck()
    if sha256_file(args.request) != args.request_sha256:
        raise ValueError("workflow_request_changed")
    result.update(stage=stage,run_id=run.name,requested_cores=spec["resource_limits"]["max_cores"],
                  disk_plan=disk,host=budget,blockers=reasons,
                  required_actions=_required(spec,prune),queued=job is not None,
                  prune_obsolete_segments=prune)
    if reasons:
        return dict(result,status="blocked",requirements_met=False)
    if args.action == "schedule":
        return dict(result,status="ready")
    outcome = _advance(store,job,ref,grant,prune=prune)
    if prune and outcome["retention"]["status"] != "cleaned":
        result["requirements_met"] = False
    return dict(result,status="completed_one",outcome=outcome)
