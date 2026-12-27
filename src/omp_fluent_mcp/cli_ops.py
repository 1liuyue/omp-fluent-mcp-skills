"""Extracted CLI handlers for out-of-band approvals, transaction recovery, and solve job scheduling."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from omp_platform.jobs.supervision import host_budget_advisory
from omp_platform.project.manager import compute_required_actions
from omp_platform.security import OobAuthError, verify_oob_approval
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import Verdict

from .config import load_config


def _emit_hardening_note(res: dict[str, Any], auth: dict[str, Any]) -> None:
    if "hardening_note" in auth:
        res["hardening_note"] = auth["hardening_note"]
        print(f"[security] {auth['hardening_note']}", file=sys.stderr)


def handle_grant_propose(
    run_dir: Path,
    *,
    actions_csv: str | None = None,
    scope: str = "write-approved",
) -> dict[str, Any]:
    """Create a pending-human Permission Grant proposal with auto-computed actions and host budget advisory."""
    store = RunStore(run_dir)
    integrity = store.verify_spec_snapshot_integrity()
    spec = integrity.get("spec") if integrity.get("ok") else None
    if actions_csv:
        actions = list(dict.fromkeys(a.strip() for a in actions_csv.split(",") if a.strip()))
    elif isinstance(spec, dict) and spec.get("schema_version") in (2, 3):
        actions = compute_required_actions(spec)
    else:
        actions = ["solve"]
    proposal = store.propose_grant(scope=scope, allow_actions=actions, proposed_by="cli:grant-propose")
    out: dict[str, Any] = {
        "status": "ok",
        "run_dir": str(store.run_dir),
        "required_actions": actions,
        **proposal,
        "approval_command_tty": f"{proposal['approval_command']} --require-tty",
    }
    if isinstance(spec, dict) and spec.get("resource_limits"):
        out["host_budget_advisory"] = host_budget_advisory(
            store.run_dir,
            spec["resource_limits"],
            cell_count=(spec.get("source") or {}).get("cell_count"),
        )
    return out


def handle_grant_approve(args: Any) -> dict[str, Any]:
    """Approve a single Run grant out-of-band after verifying TTY/HMAC auth."""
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
    _emit_hardening_note(res, auth)
    return res


def handle_grant_approve_study(args: Any) -> dict[str, Any]:
    """Batch-approve multiple study Runs bound by their frozen spec_sha256 digest."""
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
    _emit_hardening_note(out, auth)
    return out


def handle_gate_approve(args: Any) -> dict[str, Any]:
    """Issue an out-of-band human gate verdict (including Physical PASS)."""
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
    res = store.set_gate(
        gate_id=args.gate_id,
        verdict=Verdict(args.verdict),
        reason=args.reason.strip(),
        allow_physical_pass=True,
        approver=args.reviewer.strip(),
        approval_method=auth["approval_method"],
    )
    _emit_hardening_note(res, auth)
    return res


def handle_recover_tx(args: Any) -> dict[str, Any]:
    """Explicitly reconcile an unknown-interrupted Saga transaction out-of-band."""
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
    _emit_hardening_note(res, auth)
    return res


def handle_solve_submit(run_dir: Path, *, backend_mode: str = "auto") -> dict[str, Any]:
    """Queue an authorized Run for worker execution via OmpMcpServer (never bypasses grant checks)."""
    from pyfluent_mcp_compat.server import OmpMcpServer

    resolved = Path(run_dir).resolve()
    root = resolved.parent.parent if resolved.parent.name == "runs" else resolved.parent
    srv = OmpMcpServer(backend_mode=backend_mode, allowed_roots=[root])
    phase = srv.call_tool("set_workflow_phase", {"run_dir": str(resolved), "layer": "solve"})
    if phase.get("status") != "ok":
        return phase
    return srv.call_tool("solve_control", {"run_dir": str(resolved), "action": "submit"})


def handle_solve_run(run_dir: Path, *, disk_reference=None, prune_obsolete=False) -> dict[str, Any]:
    """Execute one queued solve job serially in the foreground using omp_fluent_mcp.worker."""
    from omp_fluent_mcp.worker import process_job

    from omp_platform.project.cleanup import CleanupError, cleanup_run
    from omp_platform.project.disk_plan import plan_disk

    run = Path(run_dir).resolve()
    plan = plan_disk(run, disk_reference) if disk_reference else None
    if plan and not plan["fits_frequent"]:
        return dict(state="blocked", reason="insufficient_estimated_disk_space", disk_plan=plan)
    if prune_obsolete:
        store = RunStore(run)
        grant = store.get_active_grant()
        if (not grant or grant["scope"] == "read-only" or "deliver" not in grant["allow_actions"]
                or grant["grant_id"] != (store.get_kv("solve_job") or {}).get("grant_id")):
            raise CleanupError("permission_denied", "Pruning requires the queued job's active deliver grant.")
    result = (process_job(run, disk_reference=disk_reference, disk_preflight=plan)
              if plan is not None else process_job(run))
    if prune_obsolete and result["state"] == "completed" and not result.get("delivery_error"):
        try:
            if store.get_active_grant() != grant:
                raise CleanupError("permission_denied", "The job's grant changed during the solve.")
            result["cleanup"] = cleanup_run(run, dry_run=False, obsolete_segments=True)
        except (CleanupError, RunStoreError, OSError, ValueError) as exc:
            # A committed solve must never be requeued after a cleanup failure.
            result["cleanup_error"] = getattr(exc, "code", type(exc).__name__)
    return result
