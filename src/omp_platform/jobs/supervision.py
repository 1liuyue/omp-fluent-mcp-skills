"""Local worker ownership. The OS lock serializes solver launches, SQLite fences the Run."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
import threading
import time

import psutil

from omp_platform.store import RunStoreError


@contextmanager
def workstation_slot():
    import os
    with (Path(tempfile.gettempdir()) / 'omp-fluent-worker.lock').open('a+b') as stream:
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RunStoreError('workstation_busy') from exc
        yield


def check_budget(root, limits, elapsed, *, admission=False):
    if elapsed >= limits.get('max_wall_seconds', float('inf')):
        raise RunStoreError('wall_time_exhausted')
    free = shutil.disk_usage(root).free
    rss = None
    if free < limits.get('min_free_disk_gb', 0) * 1e9:
        raise RunStoreError('insufficient_disk')
    cap = limits.get('max_ram_gb')
    if cap is not None:
        if admission and psutil.virtual_memory().available < cap * 1e9:
            raise RunStoreError('insufficient_available_memory')
        owner = psutil.Process()
        rss = owner.memory_info().rss
        for child in owner.children(recursive=True):
            try:
                rss += child.memory_info().rss
            except psutil.NoSuchProcess:
                continue
        if rss > cap * 1e9:
            raise RunStoreError(f'memory_budget_exceeded: sampled_rss_bytes={rss}, limit_bytes={int(cap * 1e9)}')
    return rss, free


@contextmanager
def renewing(store, worker):
    stop = threading.Event()

    def refresh():
        while not stop.wait(5):
            try:
                store.heartbeat(worker)
            except RunStoreError:
                return

    thread = threading.Thread(target=refresh, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


class SolveGuard:
    def __init__(self, store, worker, grant, limits, tx_id):
        self.store, self.worker, self.grant = store, worker, grant
        self.limits, self.tx_id = limits, tx_id
        self.started = time.monotonic()
        self.journal = None
        self.peak_rss = self.min_free = None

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
            if not self.store.verify_spec_snapshot_integrity()['ok']:
                raise RunStoreError('invalid_spec_snapshot')
            rss, free = check_budget(self.store.run_dir, self.limits, time.monotonic() - self.started)
            if rss is not None:
                self.peak_rss = max(self.peak_rss or rss, rss)
            self.min_free = min(free, self.min_free) if self.min_free is not None else free
            if not self.worker:
                return
            job = self.store.get_kv('solve_job')
            if job.get('worker') != self.worker or job['lease_until'] <= time.time():
                raise RunStoreError('lost_worker_lease')
            if job['state'] == 'running':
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
