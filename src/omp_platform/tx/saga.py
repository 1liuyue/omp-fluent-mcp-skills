"""Saga compensating transaction executor for external Fluent writes.

Pipeline:
    dry_run -> preview_sha256 -> active Permission Grant check -> state.db pending
    -> checkpoint -> apply -> readback -> verify -> state.db committed

On apply/readback failure:
    attempt rollback + readback verification:
    - verified rollback -> state.db status = "rolled_back"
    - crash or unverified rollback -> state.db status = "unknown-interrupted" (writes frozen)
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Protocol

from ..store import RunStore
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


class SolverBackendProtocol(Protocol):
    def checkpoint(self, label: str) -> str: ...
    def apply_patch(self, patch: dict[str, Any]) -> dict[str, Any]: ...
    def readback(self, keys: list[str]) -> dict[str, Any]: ...
    def rollback(self, checkpoint_ref: str) -> dict[str, Any]: ...


class SagaError(RuntimeError):
    """Structured error raised when a Saga precondition fails."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _values_match(expected: Any, observed: Any) -> bool:
    if isinstance(expected, bool) or isinstance(observed, bool):
        return type(observed) is type(expected) and observed == expected
    if isinstance(expected, (int, float)) and isinstance(observed, (int, float)):
        exp_f = float(expected)
        obs_f = float(observed)
        if not (math.isfinite(exp_f) and math.isfinite(obs_f)):
            return False
        return math.isclose(obs_f, exp_f, rel_tol=1e-9, abs_tol=1e-12)
    return observed == expected


def compute_preview_sha256(
    layer: str,
    patch: dict[str, Any],
    expected_readback: dict[str, Any],
    *,
    run_id: str = "",
    spec_sha256: str = "",
) -> str:
    payload: dict[str, Any] = {
        "layer": layer,
        "patch": patch,
        "expected_readback": expected_readback,
    }
    if run_id:
        payload["run_id"] = run_id
    if spec_sha256:
        payload["spec_sha256"] = spec_sha256
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SagaExecutor:
    """Executes dry-run previews and compensated writes against an external solver backend."""

    def __init__(self, store: RunStore, backend: SolverBackendProtocol) -> None:
        self.store = store
        self.backend = backend

    def _preview_binding(self) -> tuple[str, str]:
        try:
            meta = self.store.get_run_meta(flush_projections=False)
            return str(meta.get("run_id") or ""), str(meta.get("spec_sha256") or "")
        except Exception:  # noqa: BLE001
            return "", ""

    def dry_run(
        self,
        *,
        layer: str,
        patch: dict[str, Any],
        expected_readback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        expected = expected_readback if expected_readback is not None else dict(patch)
        run_id, spec_sha = self._preview_binding()
        digest = compute_preview_sha256(layer, patch, expected, run_id=run_id, spec_sha256=spec_sha)
        return {
            "status": "preview",
            "layer": layer,
            "run_id": run_id,
            "spec_sha256": spec_sha,
            "patch": patch,
            "expected_readback": expected,
            "preview_sha256": digest,
        }

    def execute(
        self,
        *,
        idempotency_key: str,
        layer: str,
        patch: dict[str, Any],
        preview_sha256: str,
        expected_readback: dict[str, Any] | None = None,
        simulate_crash_after_apply: bool = False,
    ) -> dict[str, Any]:
        expected = expected_readback if expected_readback is not None else dict(patch)
        run_id, spec_sha = self._preview_binding()
        actual_digest = compute_preview_sha256(layer, patch, expected, run_id=run_id, spec_sha256=spec_sha)
        if preview_sha256 != actual_digest:
            raise SagaError(
                "stale_preview",
                "preview_sha256 does not match the current run_id/spec_sha256/patch/readback; rerun dry_run=True.",
            )

        grant = self.store.get_active_grant()
        if grant is None or grant["scope"] == "read-only":
            raise SagaError(
                "permission_denied",
                "Active out-of-band write-approved or full-delegation Permission Grant is required.",
            )
        if layer not in grant["allow_actions"]:
            raise SagaError(
                "permission_denied",
                f"Active grant does not allow layer {layer!r} (allowed: {grant['allow_actions']})",
            )

        tx_row, existed = self.store.begin_transaction(
            idempotency_key=idempotency_key,
            layer=layer,
            preview_sha256=preview_sha256,
            request={"patch": patch, "expected_readback": expected},
        )
        if existed:
            if tx_row["preview_sha256"] != preview_sha256:
                raise SagaError(
                    "idempotency_conflict",
                    f"Idempotency key {idempotency_key!r} was already used with a different patch/preview digest.",
                )
            status = tx_row["status"]
            if status == "committed":
                return {
                    "status": "committed",
                    "duplicate": True,
                    "tx_id": tx_row["tx_id"],
                    "verdict": MECHANICAL_MAX_VERDICT.value,
                    "readback": json.loads(tx_row["readback_json"]) if tx_row["readback_json"] else {},
                }
            raise SagaError(
                "replayed_non_committed",
                f"Idempotency key {idempotency_key!r} already exists with status {status!r}.",
            )

        tx_id = str(tx_row["tx_id"])
        checkpoint_ref: str | None = None
        try:
            checkpoint_ref = self.backend.checkpoint(tx_id)
        except Exception as exc:  # noqa: BLE001
            self.store.finalize_transaction(
                tx_id=tx_id,
                status="rolled_back",
                error={"stage": "checkpoint", "detail": f"{type(exc).__name__}: {exc}"},
            )
            return {
                "status": "rolled_back",
                "tx_id": tx_id,
                "verdict": Verdict.FAIL.value,
                "error": f"checkpoint failed: {exc}",
            }

        try:
            self.backend.apply_patch(patch)
            if simulate_crash_after_apply:
                raise SystemError("simulated crash after external apply before state.db commit")
            observed = self.backend.readback(list(expected.keys()))
            mismatches = {
                k: {"expected": v, "observed": observed.get(k)}
                for k, v in expected.items()
                if not _values_match(v, observed.get(k))
            }
            if mismatches:
                raise ValueError(f"readback mismatch: {mismatches}")
        except SystemError as crash_exc:
            # Unverified external state after apply -> MUST become unknown-interrupted
            self.store.finalize_transaction(
                tx_id=tx_id,
                status="unknown-interrupted",
                checkpoint_ref=checkpoint_ref,
                error={"stage": "post_apply_crash", "detail": str(crash_exc)},
            )
            return {
                "status": "unknown-interrupted",
                "tx_id": tx_id,
                "verdict": Verdict.BLOCKED.value,
                "error": str(crash_exc),
                "recovery_hint": f"omp-fluent recover-tx \"{self.store.run_dir}\" --tx {tx_id} --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>",
            }
        except Exception as apply_exc:  # noqa: BLE001
            # Attempt verified rollback
            try:
                rb_state = self.backend.rollback(checkpoint_ref)
                if not rb_state.get("verified", False):
                    raise RuntimeError("rollback did not return verified=True")
                self.store.finalize_transaction(
                    tx_id=tx_id,
                    status="rolled_back",
                    checkpoint_ref=checkpoint_ref,
                    error={"stage": "apply_or_readback", "detail": f"{type(apply_exc).__name__}: {apply_exc}"},
                )
                return {
                    "status": "rolled_back",
                    "tx_id": tx_id,
                    "verdict": Verdict.FAIL.value,
                    "error": f"{type(apply_exc).__name__}: {apply_exc}",
                }
            except Exception as rb_exc:  # noqa: BLE001
                self.store.finalize_transaction(
                    tx_id=tx_id,
                    status="unknown-interrupted",
                    checkpoint_ref=checkpoint_ref,
                    error={
                        "stage": "rollback_unverified",
                        "apply_error": f"{type(apply_exc).__name__}: {apply_exc}",
                        "rollback_error": f"{type(rb_exc).__name__}: {rb_exc}",
                    },
                )
                return {
                    "status": "unknown-interrupted",
                    "tx_id": tx_id,
                    "verdict": Verdict.BLOCKED.value,
                    "error": f"rollback failed: {rb_exc}",
                    "recovery_hint": f"omp-fluent recover-tx \"{self.store.run_dir}\" --tx {tx_id} --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>",
                }

        self.store.finalize_transaction(
            tx_id=tx_id,
            status="committed",
            checkpoint_ref=checkpoint_ref,
            readback=observed,
        )
        return {
            "status": "committed",
            "duplicate": False,
            "tx_id": tx_id,
            "checkpoint_ref": checkpoint_ref,
            "verdict": MECHANICAL_MAX_VERDICT.value,
            "readback": observed,
        }
