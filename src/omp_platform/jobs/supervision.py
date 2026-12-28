"""Local worker ownership. The OS lock serializes solver launches, SQLite fences the Run."""
from __future__ import annotations

import json
import math
import os
from collections import deque
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
import threading
import time

import psutil

from omp_platform.store import RunStoreError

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
    """Sum RAM and cores reserved by other live workstation slots to prevent TOCTOU oversubscription."""
    tmp = Path(tempfile.gettempdir())
    total_ram_gb = 0.0
    total_cores = 0.0
    for meta_file in tmp.glob('omp-fluent-worker-slot-*.meta.json'):
        try:
            data = json.loads(meta_file.read_text(encoding='utf-8'))
            pid = int(data.get('pid', -1))
        except (OSError, ValueError, TypeError):
            continue
        if pid <= 0 or not psutil.pid_exists(pid):
            try:
                meta_file.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if exclude_pid is not None and pid == exclude_pid:
            continue
        ram = data.get('reserved_ram_gb')
        cores = data.get('reserved_cores')
        if isinstance(ram, (int, float)) and not isinstance(ram, bool) and math.isfinite(float(ram)) and float(ram) > 0:
            total_ram_gb += float(ram)
        if isinstance(cores, (int, float)) and not isinstance(cores, bool) and math.isfinite(float(cores)) and float(cores) > 0:
            total_cores += float(cores)
    return {'reserved_ram_gb': total_ram_gb, 'reserved_cores': total_cores}


@contextmanager
def workstation_slot(*, max_slots: int | None = None, reserve_ram_gb: float | None = None, reserve_cores: int | None = None):
    """Acquire one of `max_slots` OS-locked workstation execution slots (default 1, configurable via OMP_FLUENT_MAX_SLOTS)."""
    slots = _resolve_max_slots(max_slots)
    tmp = Path(tempfile.gettempdir())
    for slot_id in range(slots):
        lock_name = 'omp-fluent-worker.lock' if slot_id == 0 else f'omp-fluent-worker-slot-{slot_id}.lock'
        stream = (tmp / lock_name).open('a+b')
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            continue
        meta_path = tmp / f'omp-fluent-worker-slot-{slot_id}.meta.json'
        if reserve_ram_gb is not None or reserve_cores is not None:
            meta_payload = {
                'slot_id': slot_id,
                'pid': os.getpid(),
                'reserved_ram_gb': float(reserve_ram_gb) if reserve_ram_gb is not None else 0.0,
                'reserved_cores': int(reserve_cores) if reserve_cores is not None else 0,
            }
            try:
                meta_path.write_text(json.dumps(meta_payload), encoding='utf-8')
            except OSError:
                pass
        try:
            yield slot_id
        finally:
            try:
                meta_path.unlink(missing_ok=True)
            except OSError:
                pass
            stream.close()
        return
    raise RunStoreError('workstation_busy')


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
    def __init__(self, store, worker, grant, limits, tx_id, *, progress_lease: ProgressLease | None = None):
        self.store, self.worker, self.grant = store, worker, grant
        self.limits, self.tx_id = limits, tx_id
        self.progress_lease = progress_lease
        self.started = time.monotonic()
        self.journal = None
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

    def __call__(self):
        while True:
            active = self.store.get_active_grant()
            if (not active or active['grant_id'] != self.grant['grant_id'] or 'solve' not in active['allow_actions']
                    or active['scope'] == 'read-only'):
                raise RunStoreError('permission_denied: grant revoked or changed')
            if (self.store.get_recovery_state() or {}).get('halted'):
                raise RunStoreError('recovery_halted')
            integrity = self.store.verify_spec_snapshot_integrity()
            if not integrity['ok']:
                raise RunStoreError('invalid_spec_snapshot')
            if spec := integrity.get('spec'):
                from ..tx.permissions import required_solve_actions
                if not set(required_solve_actions(spec, delivery=bool(self.worker))).issubset(active['allow_actions']):
                    raise RunStoreError('permission_denied: required grant actions changed')
            try:
                rss, free = check_budget(self.store.run_dir, self.limits, time.monotonic() - self.started,
                                         memory_history=self._memory_history)
            except MemoryBudgetExceeded as exc:
                trigger = exc.memory_budget["samples"][-1]["rss_bytes"]
                self.peak_rss = max(self.peak_rss or trigger, trigger)
                raise
            if rss is not None:
                self.peak_rss = max(self.peak_rss or rss, rss)
            self.min_free = min(free, self.min_free) if self.min_free is not None else free
            if not self.worker:
                return
            job = self.store.get_kv('solve_job')
            if job.get('worker') != self.worker or job['lease_until'] <= time.time():
                raise RunStoreError('lost_worker_lease')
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
