"""The solver boundary. A solver may observe and request a step, never authorize it."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from ..store._publication import solution_stage
from .ir_types import CompiledTransactionPlan

Check = Callable[[], None]


@dataclass(frozen=True, slots=True, kw_only=True)
class SolveControl:
    """Per-invocation capabilities. No grant, journal, store or general write method."""

    check: Check
    current_tx: Callable[[], str]
    host: Mapping[str, Any]
    segmented: bool
    resume: dict | None
    restored: Check
    configure: Callable[[int], None]
    configured: Callable[[int, dict, list], None]
    monitor: Callable[[int, dict, dict, list, Any], dict]
    transient: Callable[[int, dict, dict, list, Any], dict]
    final_directory: Callable[[], Path]
    udf_retry: Callable[[], str]
    owner: Check | None = None

    def check_owner(self) -> None:
        """For cleanup only. Revocation cannot authorize a write or strand an owned session."""
        (self.owner or self.check)()

    def __call__(self) -> None:
        self.check()

    @property
    def tx_id(self) -> str:
        return self.current_tx()


class SolverBackendProtocol(Protocol):
    """The operations consumed by the Saga, independently of a particular transport."""

    connected: bool

    @property
    def backend_name(self) -> str: ...
    @property
    def backend_status(self) -> str: ...
    def checkpoint(self, label: str) -> str: ...
    def source_checkpoint(self, label: str, *, check: Check) -> str: ...
    def apply_plan(self, plan: CompiledTransactionPlan, check: Check) -> None: ...
    def initialize(self, method: str, *, check: Check) -> dict[str, Any]: ...
    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]: ...
    def reload_case_data(self, cas_path: Path, dat_path: Path, *, check: Check) -> dict[str, Any]: ...
    def solve_plan(self, plan: CompiledTransactionPlan, control: SolveControl) -> dict[str, Any]: ...
    def readback(self, keys: list[str]) -> dict[str, Any]: ...
    def rollback(self, checkpoint_ref: str, *, check: Check) -> dict[str, Any]: ...
    def execution_identity(self) -> dict[str, Any]: ...


def confirmed_rollback(reference: str, receipt: object) -> bool:
    """A live restore must identify its own checkpoint, not just echo success."""
    return (isinstance(reference, str) and bool(reference.strip()) and isinstance(receipt, dict)
            and receipt.get('verified') is True and receipt.get('checkpoint_ref') == reference)


def _previous_build(store):
    job = store.get_kv('solve_job') or {}
    previous = job.get('job_id', '').rsplit(':', 1)[-1]
    if previous and any(row['tx_id'] == previous and row['outcome'] == 'rollback_verified'
                        and row['checkpoint_ref'] == 'empty-owned:' + previous
                        and row['preview_sha256'] == job['preview_sha256'] for row in store.list_transactions()):
        return previous
    raise ValueError('udf_library_already_exists')


def solve_control(plan, backend, guard, preview, journal=None) -> SolveControl:
    """Create only the callbacks for this frozen invocation; keep the actual journal private."""
    stages = tuple(op for op in plan.ops if op.op_type == 'solve_stage')
    resume = journal.resume if journal else None
    profile = preview['context'].get('capabilities', {})
    host = {k: profile[k] for k in ('build_id', 'product_version', 'profile_sha256', 'pyfluent_version') if k in profile}

    next_stage = resume['stage'] if resume else 0
    step = 'restore' if resume else 'configure'

    def restored():
        nonlocal step
        if step != 'restore' or not journal.tx_id:
            raise ValueError('unexpected_restore')
        journal.commit(dict(resume, batches=[]), restartable=True)
        step = 'configure'

    def configure(index):
        nonlocal next_stage, step
        if step != 'configure' or type(index) is not int or index != next_stage or not 0 <= index < len(stages):
            raise ValueError('unexpected_stage')
        if journal and not journal.tx_id:
            journal.begin({'configure_stage': index})
        guard()
        params = stages[index].params
        next_stage += 1
        if params.get('time_step_s') is not None and 'steps' not in params:
            step = 'transient'
        elif params.get('monitor'):
            step = 'configured'

    def require_stage(index, history, expected):
        if step != expected or type(index) is not int or index != next_stage - 1 or len(history) != index:
            raise ValueError('unexpected_monitored_stage')

    def configured(index, methods, history):
        nonlocal step
        require_stage(index, history, 'configured')
        if journal and journal.tx_id:
            journal.commit(dict(stage=index, methods=methods, stages=history, batches=[], last_iteration=None))
        step = 'monitor'

    def monitor(index, settings, methods, history, io):
        nonlocal step
        from .monitoring import run_monitor
        require_stage(index, history, 'monitor')
        step = 'executing'
        result = run_monitor(plan, backend, guard, journal, index, settings, methods, history, io)
        if next_stage < len(stages) and result['stop'] != 'converged':
            raise ValueError('Stage budget exhausted before switch')
        step = 'configure'
        return result

    def transient(index, settings, methods, history, io):
        nonlocal step
        from .transient import run_transient
        require_stage(index, history, 'transient')
        step = 'executing'
        result = run_transient(io, stages[index].params, settings, index, guard, methods, history,
                               run_dir=guard.store.run_dir, checkpoint=backend.checkpoint,
                               final=next_stage == len(stages))
        step = 'configure'
        return result

    def final_directory():
        nonlocal step
        if (not stages or next_stage != len(stages) or step != 'configure'
                or plan.ops[-1].op_type != 'save_verify'):
            raise ValueError('unexpected_terminal_save')
        step = 'save'
        if journal:
            journal.begin('save_verify', final=True)
        guard()
        return solution_stage(guard.store, guard.tx_id)

    def udf_retry():
        guard()
        if 'udf' not in plan.spec_ir.extras:
            raise ValueError('unplanned_udf')
        return _previous_build(guard.store)

    return SolveControl(check=lambda: guard(), current_tx=lambda: guard.tx_id, host=MappingProxyType(host),
                        segmented=journal is not None, resume=deepcopy(resume), restored=restored,
                        configure=configure, configured=configured, monitor=monitor,
                        transient=transient, final_directory=final_directory,
                        udf_retry=udf_retry, owner=lambda: guard.check_owner())
