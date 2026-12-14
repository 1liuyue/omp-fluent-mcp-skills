"""Transactional CFD execution engine (``apply_cfd_transaction``).

Wraps solver mutations in an atomic 5-gate pipeline:
  1. Static AST/contract validation (``backend.validate_code``)
  2. Before-state checkpoint (``resilient_control(checkpoint)`` or ``capture_snapshot``)
  3. Controlled patch execution (``backend.run_code``)
  4. Optional bounded verification iterations + live monitor/autopilot telemetry check
  5. Commit on healthy telemetry, or automatic rollback on execution error / NaN / divergence.
"""
from __future__ import annotations

import math
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .error_receipt import error_envelope, recovery_directive
from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()
from omp_platform.autopilot import evaluate_telemetry  # noqa: E402


async def _emit_progress(ctx: Any, step: float, total: float, message: str) -> None:
    if ctx is None:
        return
    report = getattr(ctx, "report_progress", None)
    if callable(report):
        try:
            await report(progress=step, total=total, message=message)
        except Exception:  # noqa: BLE001 - progress streaming is best-effort
            pass


def _has_non_finite_monitor(monitors_payload: dict[str, Any]) -> bool:
    sets = monitors_payload.get("monitor_sets") or monitors_payload.get("sets") or {}
    if not isinstance(sets, dict):
        return False
    for info in sets.values():
        if not isinstance(info, dict):
            continue
        if int(info.get("non_finite_count") or 0) > 0:
            return True
        tail = info.get("tail") or info.get("values") or []
        if isinstance(tail, list):
            for v in tail:
                if isinstance(v, (int, float)) and not math.isfinite(float(v)):
                    return True
    return False


def _extract_residual_series(monitors_payload: dict[str, Any]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    sets = monitors_payload.get("monitor_sets") or monitors_payload.get("sets") or {}
    if not isinstance(sets, dict):
        return out
    for name, info in sets.items():
        if not isinstance(info, dict):
            continue
        series = info.get("series")
        if isinstance(series, dict):
            for sub_name, vals in series.items():
                if isinstance(vals, list):
                    nums = [float(v) for v in vals if isinstance(v, (int, float)) and math.isfinite(float(v))]
                    if nums:
                        out[str(sub_name)] = nums
        else:
            tail = info.get("tail") or info.get("values") or []
            if isinstance(tail, list):
                nums = [float(v) for v in tail if isinstance(v, (int, float)) and math.isfinite(float(v))]
                if nums:
                    out[str(name)] = nums
    return out


async def apply_cfd_transaction_tool(
    backend: Any,
    *,
    patch_code: str,
    verify_iters: int = 0,
    monitor_sets: list[str] | None = None,
    rollback_on: list[str] | None = None,
    snapshot_dir: str | None = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """Execute a validated, checkpointed, auto-rollback CFD mutation transaction."""
    tx_id = f"tx-{uuid.uuid4().hex[:10]}"
    triggers = {str(t).strip().lower() for t in (rollback_on or ["diverged", "pre_divergence", "nan", "error"])}
    total_steps = 5.0 if verify_iters > 0 else 4.0

    if not patch_code or not patch_code.strip():
        return error_envelope(
            error_code="invalid_arguments",
            message="patch_code must be a non-empty Python snippet",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            transaction_id=tx_id,
            transaction_status="aborted_validation",
        )
    if verify_iters < 0 or verify_iters > 200:
        return error_envelope(
            error_code="invalid_arguments",
            message="verify_iters must be between 0 and 200 for bounded transactional verification",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            transaction_id=tx_id,
            transaction_status="aborted_validation",
        )

    # Gate 1: Static validation (supports both dict {valid/status} and RunCodeResult.status)
    await _emit_progress(ctx, 1.0, total_steps, f"[{tx_id}] validating patch_code")
    val_res = await backend.validate_code(patch_code)
    if isinstance(val_res, dict):
        if "valid" in val_res:
            val_ok = bool(val_res["valid"])
        else:
            val_ok = str(val_res.get("status", "")).lower() == "ok"
    else:
        if hasattr(val_res, "status"):
            val_ok = str(getattr(val_res, "status", "")).lower() == "ok"
        elif hasattr(val_res, "valid"):
            val_ok = bool(getattr(val_res, "valid"))
        else:
            val_ok = False
    if not val_ok:
        val_payload = (
            val_res
            if isinstance(val_res, dict)
            else (val_res.model_dump() if hasattr(val_res, "model_dump") else getattr(val_res, "__dict__", str(val_res)))
        )
        return error_envelope(
            error_code="validation_failed",
            message="patch_code failed static validation; solver untouched.",
            error_class="validation",
            recovery=recovery_directive(
                "fix_arguments",
                hint="fix patch_code until validate_code accepts it; solver untouched",
            ),
            transaction_id=tx_id,
            transaction_status="aborted_validation",
            validation=val_payload,
        )

    # Gate 2: Before-state checkpoint (prefer resilient checkpoint, else settings snapshot)
    await _emit_progress(ctx, 2.0, total_steps, f"[{tx_id}] capturing rollback checkpoint")
    rollback_mode = "none"
    snapshot_path: str | None = None
    before_iter = None
    try:
        raw_iter = backend._actual_iteration() if hasattr(backend, "_actual_iteration") else None
        before_iter = raw_iter[0] if isinstance(raw_iter, (tuple, list)) and raw_iter else raw_iter
    except Exception:  # noqa: BLE001
        before_iter = None

    checkpoint_info: dict[str, Any] = {}
    resilient_fn = getattr(backend, "resilient_control", None)
    if callable(resilient_fn):
        try:
            cp = await resilient_fn(action="checkpoint", name=tx_id)
            if isinstance(cp, dict) and cp.get("status") == "ok":
                rollback_mode = "resilient_rollback"
                checkpoint_info = cp
        except Exception:  # noqa: BLE001
            pass

    if rollback_mode == "none":
        snap_fn = getattr(backend, "capture_snapshot", None)
        if callable(snap_fn):
            base_dir = Path(snapshot_dir).expanduser().resolve() if snapshot_dir else Path(tempfile.mkdtemp(prefix="omp_tx_"))
            base_dir.mkdir(parents=True, exist_ok=True)
            snap_file = base_dir / f"{tx_id}_before.cas.h5"
            try:
                snap = await snap_fn(out_file=str(snap_file), overwrite=True)
                if isinstance(snap, dict) and snap.get("status") == "ok":
                    rollback_mode = "snapshot_restore"
                    snapshot_path = str(snap_file)
                    checkpoint_info = snap
                else:
                    checkpoint_info = snap if isinstance(snap, dict) else {"warning": str(snap)}
            except Exception as exc:  # noqa: BLE001
                checkpoint_info = {"warning": f"snapshot capture skipped: {exc}"}

    async def _do_rollback(reason: str) -> dict[str, Any]:
        proof: dict[str, Any] = {"reason": reason, "mode": rollback_mode, "ok": False}
        if rollback_mode == "resilient_rollback" and callable(resilient_fn):
            try:
                rb = await resilient_fn(action="rollback", name=tx_id)
                proof["result"] = rb
                proof["ok"] = isinstance(rb, dict) and rb.get("status") == "ok"
            except Exception as exc:  # noqa: BLE001
                proof["error"] = f"{type(exc).__name__}: {exc}"
        elif rollback_mode == "snapshot_restore" and snapshot_path:
            apply_fn = getattr(backend, "apply_snapshot", None)
            if callable(apply_fn):
                try:
                    rb = await apply_fn(case_file=snapshot_path, include_mesh=False)
                    proof["result"] = rb
                    proof["ok"] = isinstance(rb, dict) and rb.get("status") == "ok"
                    proof["data_restored"] = False
                    if verify_iters > 0:
                        proof["disclosure"] = (
                            "CaseSnapshot restores setup/settings only and does not restore .dat.h5 solution "
                            "fields; connect with resilient_mode=True for full solution-data rollback."
                        )
                except Exception as exc:  # noqa: BLE001
                    proof["error"] = f"{type(exc).__name__}: {exc}"
        else:
            proof["note"] = "no live checkpoint/snapshot available for automatic rollback"
        return proof

    # Gate 3: Apply patch
    await _emit_progress(ctx, 3.0, total_steps, f"[{tx_id}] applying patch_code")
    exec_res = await backend.run_code(patch_code)
    exec_status = exec_res.get("status") if isinstance(exec_res, dict) else getattr(exec_res, "status", "error")
    exec_stderr = exec_res.get("stderr") if isinstance(exec_res, dict) else getattr(exec_res, "stderr", "")
    exec_stdout = exec_res.get("stdout") if isinstance(exec_res, dict) else getattr(exec_res, "stdout", "")

    if exec_status != "ok":
        rb_proof = await _do_rollback(f"patch execution failed: {exec_stderr or exec_status}") if "error" in triggers else None
        rolled_back = bool(rb_proof)
        return error_envelope(
            error_code="transaction_rolled_back" if rolled_back else "transaction_failed",
            message=(
                "patch execution failed and rollback was attempted"
                if rolled_back
                else "patch execution failed; rollback was not triggered"
            ),
            error_class="integrity" if rolled_back else "internal",
            recovery=recovery_directive(
                "rollback" if rolled_back else "retry",
                retryable=not rolled_back,
                hint="inspect rollback_proof before retrying",
            ),
            transaction_id=tx_id,
            transaction_status="rolled_back" if rolled_back else "failed",
            before_iteration=before_iter,
            checkpoint=checkpoint_info,
            execution={"status": exec_status, "stdout": exec_stdout, "stderr": exec_stderr},
            rollback_proof=rb_proof,
        )

    # Gate 4: Optional bounded verification iterations + autopilot telemetry
    verify_info: dict[str, Any] | None = None
    autopilot_dict: dict[str, Any] | None = None
    rollback_reason: str | None = None

    if verify_iters > 0:
        await _emit_progress(ctx, 4.0, total_steps, f"[{tx_id}] running {verify_iters} verification iterations")
        iter_snippet = f"session.settings.solution.run_calculation.iterate(iter_count={int(verify_iters)})"
        iter_res = await backend.run_code(iter_snippet)
        iter_status = iter_res.get("status") if isinstance(iter_res, dict) else getattr(iter_res, "status", "error")
        verify_info = {
            "requested_iters": int(verify_iters),
            "status": iter_status,
            "stderr": iter_res.get("stderr") if isinstance(iter_res, dict) else getattr(iter_res, "stderr", ""),
        }
        if rollback_mode == "resilient_rollback" and callable(resilient_fn):
            try:
                st = await resilient_fn(action="status")
                if isinstance(st, dict) and st.get("last_outcome") is not None:
                    verify_info["resilient_last_outcome"] = st.get("last_outcome")
            except Exception:  # noqa: BLE001
                pass
        if iter_status != "ok" and "error" in triggers:
            rollback_reason = f"verification iterate() failed: {verify_info['stderr'] or iter_status}"
        else:
            get_mon = getattr(backend, "get_monitors", None)
            if callable(get_mon):
                mon_payload = await get_mon(monitor_sets=monitor_sets)
                if isinstance(mon_payload, dict) and mon_payload.get("status") == "ok":
                    if "nan" in triggers and _has_non_finite_monitor(mon_payload):
                        rollback_reason = "non-finite (NaN/Inf) monitor value detected during verification"
                    else:
                        residuals = _extract_residual_series(mon_payload)
                        if residuals:
                            decision = evaluate_telemetry(residuals)
                            autopilot_dict = decision.to_dict()
                            if decision.state.lower() in triggers:
                                rollback_reason = f"autopilot triggered rollback: state={decision.state}"

    # Gate 5: Commit or rollback
    if rollback_reason is not None:
        await _emit_progress(ctx, total_steps, total_steps, f"[{tx_id}] rolling back: {rollback_reason}")
        rb_proof = await _do_rollback(rollback_reason)
        return error_envelope(
            error_code="transaction_rolled_back",
            message=rollback_reason,
            error_class="integrity",
            recovery=recovery_directive(
                "rollback",
                hint="inspect rollback_proof and verification before retrying",
            ),
            transaction_id=tx_id,
            transaction_status="rolled_back",
            before_iteration=before_iter,
            checkpoint=checkpoint_info,
            verification=verify_info,
            autopilot=autopilot_dict,
            rollback_proof=rb_proof,
        )

    after_iter = None
    try:
        raw_after = backend._actual_iteration() if hasattr(backend, "_actual_iteration") else None
        after_iter = raw_after[0] if isinstance(raw_after, (tuple, list)) and raw_after else raw_after
    except Exception:  # noqa: BLE001
        after_iter = None

    await _emit_progress(ctx, total_steps, total_steps, f"[{tx_id}] committed")
    return {
        "status": "ok",
        "transaction_id": tx_id,
        "transaction_status": "committed",
        "before_iteration": before_iter,
        "after_iteration": after_iter,
        "rollback_mode_armed": rollback_mode,
        "checkpoint": checkpoint_info,
        "execution": {"status": exec_status, "stdout": exec_stdout, "stderr": exec_stderr},
        "verification": verify_info,
        "autopilot": autopilot_dict,
    }
