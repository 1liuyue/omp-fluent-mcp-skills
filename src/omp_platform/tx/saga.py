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
from pathlib import Path
from typing import Any, Protocol

from ..jobs.supervision import MemoryBudgetExceeded, SolveGuard
from .segments import SegmentJournal, transaction_request
from ..recovery import RecoveryStateMachine
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .case_spec_ir import CompiledTransactionPlan, LIVE_PYFLUENT_PATCH_KEYS, is_finite_number


class SolverBackendProtocol(Protocol):
    backend_name: str
    backend_status: str
    def checkpoint(self, label: str) -> str: ...
    def source_checkpoint(self, label: str) -> str: ...
    def apply_plan(self, plan: CompiledTransactionPlan) -> None: ...
    def initialize(self, method: str) -> dict[str, Any]: ...
    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]: ...
    def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]: ...
    def solve_plan(self, plan: CompiledTransactionPlan, authorize_step: Any) -> None: ...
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


def compute_preview_sha256(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _failure_evidence(exc):
    if isinstance(exc, MemoryBudgetExceeded):
        return {"memory_budget": exc.memory_budget}
    return {}


class SagaExecutor:
    """Executes dry-run previews and compensated writes against an external solver backend."""

    def __init__(self, store: RunStore, backend: SolverBackendProtocol, *, progress_lease: Any = None) -> None:
        self.store = store
        self.backend = backend
        self.progress_lease = progress_lease

    def dry_run(
        self,
        *,
        layer: str,
        plan: CompiledTransactionPlan,
        expected_readback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        mesh = bool(plan.ops and plan.ops[0].op_type in {'register_boundary_areas','build_mesh'})
        if layer != ("mesh" if mesh else "solve"):
            raise SagaError("layer_blocked", "Operation does not belong to the active layer")
        if mesh and expected_readback:
            raise SagaError("invalid_readback", "Area registration uses SQLite readback only")
        if not plan.ops or plan.precheck["overall_verdict"] in {Verdict.UNKNOWN.value, Verdict.BLOCKED.value}:
            raise SagaError("spec_precheck_blocked", "No executable plan or missing physical evidence")
        expected = dict(plan.expected_readback)
        if expected_readback is not None:
            if not isinstance(expected_readback, dict):
                raise SagaError("invalid_readback", "expected_readback must be an object")
            for key, value in expected_readback.items():
                if key not in LIVE_PYFLUENT_PATCH_KEYS or not (
                    is_finite_number(value) or isinstance(value, bool) or (isinstance(value, str) and value.strip())
                ):
                    raise SagaError("invalid_readback", f"Unsupported readback assertion: {key}")
                if key in expected and not _values_match(expected[key], value):
                    raise SagaError("invalid_readback", f"Cannot override required readback: {key}")
                expected.setdefault(key, value)
        meta = self.store.get_run_meta(flush_projections=False)
        context = dict(plan.context)
        if plan.normalized_patch.keys() & {"solve_spec", "regional_setup", "initialize", "save_reload"}:
            from .permissions import required_solve_actions, stage_qualifications
            context.update(required_actions=required_solve_actions(plan.spec_ir.extras),
                           required_stage_qualifications=stage_qualifications(plan.spec_ir.extras))
        binding = {
            "layer": layer,
            "run_id": meta["run_id"],
            "spec_sha256": meta.get("spec_sha256") or "",
            "snapshot_sha256": self.store.get_kv("spec_snapshot_sha256"),
            "backend": self.backend.backend_name,
            "context": context,
            "patch": plan.normalized_patch,
            "expected_readback": expected,
            "compiled_ops": [op.to_dict() for op in plan.ops],
            "boundary_areas": plan.boundary_areas,
        }
        return {"status": "preview", **binding, "spec_precheck": plan.precheck,
                "preview_sha256": compute_preview_sha256(binding)}

    def _segmented(self, plan, preview, worker, grant, key):
        guard = SolveGuard(
            self.store,
            worker,
            grant,
            plan.spec_ir.extras['resource_limits'],
            '',
            progress_lease=self.progress_lease,
        )
        journal = guard.journal = SegmentJournal(guard, self.backend, preview, key)
        try:
            journal.begin('restore' if journal.resume else 'setup')
            self.backend.solve_plan(plan, guard)
            guard()
            expected = preview['expected_readback']
            observed = self.backend.readback(list(expected))
            if not all(_values_match(v, observed.get(k)) for k, v in expected.items()):
                raise ValueError('final_readback_mismatch')
            for filename, role in (('final.cas.h5', 'final_case'), ('final.dat.h5', 'final_data'),
                                   ('reload-receipt.json', 'reload_receipt')):
                self.store.register_artifact(path=self.store.run_dir / 'solve/final' / filename,
                                             role=role, producer='cfd_transaction')
            guard()
            self.store.finalize_transaction(tx_id=journal.tx_id, status='committed',
                                            checkpoint_ref=journal.before, readback={**observed, **guard.resources()})
        except Exception as exc:
            if str(exc) in {'nan_or_inf','license_lost','negative_cell_volume','mesh_topology_corrupt','physics_assumption_change'}:
                machine = RecoveryStateMachine.from_dict(self.store.get_recovery_state())
                machine.evaluate(symptom=str(exc), current_residual=None)
                self.store.save_recovery_state(machine.to_dict())
            status = 'blocked'
            if journal.tx_id:
                status = 'unknown-interrupted'
                error = {'stage': 'segment', 'detail': str(exc), **_failure_evidence(exc)}
                if journal.before and not isinstance(exc, SystemError):
                    try:
                        if self.backend.rollback(journal.before).get('verified') is True:
                            status = 'rolled_back'
                    except Exception as rollback_error:
                        error['rollback'] = str(rollback_error)
                self.store.finalize_transaction(tx_id=journal.tx_id, status=status,
                                                checkpoint_ref=journal.before, error=error)
            return {'status':status, 'tx_id':journal.tx_id, 'error':str(exc), 'verdict':Verdict.BLOCKED.value}
        return {'status':'committed', 'duplicate':False, 'tx_id':journal.tx_id, 'readback':observed,
                'verdict':MECHANICAL_MAX_VERDICT.value}

    def _save_reload(self, tx_id: str) -> tuple[Path, dict[str, Any]]:
        root = self.store.run_dir
        directory = root / "solve" / "snapshots" / tx_id
        if resolve_confined_path(directory, [root], must_exist=False) != directory:
            raise ValueError("invalid_snapshot_directory")
        directory.mkdir(parents=True, exist_ok=False)
        case, data = self.backend.save_case_data(directory)
        for path, filename in ((case, "final.cas.h5"), (data, "final.dat.h5")):
            if resolve_confined_path(path, [directory], must_exist=True) != directory / filename:
                raise ValueError("unexpected_snapshot_path")
        result = self.backend.reload_case_data(case, data)
        if result.get("reloaded") is not True or result.get("finite_ok") is not True:
            raise ValueError("reload_verification_failed")
        return directory, result

    def execute(
        self,
        *,
        idempotency_key: str,
        layer: str,
        plan: CompiledTransactionPlan,
        preview_sha256: str,
        expected_readback: dict[str, Any] | None = None,
        simulate_crash_after_apply: bool = False,
        worker: str | None = None,
    ) -> dict[str, Any]:
        preview = self.dry_run(layer=layer, plan=plan, expected_readback=expected_readback)
        expected = preview["expected_readback"]
        if preview_sha256 != preview["preview_sha256"]:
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
        missing = set(preview["context"].get("required_actions", [])) - set(grant["allow_actions"])
        if missing:
            raise SagaError("permission_denied", f"Missing required permissions: {sorted(missing)}")
        if 'qualification_grant' in plan.context and (plan.context['qualification_grant'] != grant['grant_id']
                                                       or 'qualify' not in grant['allow_actions']):
            raise SagaError('permission_denied', 'Fresh host qualification grant required')
        if layer not in grant["allow_actions"]:
            raise SagaError(
                "permission_denied",
                f"Active grant does not allow layer {layer!r} (allowed: {grant['allow_actions']})",
            )
        if ("recovery" in plan.normalized_patch and self.backend.backend_status != "simulated"
                and "recover" not in grant["allow_actions"]):
            raise SagaError("permission_denied", "A live recovery requires solve and recover permissions")

        regional = plan.spec_ir.extras.get('schema_version') == 3
        is_build_mesh = 'build_mesh' in plan.normalized_patch
        if 'udf' in plan.spec_ir.extras and not is_build_mesh and (not regional or not worker or 'udf' not in grant['allow_actions']
                or grant.get('approval_method') not in {'oob-tty', 'oob-hmac-token'}):
            raise SagaError('permission_denied', 'Compiled sources require explicit independent UDF approval')
        if regional and not is_build_mesh and (not plan.context.get('regional_setup') or 'qualify' not in grant['allow_actions']
                         or self.backend.backend_status != 'available'
                         or bool(worker) != (plan.spec_ir.extras.get('execution') == 'regional_solve')):
            raise SagaError('permission_denied', 'Regional setup is direct; regional solving requires an authorized worker')
        if is_build_mesh and 'qualify' not in grant['allow_actions']:
            raise SagaError('permission_denied','Meshing requires explicit mesh and qualify grants')
        if worker and 'solve_spec' in plan.normalized_patch and all(
                op.params.get('monitor') for op in plan.ops if op.op_type == 'solve_stage'):
            return self._segmented(plan, preview, worker, grant, idempotency_key)

        tx_row, existed = self.store.begin_transaction(
            idempotency_key=idempotency_key,
            layer=layer,
            preview_sha256=preview_sha256,
            request=transaction_request(preview),
            worker=worker,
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
        if 'build_mesh' in plan.normalized_patch:
            from ..meshing.execution import execute_mesh
            return execute_mesh(self.store,self.backend,plan,grant,tx_id)
        if layer == "mesh":
            self.store.finalize_transaction(tx_id=tx_id, status="committed", boundary_areas=plan.boundary_areas,
                                            readback=expected)
            return {"status": "committed", "duplicate": False, "tx_id": tx_id, "readback": expected,
                    "verdict": MECHANICAL_MAX_VERDICT.value}
        checkpoint_ref: str | None = None
        try:
            if plan.ops[0].op_type in {"load_mesh", "load_case", "load_case_data"}:
                checkpoint_ref = self.backend.source_checkpoint(tx_id)
            else:
                checkpoint_ref = self.backend.checkpoint(tx_id)
            if not checkpoint_ref:
                raise ValueError("No restorable checkpoint")
            if "recovery" in plan.normalized_patch:
                machine = RecoveryStateMachine.from_dict(self.store.get_recovery_state())
                decision = machine.evaluate(**plan.normalized_patch["recovery"], has_valid_checkpoint=True)
                if machine.halted or decision.action == "apply_single_variable_recovery":
                    self.store.save_recovery_state(machine.to_dict())
                if decision.action != "apply_single_variable_recovery":
                    raise ValueError(decision.reason)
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

        manual = bool(plan.normalized_patch.keys() & {"initialize", "save_reload"})
        try:
            if "initialize" in plan.normalized_patch:
                method = plan.ops[0].params["method"]
                result = self.backend.initialize(method=method)
                if result.get("initialized") is not True or result.get("method") != method:
                    raise ValueError("initialization_failed")
            elif "save_reload" in plan.normalized_patch:
                directory, reloaded = self._save_reload(tx_id)
            elif regional or "solve_spec" in plan.normalized_patch:
                guard = SolveGuard(
                    self.store,
                    worker,
                    grant,
                    plan.spec_ir.extras.get('resource_limits', {}),
                    tx_id,
                    progress_lease=self.progress_lease,
                )
                self.backend.solve_plan(plan, guard)
                guard()
            else:
                self.backend.apply_plan(plan)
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
            if "initialize" in plan.normalized_patch:
                observed.update(manual_control="initialize", method=method)
            elif "save_reload" in plan.normalized_patch:
                observed.update(manual_control="save_reload", reloaded=reloaded)
                with (directory / "reload-receipt.json").open("x", encoding="utf-8") as receipt:
                    json.dump({**reloaded, "schema_version": 1}, receipt, indent=2, allow_nan=False)
            if manual:
                try:
                    self.store.finalize_transaction(tx_id=tx_id, status="committed",
                                                    checkpoint_ref=checkpoint_ref, readback=observed)
                except Exception:
                    # A projection export can fail after SQLite committed. Never undo a committed operation.
                    if not any(row["tx_id"] == tx_id and row["status"] == "committed"
                               for row in self.store.list_transactions()):
                        raise
            if regional:
                guard()
                path = self.store.run_dir / 'setup' / 'physics' / tx_id / 'configured.cas.h5'
                if sha256_file(path) != observed.get('configured_case_sha256'):
                    raise ValueError('regional_case_changed')
                self.store.register_artifact(path=path, role='configured_case', producer='cfd_transaction')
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
            if str(apply_exc) in {'nan_or_inf', 'license_lost', 'negative_cell_volume', 'mesh_topology_corrupt', 'physics_assumption_change'}:
                machine = RecoveryStateMachine.from_dict(self.store.get_recovery_state())
                machine.evaluate(symptom=str(apply_exc), current_residual=None)
                self.store.save_recovery_state(machine.to_dict())
            # Attempt verified rollback
            try:
                rb_state = self.backend.rollback(checkpoint_ref)
                if rb_state.get("verified") is not True:
                    raise RuntimeError("rollback did not return verified=True")
                self.store.finalize_transaction(
                    tx_id=tx_id,
                    status="rolled_back",
                    checkpoint_ref=checkpoint_ref,
                    error={"stage": "apply_or_readback", "detail": f"{type(apply_exc).__name__}: {apply_exc}",
                           **_failure_evidence(apply_exc)},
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
                        **_failure_evidence(apply_exc),
                    },
                )
                return {
                    "status": "unknown-interrupted",
                    "tx_id": tx_id,
                    "verdict": Verdict.BLOCKED.value,
                    "error": f"rollback failed: {rb_exc}",
                    "recovery_hint": f"omp-fluent recover-tx \"{self.store.run_dir}\" --tx {tx_id} --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>",
                }

        if "solve_spec" in plan.normalized_patch:
            for filename, role in (("final.cas.h5", "final_case"), ("final.dat.h5", "final_data"),
                                   ("reload-receipt.json", "reload_receipt")):
                self.store.register_artifact(path=self.store.run_dir / "solve" / "final" / filename,
                                             role=role, producer="cfd_transaction")
        if not manual:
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
