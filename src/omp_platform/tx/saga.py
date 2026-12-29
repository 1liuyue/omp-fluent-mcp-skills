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

import json
import math
from pathlib import Path
from typing import Any

from ..jobs.supervision import MemoryBudgetExceeded, SolveGuard
from .segments import SegmentJournal, transaction_request
from ..recovery import HARD_BOUNDARY_REASONS, RecoveryStateMachine
from ..security import resolve_confined_path
from ..store import RunStore, RunStoreError, grant_allows, sha256_file
from ..store._publication import PublicationUncertain, solution_origin, solution_stage
from .binding import ExecutionBinding, PREVIEW_VERSION, compute_preview_sha256, execution_requirements
from .execution import SolverBackendProtocol, confirmed_rollback, solve_control
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .case_spec_ir import CompiledTransactionPlan, LIVE_PYFLUENT_PATCH_KEYS, is_finite_number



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
    if isinstance(expected, dict):
        return isinstance(observed, dict) and expected.keys() == observed.keys() and all(
            _values_match(v, observed[k]) for k, v in expected.items())
    if isinstance(expected, (tuple, list)):
        return (isinstance(observed, (tuple, list)) and len(expected) == len(observed)
                and all(_values_match(x, y) for x, y in zip(expected, observed, strict=True)))
    return type(observed) is type(expected) and observed == expected

def _observed(backend, expected):
    observed = backend.readback(list(expected))
    if not isinstance(observed, dict):
        raise ValueError('missing_readback')
    # Validate extra observations too: permissive JSON must not commit a NaN.
    json.dumps(observed, allow_nan=False)
    mismatches = [k for k, v in expected.items() if k not in observed or not _values_match(v, observed[k])]
    if mismatches:
        # Keep the quoted control names consumed by rollback_pairs; never log actual field values.
        raise ValueError(f'readback mismatch: {mismatches!r}')
    return observed


def _stage_receipt(store, tx_id, plan, receipt, observed):
    """Keep the adapter's observations, never a producer-supplied publication identity."""
    if not isinstance(receipt, dict) or 'publication_origin' in receipt:
        raise ValueError('invalid_reload_receipt')
    if plan.spec_ir.execution == 'regional_setup':
        if not all(k in observed and _values_match(v, observed[k]) for k, v in receipt.items()):
            raise ValueError('regional_readback_mismatch')
        path = store.run_dir / 'setup' / 'physics' / tx_id / 'configured.cas.h5'
        if sha256_file(path) != observed.get('configured_case_sha256'):
            raise ValueError('regional_case_changed')
        return
    stages = receipt.get('stages')
    if (not isinstance(stages, list) or not stages or len(stages) != observed['stages_verified']
            or type(receipt.get('stages_verified')) is not int or receipt['stages_verified'] != len(stages)
            or not all(receipt.get(k) is True for k in ('finite_ok', 'reloaded', 'setup_verified', 'final_verified'))
            or not isinstance(receipt.get('methods'), dict) or not isinstance(receipt.get('fluxes'), dict)):
        raise ValueError('inconsistent_reload_receipt')
    monitor = plan.ops[-2].params.get('monitor')
    if monitor and stages[-1].get('mode') != 'transient':
        from ..jobs.convergence import Convergence
        from ..post.solve_evidence import verify_steady_reload
        if not stages[-1].get('batches'):
            raise ValueError('missing_terminal_batch')
        controller = Convergence.for_settings(monitor, plan.ops[1].params)
        metrics = verify_steady_reload(controller, stages[-1], receipt['fluxes'], receipt['methods'].get('measurements'))
        stages = [*stages[:-1], dict(stages[-1], reload_metrics=metrics)]
    payload = dict(receipt, stages=stages, publication_origin=solution_origin(store, tx_id))
    text = json.dumps(payload, allow_nan=False, indent=2)
    with (solution_stage(store, tx_id) / 'reload-receipt.json').open('x', encoding='utf-8') as stream:
        stream.write(text)


def _failure_evidence(exc):
    if isinstance(exc, MemoryBudgetExceeded):
        return {"memory_budget": exc.memory_budget}
    return {}


class SagaExecutor:
    """Executes dry-run previews and compensated writes against an external solver backend."""

    def __init__(self, store: RunStore, backend: SolverBackendProtocol, *, progress_lease: Any = None,
                 binding: ExecutionBinding | None = None) -> None:
        self.binding = binding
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
        if plan.spec_ir.schema_version == 3 and expected_readback:
            raise SagaError('unsupported_route', 'Regional readback is fixed by the plan')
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
        if self.binding:
            if self.binding.plan is not plan or not self.binding.owns(self.store, self.backend, layer, self.binding):
                raise SagaError('stale_preview', 'Execution plan is not the one bound to the project')
            self.binding.verify()
            context = self.binding.context
        else:
            context = dict(preview_version=PREVIEW_VERSION, **execution_requirements(
                plan, live=self.backend.backend_status != 'simulated'))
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

    def _guard(self, plan, preview, worker, grant, tx_id):
        return SolveGuard(self.store, worker, grant, plan.limits, tx_id,
                          progress_lease=self.progress_lease,
                          recheck=self.binding.recheck if self.binding else None,
                          actions=preview['context'].get('required_actions', ()))

    def _solve(self, plan, preview, guard, journal=None):
        control = solve_control(plan, self.backend, guard, preview, journal)
        guard()
        receipt = self.backend.solve_plan(plan, control)
        guard()
        if journal and not journal.final_pending:
            raise ValueError('missing_final_segment')
        observed = _observed(self.backend, preview['expected_readback'])
        guard()
        _stage_receipt(self.store, guard.tx_id, plan, receipt, observed)
        guard()
        return observed

    def _commit(self, tx_id, *, guard=None, **evidence):
        if self.binding:
            self.binding.verify()
        if guard:
            guard()
        return self.store.commit_execution(tx_id, binding_check=self.binding.recheck if self.binding else None,
                                           **evidence)

    def _halt_if_hard_boundary(self, exc):
        if str(exc) in HARD_BOUNDARY_REASONS:
            machine = RecoveryStateMachine.from_dict(self.store.get_recovery_state())
            machine.evaluate(symptom=str(exc), current_residual=None)
            self.store.save_recovery_state(machine.to_dict())

    def _compensate(self, guard, reference):
        guard.check_owner()
        receipt = self.backend.rollback(reference, check=lambda: guard.check_owner())
        if not confirmed_rollback(reference, receipt):
            raise RuntimeError('rollback checkpoint not verified')
        return dict(verified=True, checkpoint_ref=receipt['checkpoint_ref'])

    def _segmented(self, plan, preview, worker, grant, key):
        guard = self._guard(plan, preview, worker, grant, '')
        journal = SegmentJournal(guard, self.backend, preview, key)
        try:
            journal.begin('restore' if journal.resume else 'setup')
            observed = self._solve(plan, preview, guard, journal)
            self._commit(journal.tx_id, guard=guard, checkpoint_ref=journal.before, readback={**observed, **guard.resources()})
        except PublicationUncertain:
            raise
        except Exception as exc:
            self._halt_if_hard_boundary(exc)
            status = 'blocked'
            if journal.tx_id:
                status = 'unknown-interrupted'
                error = {'stage': 'segment', 'detail': str(exc), **_failure_evidence(exc)}
                if journal.before and not isinstance(exc, SystemError):
                    try:
                        error['rollback'] = self._compensate(guard, journal.before)
                        status = 'rolled_back'
                    except Exception as rollback_error:
                        error['rollback'] = str(rollback_error)
                try:
                    self.store.finalize_transaction(tx_id=journal.tx_id, status=status,
                                                    checkpoint_ref=journal.before, error=error)
                except RunStoreError as lost:
                    if status != 'rolled_back' or str(lost) != 'lost_worker_lease':
                        raise
                    status = 'unknown-interrupted'
                    error['rollback'] = str(lost)
                    self.store.finalize_transaction(tx_id=journal.tx_id, status=status,
                                                    checkpoint_ref=journal.before, error=error)
            return {'status':status, 'tx_id':journal.tx_id, 'error':str(exc), 'verdict':Verdict.BLOCKED.value}
        return {'status':'committed', 'duplicate':False, 'tx_id':journal.tx_id, 'readback':observed,
                'verdict':MECHANICAL_MAX_VERDICT.value}

    def _duplicate(self, tx_row, preview, idempotency_key):
        preview_sha256 = preview['preview_sha256']
        is_build_mesh = 'build_mesh' in preview['patch']
        if tx_row["preview_sha256"] != preview_sha256:
            raise SagaError(
                "idempotency_conflict",
                f"Idempotency key {idempotency_key!r} was already used with a different patch/preview digest.",
            )
        status = tx_row["status"]
        if status == "committed" and tx_row["resolution"] is None:
            if is_build_mesh:
                from ..meshing.binding import verified_mesh_receipt
                _, mesh = verified_mesh_receipt(self.store, self.store.verify_spec_snapshot_integrity()['spec'])
                if mesh['tx_id'] != tx_row['tx_id']:
                    raise SagaError('mesh_binding_mismatch', 'Committed mesh does not match replay')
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

    def _save_reload(self, tx_id: str, check) -> tuple[Path, dict[str, Any]]:
        root = self.store.run_dir
        directory = root / "solve" / "snapshots" / tx_id
        if resolve_confined_path(directory, [root], must_exist=False) != directory:
            raise ValueError("invalid_snapshot_directory")
        directory.mkdir(parents=True, exist_ok=False)
        check()
        case, data = self.backend.save_case_data(directory)
        for path, filename in ((case, "final.cas.h5"), (data, "final.dat.h5")):
            if resolve_confined_path(path, [directory], must_exist=True) != directory / filename:
                raise ValueError("unexpected_snapshot_path")
        check()
        result = self.backend.reload_case_data(case, data, check=check)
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

        existing = self.store.transaction_for_key(idempotency_key)
        if existing and existing["status"] == "committed" and not self.store.has_unresolved_transactions():
            return self._duplicate(existing, preview, idempotency_key)

        grant = self.store.get_active_grant()
        if not grant_allows(grant):
            raise SagaError(
                "permission_denied",
                "Run is stopped or locked read-only.",
            )
        context = preview["context"]
        regional = plan.spec_ir.schema_version == 3
        is_build_mesh = "build_mesh" in plan.normalized_patch
        if not is_build_mesh and plan.normalized_patch.keys() & {"initialize", "save_reload"} and not self.backend.connected:
            raise SagaError("not_connected", "Manual operation requires a connected solver")
        live = self.backend.backend_status != "simulated"
        if live and not self.binding:
            raise SagaError("execution_binding_required", "Live execution requires verified project and host evidence")
        if regional and not is_build_mesh and (not context.get("regional_setup") or self.backend.backend_status != "available"):
            raise SagaError("live_solver_required", "Regional setup and solving require an available live Fluent backend")
        if self.binding:
            self.binding.verify()
        if live and layer == 'solve':
            if not self.backend.connected:
                raise SagaError('not_connected', 'Live operation requires a bound solver')
            profile = context['capabilities']
            identity = dict(context['session'], build_id=profile['build_id'], product_version=profile['product_version'])
            if self.backend.execution_identity() != identity:
                raise SagaError('session_config_mismatch', 'Actual solver does not match the bound SP0 session')
        if worker and 'solve_spec' in plan.normalized_patch and all(
                op.params.get('monitor') for op in plan.ops if op.op_type == 'solve_stage'):
            existing = self.store.transaction_for_key(idempotency_key)
            if existing:
                return self._duplicate(existing, preview, idempotency_key)
            return self._segmented(plan, preview, worker, grant, idempotency_key)

        tx_row, existed = self.store.begin_transaction(
            idempotency_key=idempotency_key,
            layer=layer,
            preview_sha256=preview_sha256,
            request=transaction_request(preview),
            worker=worker, grant_id=grant['grant_id'], required_actions=preview['context'].get('required_actions', ()),
        )
        if existed:
            return self._duplicate(tx_row, preview, idempotency_key)

        tx_id = str(tx_row["tx_id"])
        if 'build_mesh' in plan.normalized_patch:
            from ..meshing.execution import execute_mesh
            return execute_mesh(self.store, self.backend, plan, grant, tx_id,
                                host=context['host'], recheck=self.binding.recheck)
        if layer == 'mesh':
            self._commit(tx_id, boundary_areas=plan.boundary_areas, readback=expected)
            return {"status": "committed", "duplicate": False, "tx_id": tx_id, "readback": expected,
                    "verdict": MECHANICAL_MAX_VERDICT.value}
        checkpoint_ref: str | None = None
        try:
            guard = self._guard(plan, preview, worker, grant, tx_id)
            guard()
            if plan.ops[0].op_type in {"load_mesh", "load_case", "load_case_data"}:
                checkpoint_ref = self.backend.source_checkpoint(tx_id, check=lambda: guard())
            else:
                checkpoint_ref = self.backend.checkpoint(tx_id)
            if not isinstance(checkpoint_ref, str) or not checkpoint_ref.strip():
                raise ValueError("No restorable checkpoint")
            if "recovery" in plan.normalized_patch:
                guard()
                machine = RecoveryStateMachine.from_dict(self.store.get_recovery_state())
                decision = machine.evaluate(**plan.normalized_patch["recovery"], has_valid_checkpoint=True)
                if machine.halted or decision.action == "apply_single_variable_recovery":
                    self.store.save_recovery_state(machine.to_dict())
                if decision.action != "apply_single_variable_recovery":
                    raise ValueError(decision.reason)
                self.store.record_recovery_attempt(tx_id, machine.attempts)
        except Exception as exc:  # noqa: BLE001
            self._halt_if_hard_boundary(exc)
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

        manual = bool(plan.normalized_patch.keys() & {'initialize', 'save_reload'})
        try:
            guard()
            if regional or 'solve_spec' in plan.normalized_patch:
                observed = self._solve(plan, preview, guard)
            else:
                if 'initialize' in plan.normalized_patch:
                    method = plan.ops[0].params['method']
                    result = self.backend.initialize(method=method, check=lambda: guard())
                    if result.get('initialized') is not True or result.get('method') != method:
                        raise ValueError('initialization_failed')
                elif 'save_reload' in plan.normalized_patch:
                    directory, reloaded = self._save_reload(tx_id, lambda: guard())
                else:
                    self.backend.apply_plan(plan, lambda: guard())
                if simulate_crash_after_apply:
                    raise SystemError('simulated crash after external apply before state.db commit')
                guard()
                observed = _observed(self.backend, expected)
                if manual:
                    if 'initialize' in plan.normalized_patch:
                        observed.update(manual_control='initialize', method=method)
                    else:
                        observed.update(manual_control='save_reload', reloaded=reloaded)
                        with (directory / 'reload-receipt.json').open('x', encoding='utf-8') as receipt:
                            json.dump({**reloaded, 'schema_version': 1}, receipt, indent=2, allow_nan=False)
                guard()
            self._commit(tx_id, guard=guard, checkpoint_ref=checkpoint_ref, readback=observed)
        except PublicationUncertain:
            raise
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
            self._halt_if_hard_boundary(apply_exc)
            try:
                rollback = self._compensate(guard, checkpoint_ref)
                self.store.finalize_transaction(
                    tx_id=tx_id,
                    status="rolled_back",
                    checkpoint_ref=checkpoint_ref,
                    error={"stage": "apply_or_readback", "detail": f"{type(apply_exc).__name__}: {apply_exc}",
                           "rollback": rollback, **_failure_evidence(apply_exc)},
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

        return {
            "status": "committed",
            "duplicate": False,
            "tx_id": tx_id,
            "checkpoint_ref": checkpoint_ref,
            "verdict": MECHANICAL_MAX_VERDICT.value,
            "readback": observed,
        }
