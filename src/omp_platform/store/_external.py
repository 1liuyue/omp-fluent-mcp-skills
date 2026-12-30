"""Local launch boundary. The slot indexes an attempt; only the Run ledger clears it."""
from __future__ import annotations

import json
import math
import os
import secrets
import socket
import sqlite3
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import psutil

from ..security import atomic_write_text
from ._coordination import check_directory, execution_fence, same_process, workstation_file, workstation_root
from ._schema import RunStoreError


_cold_reload = ContextVar("cold_reload", default=None)


@contextmanager
def cold_reload_scope(tx_id):
    """Name only the terminal transaction for an owned, post-exit verification launch."""
    token = _cold_reload.set(tx_id)
    try:
        yield
    finally:
        _cold_reload.reset(token)


_scope = ContextVar('external_scope', default=(None, None, None))


@contextmanager
def external_scope(slot, meter, *, recheck=None):
    """Bind the launch to its slot, accounting interval and short-lived input witnesses."""
    token = _scope.set((slot, meter, recheck))
    try:
        yield
    finally:
        _scope.reset(token)


def _boot_id():
    # Wall-clock boot-time estimates can jump with clock corrections. Only a
    # native per-boot identifier can resolve an orphan without a captured PID.
    if sys.platform == 'win32':
        import ctypes
        data = ctypes.create_string_buffer(32)
        # SystemBootEnvironmentInformation starts with the boot GUID.
        if ctypes.windll.ntdll.NtQuerySystemInformation(90, data, len(data), None) == 0:
            return data.raw[:16].hex()
    elif sys.platform.startswith('linux'):
        try:
            return Path('/proc/sys/kernel/random/boot_id').read_text(encoding='ascii').strip()
        except OSError:
            return None
    return None


def local_host():
    return dict(host=socket.gethostname(), boot=_boot_id())


def process_index(identities):
    """One birth per PID per observation; a repeated PID cannot stand for a missing one."""
    if not isinstance(identities, list) or not identities:
        return None
    index = {}
    for row in identities:
        if not isinstance(row, dict):
            return None
        pid, started = row.get('pid'), row.get('process_start')
        if (type(pid) is not int or not 0 < pid <= 0x7fffffff or pid in index
                or type(started) not in (int, float) or not 0 < started < math.inf):
            return None
        index[pid] = started
    return index


def _merge_tree(previous, observed):
    births = process_index(previous) if previous else {}
    current = process_index(observed)
    if births is None or not current or any(births.get(pid, birth) != birth for pid, birth in current.items()):
        raise RunStoreError('external_identity_conflict')
    births.update(current)
    return [dict(pid=pid, process_start=birth) for pid, birth in births.items()]


def process_observation(identity):
    """A missing process is different from an unreadable or reused PID. Never signal it."""
    try:
        pid, started = identity['pid'], identity['process_start']
        if (type(pid) is not int or not 0 < pid <= 0x7fffffff or type(started) not in (int, float)
                or not 0 < started < math.inf):
            return 'unknown'
        if sys.platform == 'win32':
            import _winapi
            # PID metadata can still be readable after process termination. Pin a
            # synchronize-only handle, check identity, then read its kernel signal.
            try:
                handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            except OSError as exc:
                if exc.winerror == 87 and not psutil.pid_exists(pid):  # ERROR_INVALID_PARAMETER
                    return 'exited'
                return 'unknown'
            try:
                if psutil.Process(pid).create_time() != started:
                    return 'unknown'
                signal = _winapi.WaitForSingleObject(handle, 0)
                if signal == _winapi.WAIT_OBJECT_0:
                    return 'exited'
                return 'alive' if signal == _winapi.WAIT_TIMEOUT else 'unknown'
            finally:
                _winapi.CloseHandle(handle)
        proc = psutil.Process(pid)
        if proc.create_time() != started:
            return 'unknown'
        return 'exited' if proc.status() == psutil.STATUS_ZOMBIE else 'alive'
    except psutil.NoSuchProcess:
        return 'unknown' if psutil.pid_exists(pid) else 'exited'
    except (KeyError, TypeError, ValueError, OverflowError, psutil.Error, OSError):
        return 'unknown'


def exit_observation(fact):
    """Read evidence, not an SDK's connected bit or a worker heartbeat."""
    if not isinstance(fact, dict) or fact.get('host') != socket.gethostname():
        return 'unknown', None
    boot = _boot_id()
    if boot and fact.get('boot') and fact['boot'] != boot:
        return 'exited', 'host_rebooted'
    identities = fact.get('processes')
    if not process_index(identities) or fact.get('incomplete'):
        return 'unknown', None
    states = {process_observation(entry) for entry in identities}
    if states == {'exited'}:
        return 'exited', 'observed_tree_gone'
    return ('unknown' if 'unknown' in states else 'alive'), None


def verify_observation(previous, fact):
    """Check the authoritative predecessor, not just a launcher's last in-memory sample."""
    if fact['state'] == 'starting':
        return
    if not previous or any(previous.get(k) != fact.get(k) for k in ('launch_id', 'host', 'boot')):
        raise RunStoreError('external_owner_changed')
    if previous.get('processes') or fact.get('processes'):
        current = process_index(fact.get('processes'))
        prior = process_index(previous['processes']) if previous.get('processes') else {}
        if not current or prior is None or not prior.items() <= current.items():
            raise RunStoreError('external_identity_conflict')
    if fact['state'] == 'exited':
        if fact.get('proof') == 'no_launch':
            if previous['state'] != 'starting' or fact.get('processes') or fact.get('incomplete'):
                raise RunStoreError('external_identity_conflict')
        elif exit_observation(fact) != ('exited', fact.get('proof')):
            raise RunStoreError('external_identity_conflict')


def slot_path(slot):
    return workstation_root() / f'omp-fluent-worker-slot-{slot}.meta.json'


def read_slot(path):
    with workstation_file(path) as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise RunStoreError('invalid_workstation_reservation')
    return data


def write_slot(path, data):
    atomic_write_text(path, json.dumps(data, allow_nan=False))


def retained(data):
    """Read-only. Do not free a detached reservation on a missing/corrupt ledger."""
    link = data.get('external')
    if not link:
        return False
    if not link.get('run_dir'):
        return exit_observation(link)[0] != 'exited'
    from .run_store import RunStore
    try:
        check_directory(Path(link['run_dir']))
        store = RunStore(link['run_dir'])
        with store.read_snapshot() as snapshot:
            return snapshot.external_reserved(link['task_id'], link['attempt_id'])
    except (OSError, sqlite3.Error, RunStoreError, KeyError, ValueError, TypeError):
        return True


def release_slot(path):
    data = read_slot(path)
    if retained(data):
        write_slot(path, dict(data, detached=True))
    else:
        path.unlink()


class _Exposure:
    """One launch (possibly one of several serial sessions in a metered interval)."""
    def __init__(self, slot, meter):
        if meter is not None and slot is None:
            raise RunStoreError('worker_reservation_required')
        self.slot = slot
        self.meter = meter
        self.fact = dict(local_host(), launch_id=secrets.token_hex(16), state='starting')

    def publish(self, *, recheck=None, **changes):
        fact = dict(self.fact, **changes)
        if changes.get('processes'):
            fact['processes'] = _merge_tree(self.fact.get('processes'), changes['processes'])
        elif self.fact.get('processes'):
            fact['processes'] = self.fact['processes']
        if self.meter is None:
            verify_observation(self.fact, fact)
        if self.slot is not None or self.meter is not None:
            with execution_fence():
                # Linearize launch *permission* with stop. Never wait for the SDK here;
                # later stop/expiry must not prevent recording an exit or uncertainty.
                if fact['state'] == 'starting':
                    if self.meter:
                        self.meter.verify_launch()
                    if recheck:
                        recheck()
                self._record(fact)
        self.fact = fact

    def _record(self, fact):
        if self.slot is not None:
            path = slot_path(self.slot)
            meta = read_slot(path)
            if meta['pid'] != os.getpid() or not same_process(meta) or meta.get('detached'):
                raise RunStoreError('workstation_owner_changed')
            last = meta.get('external')
            if last and last['launch_id'] != fact['launch_id']:
                raise RunStoreError('external_owner_changed')
            if fact['state'] != 'exited':
                # Persist the capacity index BEFORE permitting the RPC. A Python
                # crash after the ledger commit cannot expose an unclaimed slot.
                if self.meter:
                    item = self.meter.item
                    link = dict(run_dir=str(self.meter.root.run_dir), task_id=item.get('task_id'),
                                attempt_id=item['attempt_id'], launch_id=fact['launch_id'])
                else:
                    link = fact  # standalone probe: no Run and no task cost ledger
                write_slot(path, dict(meta, external=link))
        if self.meter:
            self.meter.record_external(fact)
        if self.slot is not None and fact['state'] == 'exited':
            meta.pop('external', None)
            write_slot(path, meta)

    def complete(self, proof):
        # A probe's private observation may arrive before process death. Preserve
        # those identities for later reconciliation, but never trust its verdict.
        if (not isinstance(proof, dict) or proof.get('boot') != self.fact['boot'] or
                proof.get('host') != self.fact['host'] or proof.get('incomplete')):
            self.publish(state='unverified')
            return False
        if not process_index(proof.get('processes')):
            self.publish(state='unverified')
            return False
        identities = _merge_tree(self.fact.get('processes'), proof['processes'])
        state, evidence = exit_observation(dict(proof, processes=identities))
        if state != 'exited':
            self.publish(state='unverified', processes=identities)
            return False
        self.publish(state='exited', processes=identities, proof=evidence)
        return True

    def not_launched(self):
        self.publish(state='exited', proof='no_launch')


def begin_exposure():
    slot, meter, recheck = _scope.get()
    attempt = _Exposure(slot, meter)
    attempt.publish(recheck=recheck)
    return attempt
