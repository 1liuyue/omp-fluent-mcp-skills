"""Local worker ownership. The OS lock serializes solver launches, SQLite fences the Run."""
from __future__ import annotations

import math
import os
from collections import deque
from contextlib import contextmanager
from pathlib import Path
import shutil
import threading
import time

import psutil

from omp_platform.store import RunStoreError, grant_allows
from omp_platform.security.paths import file_stamp
from omp_platform.store._external import external_scope, release_slot, slot_path, write_slot
from omp_platform.store._coordination import execution_fence, try_lock, workstation_file, workstation_root
from omp_platform.verdicts import Verdict

from ._reservations import reservations, totals
from .process_memory import worker_memory


def _resolve_max_slots(max_slots: int | None) -> int:
    if max_slots is not None:
        if isinstance(max_slots, bool) or not isinstance(max_slots, int) or max_slots < 1:
            raise ValueError(f'max_slots must be a positive integer, got {max_slots!r}')
        return max_slots
    raw = os.environ.get('OMP_FLUENT_MAX_SLOTS', '').strip()
    if not raw:
        return 1
    try:
        val = int(raw)
    except ValueError as exc:
        raise ValueError(f'Invalid OMP_FLUENT_MAX_SLOTS: {raw!r}') from exc
    if val < 1:
        raise ValueError(f'OMP_FLUENT_MAX_SLOTS must be >= 1, got {val!r}')
    return val


def reserved_workstation_resources(*, exclude_pid: int | None = None) -> dict[str, float]:
    """A read never deletes stale metadata. Acquisition replaces a dead owner's slot under the fence."""
    return totals(reservations(exclude_pid=exclude_pid))


def resource_limits(spec):
    """Translate the graph budget into the units used by the workstation guard."""
    if spec.get("schema_version") != 4:
        return spec.get("resource_limits") or {}
    budget = spec["resources"]
    return dict(max_cores=budget["cores"], max_ram_gb=budget["memory_gb"],
                max_wall_seconds=int(budget["wall_time_s"]) if float(budget["wall_time_s"]).is_integer() else budget["wall_time_s"],
                **{k: budget[k] for k in ("min_free_disk_gb",) if k in budget})



def slot_requirements(spec, *, cores=None):
    limits = resource_limits(spec)
    count = cores or limits.get('max_cores', 1)
    cells = (spec.get('source') or {}).get('cell_count')
    return dict(reserve_cores=count, reserve_ram_gb=estimate_admission_ram_gb(
        dict(limits, max_cores=count), cell_count=cells))


@contextmanager
def workstation_slot(*, max_slots: int | None = None, reserve_ram_gb: float | None = None, reserve_cores: int | None = None):
    """One OS lock for the execution, one short critical section for aggregate capacity."""
    slots = _resolve_max_slots(max_slots)
    ram = 0. if reserve_ram_gb is None else reserve_ram_gb
    cores = 0 if reserve_cores is None else reserve_cores
    if type(cores) is not int or cores < 0 or type(ram) not in (float, int) or not 0 <= ram < math.inf:
        raise RunStoreError('invalid_workstation_reservation')
    with execution_fence():
        claims = reservations(acquire=True)
        occupied = {row['slot_id'] for row in claims}
        # A different client's configuration must not expand an existing lease.
        capacity = min((row.get('max_slots', 1) for row in claims), default=slots)
        capacity = min(slots, capacity)
        if len(claims) >= capacity:
            raise RunStoreError('workstation_busy')
        for slot_id in range(capacity):
            if slot_id in occupied:
                continue
            metadata = slot_path(slot_id)
            name = 'omp-fluent-worker.lock' if slot_id == 0 else f'omp-fluent-worker-slot-{slot_id}.lock'
            stream = workstation_file(workstation_root() / name, lock=True, create=True)
            if try_lock(stream):
                break
            stream.close()
        else:
            raise RunStoreError('workstation_busy')
        try:
            reserved = totals(claims)
            available = psutil.cpu_count()
            if cores and (not available or reserved['reserved_cores'] + cores > available):
                raise RunStoreError('core_budget_exceeded')
            if ram and ((reserved['reserved_ram_gb'] + ram) * 1e9 + _host_reserve_bytes()
                        > psutil.virtual_memory().available):
                raise RunStoreError('insufficient_available_memory')
            write_slot(metadata, dict(slot_id=slot_id, max_slots=slots, pid=os.getpid(), process_start=psutil.Process().create_time(),
                                      reserved_cores=cores, reserved_ram_gb=ram))
        except BaseException:
            stream.close()
            raise
    try:
        yield slot_id
    finally:
        try:
            with stream, execution_fence():
                try:
                    release_slot(metadata)
                finally:
                    stream.close()  # Release the OS slot before the capacity fence.
        except RunStoreError:
            # Never leave ghost slot metadata in a long-lived process if the fence timed out.
            try:
                release_slot(metadata)
            finally:
                stream.close()


def _admission_bytes(limits: dict, cell_count: int | None) -> int:
    cap = limits.get('max_ram_gb')
    cores = max(1, int(limits.get('max_cores', 1)))
    # Fluent 24.2 SP0 baseline RSS is ~0.9-1.0 GB/core + ~1.2 GB/M cells, minimum 2.2 GB admission floor when cap >= 2.2.
    estimated = max(2_200_000_000, 950_000_000 * cores + 1200 * max(0, cell_count or 0))
    return estimated if cap is None else min(math.ceil(float(cap) * 1e9), estimated)


def estimate_admission_ram_gb(limits: dict, *, cell_count: int | None = None) -> float:
    """Compute the startup estimate capped by max_ram_gb, independently of the host reserve."""
    return _admission_bytes(limits, cell_count) / 1e9


def _host_reserve_bytes() -> int:
    raw = os.environ.get('OMP_FLUENT_MIN_AVAILABLE_RAM_GB', '1')
    try:
        gb = float(raw)
        if not math.isfinite(gb) or gb < 1:
            raise ValueError
        return math.ceil(gb * 1e9)
    except (ValueError, OverflowError) as exc:
        raise RunStoreError('invalid_min_available_ram_gb') from exc


def _admission_memory(limits, cell_count):
    available = psutil.virtual_memory().available
    reserve = _host_reserve_bytes()
    other = reserved_workstation_resources(exclude_pid=os.getpid())['reserved_ram_gb']
    required = _admission_bytes(limits, cell_count)
    effective = available - reserve - math.ceil(other * 1e9)
    return dict(available_ram_gb=available / 1e9, other_reserved_ram_gb=other,
                min_available_ram_gb=reserve / 1e9, effective_available_ram_gb=max(0, effective) / 1e9,
                admission_floor_gb=required / 1e9, admission_shortfall_bytes=max(0, required - effective))


def host_budget_advisory(root: str | Path, limits: dict, *, cell_count: int | None = None) -> dict:
    """Read-only host RAM/disk advisory surfaced during dry-run and grant proposal before approval."""
    free = shutil.disk_usage(root).free
    free_disk_gb = free / 1e9
    min_disk_gb = float(limits.get('min_free_disk_gb') or 0.0)
    memory = _admission_memory(limits, cell_count)
    cap_ram_gb = float(limits['max_ram_gb']) if limits.get('max_ram_gb') is not None else None
    warnings: list[str] = []
    if free < min_disk_gb * 1e9:
        warnings.append(f'free_disk_gb={free_disk_gb} < min_free_disk_gb={min_disk_gb}')
    if memory['admission_shortfall_bytes']:
        warnings.append(f"insufficient_available_memory: shortfall_bytes={memory['admission_shortfall_bytes']}")
    return {
        **memory,
        'max_ram_gb': cap_ram_gb,
        'free_disk_gb': free_disk_gb,
        'min_free_disk_gb': min_disk_gb,
        'would_pass_admission': not warnings,
        'warnings': warnings,
    }


class MemoryBudgetExceeded(RunStoreError):
    """Preserve the RSS reading that tripped the limit and any recent samples."""

    def __init__(self, message, limit_bytes, samples):
        super().__init__(message)
        self.memory_budget = dict(limit_bytes=limit_bytes, samples=list(samples))


def check_budget(root, limits, elapsed, *, admission=False, cell_count: int | None = None, memory_history=None):
    if elapsed >= limits.get('max_wall_seconds', float('inf')):
        raise RunStoreError('wall_time_exhausted')
    free = shutil.disk_usage(root).free
    rss = None
    if free < limits.get('min_free_disk_gb', 0) * 1e9:
        raise RunStoreError('insufficient_disk')
    if admission:
        if _admission_memory(limits, cell_count)['admission_shortfall_bytes']:
            raise RunStoreError('insufficient_available_memory')
    else:
        # Live system availability already reflects other running workers.
        available, reserve = psutil.virtual_memory().available, _host_reserve_bytes()
        if available < reserve:
            raise RunStoreError(f'host_memory_reserve_breached: available_bytes={available}, reserve_bytes={reserve}')
    cap = limits.get('max_ram_gb')
    if cap is not None:
        reading = dict(worker_memory(root, psutil.Process()), elapsed_s=elapsed)
        if memory_history is not None:
            memory_history.append(reading)
        rss = reading["rss_bytes"]
        if rss > cap * 1e9:
            hint = ' (Fluent 24.2 SP0 baseline RSS is ~1.5-1.6 GB/core; consider max_ram_gb >= 3.0)' if 1.0 <= cap < 2.5 else ''
            limit = int(cap * 1e9)
            raise MemoryBudgetExceeded(
                f'memory_budget_exceeded: sampled_rss_bytes={rss}, limit_bytes={limit}{hint}',
                limit, memory_history or [reading])
    return rss, free


def verify_launch_inputs(store, anchor):
    """Hash once at preflight. Under the launch fence check only the observed file identities."""
    from omp_platform.project.manager import verify_live_project

    observed = {}
    verify_live_project(store, anchor, observe=lambda path: observed.setdefault(path, file_stamp(path)))

    def recheck():
        if any(file_stamp(path) != stamp for path, stamp in observed.items()):
            raise RunStoreError('input_drift')

    return recheck


def run_native_check(operation, cores, invoke, *, store=None):
    """One metered standalone invocation. Never wrap a transaction's internal checks."""
    usage = dict(operation=operation, source="run" if store else "standalone",
                 run_id=store.run_dir.name if store else None, requested_cores=cores,
                 charged=False, wall_seconds=None, core_seconds=None,
                 peak_sampled_rss_bytes=None, peak_memory_available=False)

    def blocked(reason):
        if operation == "doctor":
            return dict(status=Verdict.UNKNOWN.value, stage=reason)
        return dict(status="blocked", reason=reason, overall_verdict=Verdict.UNKNOWN.value)

    try:
        if cores < 1:
            raise RunStoreError("invalid_core_count")
        remaining = None
        meter = None
        reservation = dict(reserve_cores=cores, reserve_ram_gb=estimate_admission_ram_gb({'max_cores': cores}))
        recheck = None
        if store:
            anchor = store.verify_spec_snapshot_integrity()
            recheck = verify_launch_inputs(store, anchor)
            store.require_task_not_stopped(anchor)
            if store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get('halted'):
                raise RunStoreError('unresolved_or_halted')
            limits = resource_limits(anchor['spec'])
            if cores > limits['max_cores']:
                raise RunStoreError('core_budget_exceeded')
            reservation = slot_requirements(anchor['spec'], cores=cores)
            usage['snapshot_sha256'] = anchor['snapshot_file_sha256']
        with workstation_slot(**reservation) as slot:
            if store:
                previous = store.native_check_usage(task=True)['wall_seconds']
                check_budget(store.run_dir, limits, previous, admission=True)
                meter = store.reserve_execution(operation, cores, limits['max_wall_seconds'] - previous, flexible=True)
                meter.start()
                remaining = meter.seconds
            result = blocked('native_check_aborted')
            start = time.perf_counter()
            try:
                with external_scope(slot, meter, recheck=recheck):
                    result = invoke(remaining)
            except (OSError, RuntimeError, ValueError) as exc:
                # Launch exceptions can contain server-info credentials.
                result = dict(blocked('native_check_failed'), error_type=type(exc).__name__)
            finally:
                elapsed = time.perf_counter() - start
                if meter:
                    if meter.external_pending:
                        result = dict(result, cleanup_error='session_exit_not_verified')
                    settled = meter.finish(result['status'])
                    elapsed = settled['execution_seconds']
                    usage.update(attempt_id=settled['attempt_id'], task_id=settled['task_id'])
                usage.update(charged=True, wall_seconds=elapsed, core_seconds=cores * elapsed)
            if remaining is not None and elapsed >= remaining:
                result = blocked('wall_time_exhausted')
            if store:
                store.append_event(phase='env', action='native_check', target=operation,
                                   mutating=False, status=result['status'], detail=usage)
    except RunStoreError as exc:
        result = blocked(str(exc))
    return dict(result, resource_usage=usage, evidence_kind="independent_native_check")


class ProgressLease:
    """Thread-safe progress tracker preventing split-brain lease renewal when the main solver thread hangs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_progress = time.monotonic()
        self.stalled = False

    @property
    def last_progress_monotonic(self) -> float:
        with self._lock:
            return self._last_progress

    def mark_progress(self) -> None:
        with self._lock:
            self._last_progress = time.monotonic()


@contextmanager
def renewing(store, worker, *, interval_s: float = 5.0, stall_timeout_s: float | None = None):
    """Renew worker lease periodically, stopping renewal if main thread stalls beyond `stall_timeout_s`."""
    if isinstance(interval_s, bool) or not isinstance(interval_s, (int, float)) or not math.isfinite(float(interval_s)) or float(interval_s) <= 0:
        raise ValueError(f'interval_s must be positive and finite, got {interval_s!r}')
    if stall_timeout_s is not None and (
        isinstance(stall_timeout_s, bool) or not isinstance(stall_timeout_s, (int, float))
        or not math.isfinite(float(stall_timeout_s)) or float(stall_timeout_s) <= 0
    ):
        raise ValueError(f'stall_timeout_s must be positive and finite, got {stall_timeout_s!r}')
    stop = threading.Event()
    lease = ProgressLease()

    def refresh():
        while not stop.wait(interval_s):
            if stall_timeout_s is not None and (time.monotonic() - lease.last_progress_monotonic) > stall_timeout_s:
                lease.stalled = True
                return
            try:
                store.heartbeat(worker)
            except RunStoreError:
                return

    thread = threading.Thread(target=refresh, daemon=True)
    thread.start()
    try:
        yield lease
    finally:
        stop.set()
        thread.join()


class SolveGuard:
    def __init__(self, store, worker, grant, limits, tx_id, *, progress_lease: ProgressLease | None = None,
                 recheck=None, actions=()):
        self.store, self.worker, self.grant = store, worker, grant
        self.limits, self.tx_id = limits, tx_id
        self.progress_lease = progress_lease
        self.started = time.monotonic()
        self.native_seconds = store.native_check_usage(task=True)["wall_seconds"] if limits.get("max_wall_seconds") else 0
        self.recheck, self.actions = recheck, frozenset(actions)
        self.peak_rss = self.min_free = None
        self._memory_history = deque(maxlen=4)

    def resources(self):
        return dict(elapsed_s=time.monotonic()-self.started, peak_sampled_rss_bytes=self.peak_rss,
                    min_free_disk_bytes=self.min_free)

    def pause_for_sample(self, reason):
        if not self.worker:
            raise RunStoreError(reason)
        job = self.store.get_kv('solve_job')
        self.publish({'decision':'paused_missing_sample', 'reason': reason})
        if job['state'] == 'running':
            self.store.transition_solve_job(job['job_id'], 'pause')
        self()

    def check_owner(self):
        if self.worker:
            self.store.verify_execution_owner(self.worker)
        self.store.require_external_clear(continuing=True)

    def __call__(self):
        while True:
            if self.worker:
                job_now = self.store.verify_execution_owner(self.worker)
                if job_now['state'] not in ('running', 'paused'):
                    with self.store._connect(write=False) as conn:
                        if not conn.execute("SELECT 1 FROM events WHERE action = 'revoke_grant' LIMIT 1").fetchone():
                            raise RunStoreError('operator_interrupt')
            active = self.store.get_active_grant()
            if not grant_allows(active, self.actions | {'solve'}, grant_id=self.grant['grant_id']):
                raise RunStoreError('permission_denied: grant revoked or changed')
            if (self.store.get_recovery_state() or {}).get('halted'):
                raise RunStoreError('recovery_halted')
            integrity = self.store.verify_spec_snapshot_integrity()
            if not integrity['ok']:
                raise RunStoreError('invalid_spec_snapshot')
            meter = self.store.execution_meter
            if meter is not None:
                meter.check()
            if integrity.get('anchored'):
                self.store.require_task_not_stopped(integrity)
            if spec := integrity.get('spec'):
                from ..tx.permissions import required_solve_actions
                if not set(required_solve_actions(spec, delivery=bool(self.worker))).issubset(active['allow_actions']):
                    raise RunStoreError('permission_denied: required grant actions changed')
            try:
                rss, free = check_budget(self.store.run_dir, self.limits, self.native_seconds + time.monotonic() - self.started,
                                         memory_history=self._memory_history)
            except MemoryBudgetExceeded as exc:
                trigger = exc.memory_budget['samples'][-1]['rss_bytes']
                self.peak_rss = max(self.peak_rss or trigger, trigger)
                if meter is not None:
                    meter.sample(trigger)
                raise
            if meter is not None:
                meter.sample(rss)
            if rss is not None:
                self.peak_rss = max(self.peak_rss or rss, rss)
            self.min_free = min(free, self.min_free) if self.min_free is not None else free
            if self.recheck is not None:
                self.recheck()
            self.store.require_external_clear(continuing=True)
            if not self.worker:
                return
            job = self.store.verify_execution_owner(self.worker)
            if job['state'] == 'running':
                if self.progress_lease is not None:
                    self.progress_lease.mark_progress()
                return
            if job['state'] != 'paused':
                raise RunStoreError('operator_interrupt')
            time.sleep(.25)

    def publish(self, sample):
        if self.worker:
            self.store.heartbeat(self.worker, observation={**sample, 'tx_id': self.tx_id, **self.resources()})
        else:
            self.store.append_event(phase='solve', action='sample', target=self.tx_id, mutating=False,
                                    status=sample['decision'], detail=sample)
