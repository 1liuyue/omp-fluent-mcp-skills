"""MCP adapter for ``apply_cfd_transaction`` over the Approved Transaction.

This module owns **no** transaction lifecycle. Validation ordering, checkpoint
arming, strict readback, bounded verification, rollback proof, idempotency,
contention and receipt persistence all live in
:class:`omp_platform.approved_transaction.ApprovedTransaction`. The adapter only

* binds one PyFluent backend to the canonical ``WriteOperation`` seam,
* projects the canonical receipt onto the MCP result, and
* maps lifecycle failures onto the canonical error envelope.

A Fluent Write is never applied unless the call declares a run, a Workflow
Step, a capability, an expected readback or verification probe, and an
idempotency key. A snapshot-only checkpoint is disclosed as setup/settings-only
and can never stand in for a solution-data rollback.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional
from uuid import uuid4

from .error_receipt import error_envelope, recovery_directive
from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()
from omp_platform.approved_transaction import (  # noqa: E402
    ApprovedTransaction,
    AsyncResilientCheckpointAdapter,
    CaseSnapshotCheckpointAdapter,
    FallbackCheckpointAdapter,
    TransactionBlocked,
    TransactionConflict,
    TransactionContention,
    TransactionFailed,
    TransactionResult,
    TransactionRevisionConflict,
    ValidationOutcome,
    VerificationOutcome,
    states_equal,
)
from omp_platform.autopilot import evaluate_telemetry  # noqa: E402

MAX_VERIFY_ITERS = 200

#: A write always rolls back these outcomes, whatever the caller adds.
MANDATORY_ROLLBACK_TRIGGERS = frozenset(
    {"nan", "inf", "pre_divergence", "diverged", "error"}
)

#: Telemetry states a caller may promote to an additional rollback trigger.
OPTIONAL_ROLLBACK_TRIGGERS = frozenset(
    {"oscillating", "stalled", "monitor_drifting", "resource_pressure"}
)

ROLLBACK_TRIGGERS = MANDATORY_ROLLBACK_TRIGGERS | OPTIONAL_ROLLBACK_TRIGGERS

SOLUTION_WRITE_SCOPES = frozenset({"solution", "mesh", "case"})
WRITE_SCOPES = frozenset({"settings", "setup"}) | SOLUTION_WRITE_SCOPES


async def _emit_progress(ctx: Any, step: float, total: float, message: str) -> None:
    if ctx is None:
        return
    report = getattr(ctx, "report_progress", None)
    if callable(report):
        try:
            await report(progress=step, total=total, message=message)
        except Exception:  # noqa: BLE001 - progress streaming is best-effort
            pass


async def _maybe_await(value: Any) -> Any:
    import inspect

    if inspect.isawaitable(value):
        return await value
    return value


def _result_field(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, Mapping):
        return result.get(name, default)
    return getattr(result, name, default)


def _monitor_sets(monitors_payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the live monitor mapping across supported backend payload shapes."""
    for key in ("monitor_sets", "sets", "results"):
        value = monitors_payload.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _series_values(value: Any) -> list[Any]:
    """Return one series from either legacy lists or canonical live objects."""
    if isinstance(value, Mapping):
        value = value.get("values")
    return value if isinstance(value, list) else []


def _has_non_finite_monitor(monitors_payload: dict[str, Any]) -> bool:
    sets = _monitor_sets(monitors_payload)
    if not isinstance(sets, Mapping):
        return False
    for info in sets.values():
        if not isinstance(info, dict):
            continue
        if int(info.get("non_finite_count") or 0) > 0:
            return True
        for key in ("tail", "values"):
            values = info.get(key)
            if isinstance(values, list):
                for value in values:
                    if isinstance(value, (int, float)) and not math.isfinite(
                        float(value)
                    ):
                        return True
        series = info.get("series")
        if isinstance(series, dict):
            for values in series.values():
                for value in _series_values(values):
                    if isinstance(value, (int, float)) and not math.isfinite(
                        float(value)
                    ):
                        return True
    return False


def _extract_residual_series(monitors_payload: dict[str, Any]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    sets = _monitor_sets(monitors_payload)
    if not isinstance(sets, Mapping):
        return out
    for name, info in sets.items():
        if not isinstance(info, dict):
            continue
        series = info.get("series")
        if isinstance(series, dict):
            for sub_name, values in series.items():
                values = _series_values(values)
                if values:
                    numbers = [
                        float(value)
                        for value in values
                        if isinstance(value, (int, float)) and math.isfinite(float(value))
                    ]
                    if numbers:
                        out[str(sub_name)] = numbers
        else:
            tail = info.get("tail") or info.get("values") or []
            if isinstance(tail, list):
                numbers = [
                    float(value)
                    for value in tail
                    if isinstance(value, (int, float)) and math.isfinite(float(value))
                ]
                if numbers:
                    out[str(name)] = numbers
    return out


def _validation_outcome(result: Any) -> ValidationOutcome:
    if isinstance(result, Mapping):
        if "valid" in result:
            valid = bool(result["valid"])
        else:
            valid = str(result.get("status", "")).lower() == "ok"
        detail = dict(result)
    else:
        valid = str(getattr(result, "status", "")).lower() == "ok"
        dump = getattr(result, "model_dump", None)
        if callable(dump):
            try:
                detail = dict(dump())
            except Exception:  # noqa: BLE001 - keep the verdict, drop the detail
                detail = {}
        elif hasattr(result, "__dict__"):
            detail = {
                key: value
                for key, value in vars(result).items()
                if not key.startswith("_")
            }
        else:
            detail = {"result": str(result)}
    error = None
    if not valid:
        error = str(
            detail.get("message")
            or detail.get("error")
            or detail.get("error_code")
            or "static validation failed"
        )
    return ValidationOutcome(valid=valid, detail=detail, error=error)


class _BackendWriteBase:
    """Shared backend write mechanics bound to the canonical transaction lifecycle."""

    def __init__(
        self,
        backend: Any,
        *,
        expected_readback: Mapping[str, Any] | None,
        verification_probe: Mapping[str, Any] | None,
        monitor_sets: list[str] | None,
        verify_iters: int,
        triggers: frozenset[str],
        write_scope: str,
        ctx: Any = None,
    ) -> None:
        self._backend = backend
        self._expected = dict(expected_readback or {})
        self._probe = dict(verification_probe) if verification_probe else None
        self._monitor_sets = (
            list(monitor_sets)
            if monitor_sets is not None
            else (self._probe or {}).get("monitor_sets")
        )
        self._verify_iters = int(verify_iters)
        self._triggers = triggers
        self.write_scope = write_scope
        self.requires_solution_rollback = (
            write_scope in SOLUTION_WRITE_SCOPES or self._verify_iters > 0
        )
        self._ctx = ctx
        self._total = 5.0 if (self._verify_iters > 0 or self._probe) else 4.0
        self.execution: dict[str, Any] | None = None
        self.verification: dict[str, Any] | None = None
        self.autopilot: dict[str, Any] | None = None
        self.before_iteration: Any = None
        self.after_iteration: Any = None

    async def _iteration(self) -> Any:
        getter = getattr(self._backend, "_actual_iteration", None)
        if not callable(getter):
            return None
        raw = await _maybe_await(getter())
        if isinstance(raw, (tuple, list)) and raw:
            return raw[0]
        return raw

    async def _get_state(self, paths: list[str]) -> Any:
        getter = getattr(self._backend, "get_state", None)
        if not callable(getter):
            raise RuntimeError("backend has no get_state readback")
        return await _maybe_await(getter(paths=list(paths)))

    async def before(self) -> Any:
        await _emit_progress(
            self._ctx, 2.0, self._total, "reading before-state and arming checkpoint"
        )
        self.before_iteration = await self._iteration()
        if not self._expected:
            return None
        return await self._get_state(list(self._expected))

    async def readback(self) -> Any:
        if not self._expected:
            return None
        return await self._get_state(list(self._expected))

    async def requested(self) -> Any:
        if self._expected:
            return {"expected_readback": self._expected}
        return {"verification_probe": self._probe}

    async def readback_matches(self, observed: Any) -> bool:
        if not self._expected:
            return True
        if not isinstance(observed, Mapping):
            return False
        for path, expected in self._expected.items():
            if path not in observed:
                return False
            if not states_equal(observed[path], expected):
                return False
        return True

    async def verify(self) -> VerificationOutcome:
        if self._verify_iters > 0:
            await _emit_progress(
                self._ctx,
                4.0,
                self._total,
                f"running {self._verify_iters} verification iterations",
            )
            snippet = (
                "session.settings.solution.run_calculation.iterate("
                f"iter_count={self._verify_iters})"
            )
            result = await _maybe_await(self._backend.run_code(snippet))
            status = str(_result_field(result, "status", "error"))
            self.verification = {
                "requested_iters": self._verify_iters,
                "status": status,
                "upstream_error_code": _result_field(result, "error_code", None),
                "message": _result_field(result, "message", ""),
                "stderr": _result_field(result, "stderr", ""),
            }
            if status.lower() != "ok":
                reason_text = (
                    self.verification.get("message")
                    or self.verification.get("stderr")
                    or self.verification.get("upstream_error_code")
                    or status
                )
                return VerificationOutcome(
                    performed=True,
                    healthy=False,
                    reason="verification iterate() failed: " + str(reason_text),
                    detail={"verification": self.verification},
                )

        if self._probe is None:
            return VerificationOutcome(
                performed=False, healthy=True, detail={"mode": "readback-only"}
            )

        await _emit_progress(self._ctx, 4.0, self._total, "reading verification probe")
        getter = getattr(self._backend, "get_monitors", None)
        if not callable(getter):
            return VerificationOutcome(
                performed=True,
                healthy=False,
                reason="verification probe requested but the backend has no get_monitors",
                detail={"verification_probe": self._probe},
            )
        payload = await _maybe_await(getter(monitor_sets=self._monitor_sets))
        # Fluent's monitor stream is asynchronous; the first post-iteration read
        # can arrive before the stream publishes its first frame.
        for _ in range(20):
            if not (
                isinstance(payload, Mapping)
                and payload.get("error_code") == "monitors_unavailable"
            ):
                break
            await asyncio.sleep(0.1)
            payload = await _maybe_await(getter(monitor_sets=self._monitor_sets))
        if not isinstance(payload, Mapping) or str(
            payload.get("status", "")
        ).lower() != "ok":
            return VerificationOutcome(
                performed=True,
                healthy=False,
                reason="verification probe could not read monitor telemetry",
                detail={
                    "verification_probe": self._probe,
                    "probe_status": (
                        payload.get("status") if isinstance(payload, Mapping) else None
                    ),
                    "probe_payload": payload,
                    "execution": self.execution,
                },
            )
        if _has_non_finite_monitor(dict(payload)):
            self.verification = {
                **(self.verification or {}),
                "non_finite_monitor": True,
            }
            return VerificationOutcome(
                performed=True,
                healthy=False,
                reason="non-finite (NaN/Inf) monitor value detected during verification",
                detail={"verification": self.verification},
            )
        residuals = _extract_residual_series(dict(payload))
        if not residuals:
            return VerificationOutcome(
                performed=True,
                healthy=False,
                reason="verification probe returned no residual series to assess",
                detail={"verification_probe": self._probe},
            )
        decision = evaluate_telemetry(residuals)
        self.autopilot = decision.to_dict()
        state = str(decision.state).lower()
        self.verification = {
            **(self.verification or {}),
            "monitor_sets": self._monitor_sets,
            "available_monitor_sets": payload.get("monitor_sets"),
            "autopilot_state": decision.state,
            "health_score": decision.health_score,
        }
        if state in self._triggers:
            return VerificationOutcome(
                performed=True,
                healthy=False,
                reason=f"autopilot triggered rollback: state={decision.state}",
                detail={
                    "verification": self.verification,
                    "autopilot": self.autopilot,
                },
            )
        return VerificationOutcome(
            performed=True,
            healthy=True,
            detail={
                "verification": self.verification,
                "autopilot": self.autopilot,
            },
        )

    async def receipt_detail(self) -> Mapping[str, Any]:
        self.after_iteration = await self._iteration()
        return {
            "execution": self.execution,
            "verification": self.verification,
            "autopilot": self.autopilot,
            "before_iteration": self.before_iteration,
            "after_iteration": self.after_iteration,
            "write_scope": self.write_scope,
            "requires_solution_rollback": self.requires_solution_rollback,
            "rollback_triggers": sorted(self._triggers),
            "expected_readback": self._expected or None,
            "verification_probe": self._probe,
        }


class _BackendWrite(_BackendWriteBase):
    """One backend code write bound to the canonical transaction lifecycle."""

    def __init__(self, backend: Any, *, patch_code: str, **kwargs: Any) -> None:
        super().__init__(backend, **kwargs)
        self._patch_code = patch_code

    async def validate(self) -> ValidationOutcome:
        await _emit_progress(self._ctx, 1.0, self._total, "validating patch_code")
        result = await _maybe_await(self._backend.validate_code(self._patch_code))
        return _validation_outcome(result)

    async def apply(self) -> Any:
        await _emit_progress(self._ctx, 3.0, self._total, "applying patch_code")
        result = await _maybe_await(self._backend.run_code(self._patch_code))
        status = str(_result_field(result, "status", "error"))
        self.execution = {
            "status": status,
            "upstream_error_code": _result_field(result, "error_code", None),
            "message": _result_field(result, "message", ""),
            "stdout": _result_field(result, "stdout", ""),
            "stderr": _result_field(result, "stderr", ""),
        }
        if status.lower() != "ok":
            reason_text = (
                self.execution.get("message")
                or self.execution.get("stderr")
                or self.execution.get("upstream_error_code")
                or status
                or "unknown error"
            )
            raise RuntimeError("patch execution failed: " + str(reason_text))
        return result

    async def receipt_detail(self) -> Mapping[str, Any]:
        detail = dict(await super().receipt_detail())
        detail["patch_sha256"] = hashlib.sha256(
            self._patch_code.encode("utf-8")
        ).hexdigest()
        return detail


class _BackendActionWrite(_BackendWriteBase):
    """One backend action write (snapshot/resilient) on the canonical lifecycle."""

    def __init__(
        self,
        backend: Any,
        *,
        action: str,
        apply_callable: Any,
        validation_callable: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(backend, **kwargs)
        self._action = action
        self._apply_callable = apply_callable
        self._validation_callable = validation_callable
        self.action_result: Any = None
        self.execution: dict[str, Any] | None = None

    async def validate(self) -> ValidationOutcome:
        if self._validation_callable is None:
            return ValidationOutcome(
                valid=True,
                detail={"adapter": "approved-action", "action": self._action},
            )
        await _emit_progress(self._ctx, 1.0, self._total, "validating action")
        result = await _maybe_await(self._validation_callable())
        return _validation_outcome(result)

    async def apply(self) -> Any:
        await _emit_progress(
            self._ctx, 3.0, self._total, f"applying action {self._action}"
        )
        result = await _maybe_await(self._apply_callable())
        status = str(_result_field(result, "status", "error"))
        self.execution = {"status": status, "action": self._action}
        if status.lower() != "ok":
            reason = (
                _result_field(result, "message", None)
                or _result_field(result, "stderr", None)
                or _result_field(result, "error_code", None)
                or status
            )
            raise RuntimeError(f"{self._action} failed: {reason}")
        self.action_result = result
        return result

    async def receipt_detail(self) -> Mapping[str, Any]:
        detail = dict(await super().receipt_detail())
        detail["action"] = self._action
        detail["action_result"] = self.action_result
        return detail


def _invalid_arguments(
    message: str,
    *,
    missing: list[str] | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return error_envelope(
        error_code="invalid_arguments",
        message=message,
        error_class="precondition",
        recovery=recovery_directive(
            "fix_arguments",
            next_tool="apply_cfd_transaction",
            hint=(
                "supply run_dir, step_id, capability, patch_code, idempotency_key "
                "and at least one of expected_readback or verification_probe"
            ),
        ),
        transaction_id=f"tx-{uuid4().hex[:10]}",
        transaction_status="aborted_validation",
        missing_required_fields=list(missing or []),
        argument_errors=dict(details or {}),
    )


def _invalid_action_arguments(
    message: str,
    *,
    missing: list[str] | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return error_envelope(
        error_code="invalid_arguments",
        message=message,
        error_class="precondition",
        recovery=recovery_directive(
            "fix_arguments",
            next_tool="apply_cfd_transaction",
            hint=(
                "supply run_dir, step_id, capability, idempotency_key and at least "
                "one of expected_readback or verification_probe; Fluent Writes "
                "require an Approved Transaction"
            ),
        ),
        transaction_id=f"tx-{uuid4().hex[:10]}",
        transaction_status="aborted_validation",
        missing_required_fields=list(missing or []),
        argument_errors=dict(details or {}),
        approved_transaction_required=True,
    )


def _validate_request_fields(
    *,
    identity: Mapping[str, Any],
    expected_readback: Any,
    verification_probe: Any,
    monitor_sets: Any,
    verify_iters: Any,
    rollback_on: Any,
    write_scope: Any,
    snapshot_dir: Any,
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any]]:
    missing: list[str] = []
    errors: dict[str, Any] = {}
    for name, value in identity.items():
        if not isinstance(value, str) or not value.strip():
            missing.append(name)
    if expected_readback is None and verification_probe is None and monitor_sets is None:
        missing.append("expected_readback|verification_probe")
    if expected_readback is not None:
        if not isinstance(expected_readback, Mapping) or not expected_readback:
            errors["expected_readback"] = "must be a non-empty path -> expected value mapping"
        elif any(
            not isinstance(path, str) or not path.strip() for path in expected_readback
        ):
            errors["expected_readback"] = "every expected readback path must be a non-empty string"
    if verification_probe is not None and not isinstance(verification_probe, Mapping):
        errors["verification_probe"] = "must be a mapping"
    elif isinstance(verification_probe, Mapping) and not verification_probe:
        errors["verification_probe"] = "must not be empty"
    if monitor_sets is not None:
        if (
            not isinstance(monitor_sets, list)
            or not monitor_sets
            or any(not isinstance(name, str) or not name.strip() for name in monitor_sets)
        ):
            errors["monitor_sets"] = "must be a non-empty list of monitor-set names"

    scope = str(write_scope or "solution").strip().lower()
    if scope not in WRITE_SCOPES:
        errors["write_scope"] = sorted(WRITE_SCOPES)
    if snapshot_dir is not None and (
        not isinstance(snapshot_dir, str) or not snapshot_dir.strip()
    ):
        errors["snapshot_dir"] = "must be a non-empty directory path"
    if isinstance(verify_iters, bool) or not isinstance(verify_iters, int):
        errors["verify_iters"] = "must be an integer between 0 and 200"
    elif verify_iters < 0 or verify_iters > MAX_VERIFY_ITERS:
        errors["verify_iters"] = f"must be between 0 and {MAX_VERIFY_ITERS}"

    triggers = set(MANDATORY_ROLLBACK_TRIGGERS)
    if rollback_on is not None:
        if not isinstance(rollback_on, list):
            errors["rollback_on"] = "must be a list of rollback trigger names"
        else:
            for raw in rollback_on:
                trigger = str(raw).strip().lower()
                if trigger and trigger not in ROLLBACK_TRIGGERS:
                    errors["rollback_on"] = sorted(ROLLBACK_TRIGGERS)
                    break
                if trigger:
                    triggers.add(trigger)

    probe_monitor_sets = None
    if isinstance(verification_probe, Mapping):
        probe_monitor_sets = verification_probe.get("monitor_sets")
        if probe_monitor_sets is not None and (
            not isinstance(probe_monitor_sets, list)
            or any(
                not isinstance(name, str) or not name.strip()
                for name in probe_monitor_sets
            )
        ):
            errors["verification_probe.monitor_sets"] = "must be a list of monitor-set names"
    if isinstance(verify_iters, int) and not isinstance(verify_iters, bool) and verify_iters > 0:
        if verification_probe is None and not monitor_sets:
            errors["verification_probe"] = (
                "verify_iters > 0 requires a verification_probe with monitor_sets"
            )

    if missing or errors:
        return None, missing, errors

    probe = dict(verification_probe) if isinstance(verification_probe, Mapping) else None
    if probe is None and monitor_sets:
        probe = {"monitor_sets": list(monitor_sets)}
    elif probe is not None and monitor_sets:
        probe = {**probe, "monitor_sets": list(monitor_sets)}
    if not expected_readback and probe is None:
        return None, ["expected_readback|verification_probe"], {}
    return (
        {
            "expected_readback": dict(expected_readback or {}),
            "verification_probe": probe,
            "monitor_sets": list(monitor_sets) if monitor_sets else None,
            "verify_iters": int(verify_iters),
            "triggers": frozenset(triggers),
            "write_scope": scope,
        },
        [],
        {},
    )


def _validate_request(
    *,
    run_dir: Any,
    step_id: Any,
    capability: Any,
    patch_code: Any,
    idempotency_key: Any,
    expected_readback: Any,
    verification_probe: Any,
    monitor_sets: Any,
    verify_iters: Any,
    rollback_on: Any,
    write_scope: Any,
    snapshot_dir: Any = None,
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any]]:
    resolved, missing, errors = _validate_request_fields(
        identity={
            "run_dir": run_dir,
            "step_id": step_id,
            "capability": capability,
            "patch_code": patch_code,
            "idempotency_key": idempotency_key,
        },
        expected_readback=expected_readback,
        verification_probe=verification_probe,
        monitor_sets=monitor_sets,
        verify_iters=verify_iters,
        rollback_on=rollback_on,
        write_scope=write_scope,
        snapshot_dir=snapshot_dir,
    )
    if resolved is None:
        return None, missing, errors
    return (
        {
            "run_dir": str(run_dir).strip(),
            "step_id": str(step_id).strip(),
            "capability": str(capability).strip(),
            "patch_code": str(patch_code),
            "idempotency_key": str(idempotency_key).strip(),
            **resolved,
        },
        [],
        {},
    )


def _validate_action_request(
    *,
    run_dir: Any,
    step_id: Any,
    capability: Any,
    idempotency_key: Any,
    expected_readback: Any,
    verification_probe: Any,
    monitor_sets: Any,
    verify_iters: Any,
    rollback_on: Any,
    write_scope: Any,
    snapshot_dir: Any = None,
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any]]:
    resolved, missing, errors = _validate_request_fields(
        identity={
            "run_dir": run_dir,
            "step_id": step_id,
            "capability": capability,
            "idempotency_key": idempotency_key,
        },
        expected_readback=expected_readback,
        verification_probe=verification_probe,
        monitor_sets=monitor_sets,
        verify_iters=verify_iters,
        rollback_on=rollback_on,
        write_scope=write_scope,
        snapshot_dir=snapshot_dir,
    )
    if resolved is None:
        return None, missing, errors
    return (
        {
            "run_dir": str(run_dir).strip(),
            "step_id": str(step_id).strip(),
            "capability": str(capability).strip(),
            "idempotency_key": str(idempotency_key).strip(),
            **resolved,
        },
        [],
        {},
    )


def _select_checkpoint_adapter(
    backend: Any,
    *,
    run_dir: Path,
    snapshot_dir: str | None,
    requires_solution_rollback: bool,
) -> Any:
    resilient = getattr(backend, "resilient_control", None)
    capture = getattr(backend, "capture_snapshot", None)
    apply_snapshot = getattr(backend, "apply_snapshot", None)
    resilient_adapter = (
        AsyncResilientCheckpointAdapter(resilient) if callable(resilient) else None
    )
    snapshot_adapter = (
        CaseSnapshotCheckpointAdapter(
            capture,
            apply_snapshot,
            snapshot_dir or (run_dir / ".evidence" / "checkpoints"),
        )
        if callable(capture) and callable(apply_snapshot)
        else None
    )
    if requires_solution_rollback:
        # A snapshot is returned only so the lifecycle can refuse it with its
        # explicit disclosure; it is never allowed to stand in for a solution
        # restore.
        return resilient_adapter or snapshot_adapter
    if resilient_adapter is not None and snapshot_adapter is not None:
        return FallbackCheckpointAdapter(resilient_adapter, snapshot_adapter)
    return resilient_adapter or snapshot_adapter


#: Locator metadata returned by ``RunArtifactStore.commit_receipt`` after the
#: canonical receipt body (which already carries tool/receipt_id/ephemeral) is
#: written. These keys are not part of the persisted file.
_COMMIT_ENVELOPE_KEYS = frozenset(
    {
        "canonical_id",
        "path",
        "physical_path",
        "locator",
        "sha256",
        "result_version",
        "duplicate",
        "intent",
    }
)


def _canonical_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Return the receipt exactly as persisted, without commit-envelope metadata."""
    return {
        key: value
        for key, value in dict(receipt).items()
        if key not in _COMMIT_ENVELOPE_KEYS
    }


def _projection_only(projection: Mapping[str, Any]) -> dict[str, Any]:
    """Keep projection fields that are not explicit envelope keywords."""
    return {
        key: value
        for key, value in projection.items()
        if key not in {"transaction_status", "receipt", "details"}
    }


def _receipt_projection(receipt: Mapping[str, Any]) -> dict[str, Any]:
    write = receipt.get("write") if isinstance(receipt.get("write"), Mapping) else {}
    checkpoint = receipt.get("checkpoint")
    rollback = receipt.get("rollback")
    disclosure = None
    if isinstance(checkpoint, Mapping):
        disclosure = checkpoint.get("disclosure")
    if not disclosure and isinstance(rollback, Mapping):
        detail = rollback.get("detail")
        if isinstance(detail, Mapping):
            disclosure = detail.get("disclosure")
    if not disclosure and isinstance(write, Mapping):
        disclosure = write.get("snapshot_disclosure") or write.get("disclosure")
    return {
        "transaction_status": receipt.get("transaction_status"),
        "checkpoint": checkpoint,
        "rollback_proof": rollback,
        "before": receipt.get("before"),
        "after": receipt.get("after"),
        "execution": receipt.get("execution", write.get("execution")),
        "verification": receipt.get("verification", write.get("verification")),
        "autopilot": receipt.get("autopilot", write.get("autopilot")),
        "before_iteration": receipt.get(
            "before_iteration", write.get("before_iteration")
        ),
        "after_iteration": receipt.get(
            "after_iteration", write.get("after_iteration")
        ),
        "write_scope": receipt.get("write_scope", write.get("write_scope")),
        "snapshot_disclosure": disclosure,
        "validation": write.get("validation"),
    }


def _success_payload(result: TransactionResult) -> dict[str, Any]:
    receipt = dict(result.receipt)
    canonical = _canonical_receipt(receipt)
    return {
        "status": "ok",
        "transaction_id": result.transaction_id,
        "transaction_status": receipt.get("transaction_status") or "committed",
        "idempotency_key": result.idempotency_key,
        "duplicate": result.duplicate,
        "verdict": result.verdict,
        "step_id": result.step_id,
        "capability": result.capability,
        "target": result.target,
        "receipt": result.receipt_path,
        "receipt_id": receipt.get("receipt_id"),
        "transaction_receipt": canonical,
        **_receipt_projection(receipt),
    }


def _receipt_of(exc: Any) -> dict[str, Any]:
    receipt = getattr(exc, "receipt", None)
    return dict(receipt) if isinstance(receipt, Mapping) else {}


def _failure_payload(exc: Any) -> dict[str, Any]:
    receipt = _receipt_of(exc)
    canonical = _canonical_receipt(receipt) if receipt else {}
    receipt_path = receipt.get("path")
    projection = _receipt_projection(receipt) if receipt else {}
    projection_args = _projection_only(projection)
    transaction_receipt = canonical or None
    transaction_id = getattr(exc, "transaction_id", None) or receipt.get("transaction_id")

    if isinstance(exc, TransactionContention):
        return error_envelope(
            error_code="transaction_contention",
            message=str(exc),
            error_class="busy",
            recovery=recovery_directive(
                "retry",
                retryable=True,
                hint="another Approved Transaction owns this run; retry after it finishes",
            ),
            transaction_id=transaction_id,
            transaction_status="contended",
            retryable=True,
        )

    if isinstance(exc, TransactionRevisionConflict):
        current_revision = int(getattr(exc, "current_revision", 0))
        expected_revision = int(getattr(exc, "expected_revision", 0))
        return error_envelope(
            error_code="revision_conflict",
            message=str(exc),
            error_class="integrity",
            recovery=recovery_directive(
                "fix_arguments",
                next_tool="apply_cfd_transaction",
                hint=(
                    f"refresh to run revision {current_revision} and resubmit; "
                    "use a new idempotency_key if the previous request did not commit"
                ),
            ),
            details={
                "expected_revision": expected_revision,
                "current_revision": current_revision,
            },
            repair={
                "kind": "revise_request",
                "fields": ["revision"],
                "current_revision": current_revision,
                "hint": f"resubmit with revision={current_revision}",
            },
            transaction_id=transaction_id,
            transaction_status="blocked",
            receipt=receipt_path,
            transaction_receipt=transaction_receipt,
            **projection_args,
        )

    if isinstance(exc, TransactionConflict):
        return error_envelope(
            error_code="idempotency_conflict",
            message=str(exc),
            error_class="integrity",
            recovery=recovery_directive(
                "fix_arguments",
                hint="use a new idempotency_key or the original transaction scope",
            ),
            details={"conflicts": dict(getattr(exc, "conflicts", {}) or {})},
            blockers=list(getattr(exc, "blockers", []) or []),
            transaction_id=transaction_id,
            transaction_status="conflict",
            receipt=receipt_path,
            transaction_receipt=transaction_receipt,
            **projection_args,
        )

    if isinstance(exc, TransactionBlocked):
        missing = list(getattr(exc, "missing_evidence", []) or [])
        blockers = list(getattr(exc, "blockers", []) or [])
        status = str(receipt.get("transaction_status") or "blocked")
        if "validation" in missing:
            error_code = "validation_failed"
            error_class = "validation"
            recovery = recovery_directive(
                "fix_arguments",
                hint="fix patch_code until static validation accepts it; the solver was untouched",
            )
            status = str(receipt.get("transaction_status") or "aborted_validation")
        elif "checkpoint" in missing and "solution-data" in missing:
            error_code = "snapshot_rollback_incompatible"
            error_class = "precondition"
            recovery = recovery_directive(
                "fix_arguments",
                hint=(
                    "connect with resilient_mode=True for solution rollback, or "
                    "declare write_scope='settings' for a setup-only write"
                ),
            )
        elif "checkpoint" in missing:
            error_code = "checkpoint_unavailable"
            error_class = "unavailable"
            recovery = recovery_directive(
                "reconnect",
                retryable=True,
                hint="enable resilient mode or make a CaseSnapshot available before writing",
            )
        elif "authorization.grant" in missing:
            error_code = "permission_denied"
            error_class = "permission"
            recovery = recovery_directive(
                "escalate_human", hint="request a Permission Grant that allows this capability"
            )
        elif "before-state" in missing:
            error_code = "before_state_unavailable"
            error_class = "probe"
            recovery = recovery_directive("retry", retryable=True)
        else:
            error_code = "transaction_blocked"
            error_class = "precondition"
            recovery = recovery_directive("fix_arguments")
        return error_envelope(
            error_code=error_code,
            message=str(exc),
            error_class=error_class,
            recovery=recovery,
            details={"blockers": blockers},
            blockers=blockers,
            transaction_id=transaction_id,
            transaction_status=status,
            receipt=receipt_path,
            transaction_receipt=transaction_receipt,
            **(
                {
                    "repair": {
                        "kind": "revise_request",
                        "fields": ["patch_code"],
                        "hint": "fix patch_code until static validation accepts it; the solver was untouched",
                    }
                }
                if error_code == "validation_failed"
                else {}
            ),
            **projection_args,
        )

    if isinstance(exc, TransactionFailed):
        rollback = exc.rollback or receipt.get("rollback") or {}
        rollback_ok = isinstance(rollback, Mapping) and rollback.get("ok") is True
        failure_kind = str(getattr(exc, "failure_kind", "") or "transaction")
        error_map = {
            "write-error": "transaction_rolled_back",
            "readback-error": "readback_failed",
            "readback-mismatch": "readback_mismatch",
            "verification-failed": "verification_failed",
            "grant-revoked-before-commit": "grant_revoked",
        }
        if failure_kind == "receipt-commit-failed":
            error_code = "receipt_commit_failed"
            status = "failed"
            error_class = "integrity"
            recovery = recovery_directive(
                "escalate_human",
                hint="the write was rolled back but its receipt could not be persisted",
            )
        elif not rollback_ok:
            error_code = "transaction_rollback_failed"
            status = "failed"
            error_class = "integrity"
            recovery = recovery_directive(
                "escalate_human",
                hint="rollback was not proven; inspect the solver and the canonical receipt",
            )
        else:
            error_code = error_map.get(failure_kind, "transaction_failed")
            status = "rolled_back"
            error_class = "permission" if failure_kind.startswith("grant") else "integrity"
            recovery = recovery_directive(
                "rollback",
                hint="the checkpoint was restored; inspect the canonical receipt before retrying",
            )
        return error_envelope(
            error_code=error_code,
            message=str(exc),
            error_class=error_class,
            recovery=recovery,
            details={"failure_kind": failure_kind},
            failure_kind=failure_kind,
            transaction_id=transaction_id,
            transaction_status=status,
            receipt=receipt_path,
            transaction_receipt=transaction_receipt,
            **projection_args,
        )

    return error_envelope(
        error_code="transaction_failed",
        message=f"{type(exc).__name__}: {exc}",
        error_class="internal",
        recovery=recovery_directive("escalate_human"),
        transaction_id=transaction_id,
        transaction_status="failed",
        receipt=receipt_path,
        transaction_receipt=transaction_receipt,
        **projection_args,
    )


def action_target(tool: str, action: str, **params: Any) -> str:
    """Return a stable transaction target identifying one adapter action."""
    material = json.dumps(
        {"tool": tool, "action": action, "params": params},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
    return f"{tool}:{action}:{digest}"


async def _execute_transaction_operation(
    backend: Any,
    operation: Any,
    *,
    request: Mapping[str, Any],
    run_path: Path,
    target: str,
    reason: str | None,
    snapshot_dir: str | None,
    ctx: Any = None,
    policy_mode: str = "strict",
    expected_revision: int | None = None,
) -> tuple[dict[str, Any], bool]:
    adapter = _select_checkpoint_adapter(
        backend,
        run_dir=run_path,
        snapshot_dir=snapshot_dir,
        requires_solution_rollback=operation.requires_solution_rollback,
    )
    try:
        transaction = ApprovedTransaction(
            run_path,
            step_id=request["step_id"],
            capability=request["capability"],
            checkpoint_adapter=adapter,
            transaction_id=f"tx-{uuid4().hex[:10]}",
            policy_mode=policy_mode,
            expected_revision=expected_revision,
        )
        result = await transaction.execute_async(
            operation,
            target=target,
            reason=reason or target,
            idempotency_key=request["idempotency_key"],
        )
    except (
        TransactionBlocked,
        TransactionConflict,
        TransactionContention,
        TransactionFailed,
    ) as exc:
        return _failure_payload(exc), False
    except (NotADirectoryError, ValueError) as exc:
        return (
            _invalid_arguments(
                f"run_dir is not a valid Evidence Store run: {exc}",
                details={"run_dir": str(run_path)},
            ),
            False,
        )
    except Exception as exc:  # noqa: BLE001 - canonical failure envelope
        return _failure_payload(exc), False

    await _emit_progress(
        ctx,
        5.0,
        5.0,
        f"[{result.transaction_id}] committed",
    )
    return _success_payload(result), True


@dataclass(frozen=True)
class ApprovedTransactionRequest:
    """One backend write request over the single Approved Transaction seam."""

    backend: Any
    run_dir: Any = None
    step_id: Any = None
    capability: Any = None
    idempotency_key: Any = None
    expected_readback: Any = None
    verification_probe: Any = None
    verify_iters: Any = 0
    monitor_sets: Any = None
    rollback_on: Any = None
    write_scope: Any = "solution"
    snapshot_dir: Any = None
    reason: str | None = None
    ctx: Any = None
    policy_mode: str = "strict"
    revision: Any = None
    patch_code: Any = None
    action: str | None = None
    apply_callable: Any = None
    validation_callable: Any = None
    target: str | None = None


@dataclass(frozen=True)
class ApprovedTransactionOutcome:
    """Canonical envelope plus an optional adapter-specific action result."""

    payload: dict[str, Any]
    action_result: Any = None


def _repair(fields: list[str], hint: str, **extra: Any) -> dict[str, Any]:
    return {"kind": "revise_request", "fields": fields, "hint": hint, **extra}


def _invalid_request(
    message: str,
    *,
    missing: list[str] | None = None,
    details: Mapping[str, Any] | None = None,
    repair: Mapping[str, Any] | None = None,
    action_mode: bool = False,
) -> dict[str, Any]:
    builder = _invalid_action_arguments if action_mode else _invalid_arguments
    envelope = builder(message, missing=missing, details=details)
    if repair is not None:
        envelope["repair"] = dict(repair)
    return envelope


async def execute_approved_transaction(
    request: ApprovedTransactionRequest,
) -> ApprovedTransactionOutcome:
    """Single entry: validate -> normalize -> bound operation -> execute -> envelope."""
    backend = request.backend
    eff_policy = str(request.policy_mode or "strict").strip().lower()
    if eff_policy not in {"standard", "strict"}:
        return ApprovedTransactionOutcome(
            _invalid_request(
                "policy_mode must be 'standard' or 'strict'",
                details={"policy_mode": eff_policy},
                repair=_repair(["policy_mode"], "use policy_mode='standard' or 'strict'"),
            )
        )
    action_mode = request.action is not None
    code_mode = request.patch_code is not None
    if action_mode == code_mode:
        return ApprovedTransactionOutcome(
            _invalid_request(
                "exactly one of patch_code or action is required",
                details={"patch_code": code_mode, "action": action_mode},
                repair=_repair(["patch_code|action"], "supply exactly one write form"),
            )
        )
    if code_mode and (
        not isinstance(request.patch_code, str) or not request.patch_code.strip()
    ):
        return ApprovedTransactionOutcome(
            _invalid_request(
                "the generated patch_code must be a non-empty string",
                details={"patch_code": request.patch_code},
                repair=_repair(["patch_code"], "supply a non-empty patch_code string"),
            )
        )
    if action_mode and (
        not isinstance(request.action, str) or not request.action.strip()
    ):
        return ApprovedTransactionOutcome(
            _invalid_request(
                "action must be a non-empty string",
                details={"action": request.action},
                repair=_repair(["action"], "supply a non-empty action name"),
                action_mode=True,
            )
        )
    if action_mode and (
        not isinstance(request.target, str) or not request.target.strip()
    ):
        return ApprovedTransactionOutcome(
            _invalid_request(
                "action writes require a stable target",
                details={"target": request.target},
                repair=_repair(["target"], "supply a stable transaction target"),
                action_mode=True,
            )
        )

    revision: int | None = None
    if request.revision is not None:
        raw_revision = request.revision
        if isinstance(raw_revision, int) and not isinstance(raw_revision, bool):
            revision = raw_revision if raw_revision >= 0 else None
        elif isinstance(raw_revision, str) and raw_revision.strip().isdigit():
            revision = int(raw_revision.strip())
        if revision is None:
            return ApprovedTransactionOutcome(
                _invalid_request(
                    "revision must be a non-negative integer",
                    details={"revision": request.revision},
                    repair=_repair(
                        ["revision"],
                        "supply the current run revision as a non-negative integer",
                    ),
                )
            )

    step_id = request.step_id
    capability = request.capability
    if eff_policy == "standard":
        step_id = step_id or "execute_solve"
        capability = capability or "fluent-write"
    if code_mode:
        request_fields, missing, errors = _validate_request(
            run_dir=request.run_dir,
            step_id=step_id,
            capability=capability,
            patch_code=request.patch_code,
            idempotency_key=request.idempotency_key,
            expected_readback=request.expected_readback,
            verification_probe=request.verification_probe,
            monitor_sets=request.monitor_sets,
            verify_iters=request.verify_iters,
            rollback_on=request.rollback_on,
            write_scope=request.write_scope,
            snapshot_dir=request.snapshot_dir,
        )
    else:
        request_fields, missing, errors = _validate_action_request(
            run_dir=request.run_dir,
            step_id=step_id,
            capability=capability,
            idempotency_key=request.idempotency_key,
            expected_readback=request.expected_readback,
            verification_probe=request.verification_probe,
            monitor_sets=request.monitor_sets,
            verify_iters=request.verify_iters,
            rollback_on=request.rollback_on,
            write_scope=request.write_scope,
            snapshot_dir=request.snapshot_dir,
        )
    action_envelope = action_mode or (request.target is not None)
    if request_fields is None:
        labels = [*missing, *errors]
        prefix = (
            f"{request.action} requires explicit Approved Transaction fields: "
            if action_mode
            else "apply_cfd_transaction requires explicit transaction fields: "
        )
        return ApprovedTransactionOutcome(
            _invalid_request(
                prefix + ", ".join(dict.fromkeys(labels)),
                missing=missing,
                details=errors,
                repair=_repair(
                    sorted(set(missing) | set(errors)),
                    "fill or correct the listed Approved Transaction fields and resubmit",
                ),
                action_mode=action_envelope,
            )
        )

    run_path = Path(request_fields["run_dir"]).expanduser()
    if not run_path.is_dir():
        return ApprovedTransactionOutcome(
            _invalid_request(
                "run_dir must be an existing run directory",
                details={"run_dir": str(run_path)},
                repair=_repair(
                    ["run_dir"],
                    "create the run directory (or run omp-fluent init-run) and resubmit",
                ),
                action_mode=action_envelope,
            )
        )
    run_path = run_path.resolve()
    if (
        eff_policy == "standard"
        and not (run_path / ".evidence" / "run.json").is_file()
        and not (run_path / "run.json").is_file()
    ):
        from omp_platform.checks.init_run import init_run

        init_run(
            run_path,
            mode="resume",
            decision=request.reason or "standard-policy transaction",
            deliverables=["transaction receipt"],
            time_model="steady",
            with_reviews=False,
            policy_mode=eff_policy,
        )

    if code_mode:
        target = request.target or (
            "code:" + hashlib.sha256(request.patch_code.encode("utf-8")).hexdigest()[:16]
        )
        operation: Any = _BackendWrite(
            backend,
            patch_code=request.patch_code,
            expected_readback=request_fields["expected_readback"],
            verification_probe=request_fields["verification_probe"],
            monitor_sets=request_fields["monitor_sets"],
            verify_iters=request_fields["verify_iters"],
            triggers=request_fields["triggers"],
            write_scope=request_fields["write_scope"],
            ctx=request.ctx,
        )
        default_reason = request.reason or "apply_cfd_transaction patch"
    else:
        target = str(request.target)
        operation = _BackendActionWrite(
            backend,
            action=request.action,
            apply_callable=request.apply_callable,
            validation_callable=request.validation_callable,
            expected_readback=request_fields["expected_readback"],
            verification_probe=request_fields["verification_probe"],
            monitor_sets=request_fields["monitor_sets"],
            verify_iters=request_fields["verify_iters"],
            triggers=request_fields["triggers"],
            write_scope=request_fields["write_scope"],
            ctx=request.ctx,
        )
        default_reason = (
            request.reason or f"{request.action} via Approved Transaction"
        )

    payload, committed = await _execute_transaction_operation(
        backend,
        operation,
        request=request_fields,
        run_path=run_path,
        target=target,
        reason=default_reason,
        snapshot_dir=request.snapshot_dir,
        ctx=request.ctx,
        policy_mode=eff_policy,
        expected_revision=revision,
    )
    return ApprovedTransactionOutcome(
        payload=payload,
        action_result=(
            operation.action_result if (action_mode and committed) else None
        ),
    )
