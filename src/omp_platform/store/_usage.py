"""Bounded resource claims on the root Run's existing event ledger.

Reservations are promises, not usage. Only outer execution intervals are timed;
checkpoints, samples, replay and a solver's internal reload never open an interval.
"""
from __future__ import annotations

import json
import math
import os
import secrets
import time

import psutil

from ..spec_identity import canonical_digest
from ._coordination import execution_fence, same_process
from ._external import exit_observation
from ._lineage import put, record, resolve_task, stop_receipt
from ._schema import RunStoreError
from ._usage_bound import bounded_entry, check_link, clock_witness, confirm_exit, conservative_wall, witnessed_tree


_COSTS = ('execution_seconds', 'core_seconds', 'wall_seconds', 'recoveries')


def _clock():
    return time.time(), time.perf_counter()


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate_budget(limits):
    if not isinstance(limits, dict):
        raise RunStoreError('invalid_task_budget')
    for name, value in limits.items():
        if name == 'include_postprocess' and type(value) is bool:
            continue
        if (name not in _COSTS or not _number(value) or name == 'recoveries' and type(value) is not int
                or name != 'recoveries' and not value):
            raise RunStoreError('invalid_task_budget')


def _journal(conn, binding):
    """Replay and validate the chain, including deletion of the last settlement."""
    head = conn.execute("SELECT value_json FROM run_kv WHERE key='task_usage_head'").fetchone()
    previous = binding['task_id']
    entries = {}
    try:
        for row in conn.execute("SELECT target,status,detail_json FROM events WHERE phase='execution' "
                                "AND action='resource' ORDER BY seq"):
            key, state, raw = row
            item = json.loads(raw)
            if (item['previous'] != previous or item['task_id'] != binding['task_id']
                    or item['attempt_id'] != key or item['state'] != state):
                raise RunStoreError('invalid_task_usage')
            check_link(entries.get(key), item)
            previous = canonical_digest(item)
            entries[key] = item
        if not head or json.loads(head[0]) != previous:
            raise RunStoreError('invalid_task_usage')
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise RunStoreError('invalid_task_usage') from exc
    return entries, previous


def _write(conn, previous, item):
    item = dict(item, previous=previous)
    record(conn, 'resource', item['attempt_id'], item['state'], item)
    digest = canonical_digest(item)
    put(conn, 'task_usage_head', digest)
    return digest


def _outstanding(row):
    # B3 explicitly recorded a failed disconnect, but not PIDs. A mere
    # unmeasured interval (lost samples, legacy ledger) is not that fact.
    external = row.get('external')
    if external is not None:
        return external['state'] != 'exited'
    return row['state'] == 'uncertain' and row.get('outcome') == 'session_exit_not_verified'


def _conflicts(binding, entries, current=None):
    for row in entries.values():
        if not _outstanding(row):
            continue
        if binding.get('point_id') and row.get('point_id') and binding['point_id'] != row['point_id']:
            continue
        if (current and current.item['attempt_id'] == row['attempt_id'] and row['state'] == 'running'
                and row.get('external', {}).get('state') == 'connected'
                and row['pid'] == os.getpid() and same_process(row)):
            continue
        yield row


def _raise_external(binding, row):
    reason = 'external_exit_unverified'
    if row['state'] == 'uncertain' and set(binding.get('budget', ())).intersection(_COSTS):
        reason += ':task_usage_unproven'
    raise RunStoreError(reason)


def _require_clear(binding, entries):
    row = next(_conflicts(binding, entries), None)
    if row:
        _raise_external(binding, row)


def _legacy_write(conn, row):
    put(conn, 'task_external_legacy', row)
    record(conn, 'task_external_legacy', row['attempt_id'], row['external']['state'], row)

def _wall(periods):
    end = total = 0.
    for start, stop in sorted(periods):
        total += max(0., stop - max(start, end))
        end = max(stop, end)
    return total


def _totals(rows, limits, *, unknown=False):
    seconds = cores = 0.
    reserved = dict.fromkeys(_COSTS, 0)
    periods, peaks, uncertain, bounded = [], [], [], []
    intervals = []
    recoveries = attempts = 0
    for row in rows:
        state = row['state']
        if state == 'recovery':
            recoveries += 1
            continue
        if state == 'cancelled':
            continue
        if state in ('reserved', 'running') and not same_process(row, require_exit=True):
            if state == 'reserved':
                # The owner is proven absent before recording permission to issue any RPC.
                continue
            state = 'uncertain'
        attempts += 1
        if 'bound_version' in row:
            bounded.append(row['attempt_id'])
            intervals.append(row)
            seconds += row['upper_bound_seconds']
            cores += row['upper_bound_seconds'] * row['cores']
        elif state == 'uncertain':
            uncertain.append(row['attempt_id'])
        elif state in ('reserved', 'running'):
            if row['seconds'] is None:
                reserved = dict.fromkeys(_COSTS)
            elif reserved['execution_seconds'] is not None:
                reserved['execution_seconds'] += row['seconds']
                reserved['core_seconds'] += row['seconds'] * row['cores']
                # Conservative until actual overlap can be measured.
                reserved['wall_seconds'] += row['seconds']
        elif state == 'settled':
            intervals.append(row)
            seconds += row['execution_seconds']
            cores += row['core_seconds']
            periods.append((row['start'], row['start'] + row['execution_seconds']))
            if row['peak_sampled_rss_bytes'] is not None:
                peaks.append(row['peak_sampled_rss_bytes'])
        else:
            raise RunStoreError('invalid_task_usage')
    wall = _wall(periods)
    if bounded:
        wall = max(wall, conservative_wall(intervals, _wall))
    debit = dict(execution_seconds=seconds, wall_seconds=wall, core_seconds=cores, recoveries=recoveries)
    if unknown or uncertain:
        debit = dict.fromkeys(debit)
    remaining = {k: max(0, limits[k] - debit[k] - reserved[k]) if k in limits and debit[k] is not None
                 and reserved[k] is not None else None for k in _COSTS}
    state = 'unproven' if unknown or uncertain else 'bounded' if bounded else 'measured'
    used = dict.fromkeys((*_COSTS, 'peak_sampled_rss_bytes'))
    if state == 'measured':
        used.update(debit, peak_sampled_rss_bytes=max(peaks, default=None))
    result = dict(state=state, limits=limits, used=used, reserved=reserved, remaining=remaining,
                  attempts=attempts, uncertain_attempts=uncertain + bounded)
    if bounded:
        result.update(budget_debit=debit, bounded_attempts=bounded)
    return result


def _summarize(binding, entries):
    if binding is None:
        return dict(_totals([], {}, unknown=True), state='legacy_unattributed', task_id=None)
    summary = _totals(entries.values(), binding['budget'], unknown=binding['historical_usage_unknown'])
    summary['task_id'] = binding['task_id']
    for scope in ('study', 'point'):
        key = scope + '_id'
        if binding.get(key):
            limit = binding[scope + '_core_seconds']
            summary[scope] = _totals((r for r in entries.values() if r[key] == binding[key]),
                                     {'core_seconds': limit} if limit is not None else {})
    return summary


def _allowance(summary, cores=1, seconds=None, flexible=False):
    allowance = seconds
    for kind in ('task', 'study', 'point'):
        account = summary if kind == 'task' else summary.get(kind)
        if not account:
            continue
        if account['state'] == 'unproven' and (set(account['limits']) & set(_COSTS)):
            raise RunStoreError(kind + '_usage_unproven')
        for metric in _COSTS[:3]:
            if metric not in account['limits']:
                continue
            available = account['remaining'][metric]
            if available is None:
                raise RunStoreError(kind + '_usage_unproven')
            if available <= 0:
                raise RunStoreError(kind + '_budget_exhausted')
            cap = available / cores if metric == 'core_seconds' else available
            if allowance is None or cap < allowance:
                if seconds is not None and (not flexible or account['reserved']['execution_seconds']):
                    raise RunStoreError('insufficient_' + kind + '_budget')
                allowance = cap
    return allowance


def _identity(store, binding):
    job = store.get_kv('solve_job') or {}
    instruction = store.get_kv('task_instruction') or {}
    grant = store.get_active_grant() or {}
    if instruction.get('grant_id') != grant.get('grant_id'):
        instruction = {}
    return dict(task_id=binding['task_id'], run_id=binding['run_id'], member_id=binding['member_id'],
                study_id=binding['study_id'], point_id=binding['point_id'], instruction_id=instruction.get('instruction_id'),
                grant_id=grant.get('grant_id'), job_id=job.get('job_id'), worker=job.get('worker'),
                generation=job.get('generation'),
                pid=os.getpid(), process_start=psutil.Process().create_time())


class ExecutionMeter:
    """Process-bound reservation. Start is the last durable authorization before an external call."""
    def __init__(self, store, root, binding, item):
        self.store, self.root, self.binding = store, root, binding
        self.item = item
        self.seconds = item['seconds']
        self.peak = None
        self.started = None
        self.receipt = None

    def sample(self, rss=None):
        if rss is not None and _number(rss):
            self.peak = max(rss, self.peak or 0)

    def check(self):
        if self.started is None or self.receipt is not None:
            raise RunStoreError('execution_interval_closed')
        if self.binding and self.item['operation'] == 'connection':
            self.store.require_task_not_stopped(self.store.verify_spec_snapshot_integrity())
            if not _identity(self.store, self.binding).items() <= self.item.items():
                raise RunStoreError('execution_interval_changed')
        elapsed = _clock()[1] - self.started
        if not _number(elapsed):
            raise RunStoreError('invalid_resource_clock')
        if self.seconds is not None and elapsed >= self.seconds:
            raise RunStoreError('task_budget_exhausted')

    @property
    def external_pending(self):
        return _outstanding(self.item)

    def verify_launch(self):
        """Under the launch fence, before publishing the slot or issuing an RPC."""
        self.check()
        anchor = self.store.verify_spec_snapshot_integrity()
        if not anchor['ok']:
            raise RunStoreError('invalid_spec_snapshot')
        self.store.require_task_not_stopped(anchor)
        if (self.store.get_recovery_state() or {}).get('halted'):
            raise RunStoreError('recovery_halted')
        if self.item['operation'] != 'mesh' and (pending := self.store.has_unresolved_transactions()):
            from ._external import _cold_reload
            from ._transactions import _owner
            tx_id = _cold_reload.get()
            worker = self.item.get('worker')
            prior = self.item.get('external') or {}
            if (not tx_id or not worker or self.item['operation'] not in ('solve', 'retry', 'resume')
                    or prior.get('state') != 'exited' or not prior.get('proof')
                    or len(pending) != 1 or pending[0]['tx_id'] != tx_id or pending[0]['status'] != 'pending'):
                raise RunStoreError('unresolved_transaction')
            job = self.store.verify_execution_owner(worker, running=True)
            tx = next(row for row in self.store.list_transactions() if row['tx_id'] == tx_id)
            if (tx['layer'] != 'solve' or tx['status'] != 'pending'
                    or tx['idempotency_key'] != job['job_id'] or tx['preview_sha256'] != job['preview_sha256']
                    or json.loads(tx['request_json']).get('patch') != {'solve_spec': True}
                    or self.store.get_kv('task_tx:' + tx_id) != _owner(job)):
                raise RunStoreError('unresolved_transaction')
        if not self.binding or self.binding['legacy_runs']:
            # These peers do not share our root journal. A conflicting session
            # could have started after the budget reservation was granted.
            self.store.require_external_clear()
        if self.binding and not _identity(self.store, self.binding).items() <= self.item.items():
            raise RunStoreError('resource_owner_changed')
        if self.item['operation'] in ('solve', 'retry', 'resume') and self.item.get('worker'):
            self.store.verify_execution_owner(self.item['worker'], running=True)

    def record_external(self, fact):
        """Called under the workstation fence. A replacement session gets a new launch ID."""
        from ._external import verify_observation
        if self.receipt is not None or self.started is None:
            raise RunStoreError('execution_interval_closed')
        with self.root._connect(write=True) as conn:
            if self.binding:
                entries, head = _journal(conn, self.binding)
                current = entries[self.item['attempt_id']]
                if current['state'] != 'running' or current['pid'] != os.getpid() or not same_process(current):
                    raise RunStoreError('external_owner_changed')
            else:
                current = self.root._read_view(conn).get_kv('task_external_legacy') or {}
                entries = {current['attempt_id']: current} if current else {}
            if fact['state'] == 'starting':
                _require_clear(self.binding or {}, entries)
            elif (current.get('external', {}).get('launch_id') != fact['launch_id'] or
                  not _outstanding(current) or current['attempt_id'] != self.item['attempt_id']):
                raise RunStoreError('external_owner_changed')
            verify_observation(current.get('external'), fact)
            if self.binding:
                _write(conn, head, dict(current, external=fact, live_identities=witnessed_tree(current, fact)))
            else:
                # New local launch on a pre-lineage frozen Run. No retroactive task or usage.
                _legacy_write(conn, dict(self.item, external=fact, pid=os.getpid(), run_id=self.store.run_dir.name,
                                         process_start=psutil.Process().create_time(), state='running'))
        self.item['external'] = fact

    def _record(self, state, **detail):
        if not self.binding:
            return
        with self.root._connect(write=True) as conn:
            entries, head = _journal(conn, self.binding)
            existing = entries[self.item['attempt_id']]
            if (existing['state'] != ('reserved' if self.started is None else 'running')
                    or existing['pid'] != os.getpid() or not same_process(existing)):
                raise RunStoreError('resource_owner_changed')
            if state == 'running':
                # A different, non-preemptible RPC may have overrun or become
                # unaccountable after reservation. Exclude only our own claim.
                del entries[self.item['attempt_id']]
                _allowance(_summarize(self.binding, entries), existing['cores'], existing['seconds'])
                _require_clear(self.binding, entries)
            _write(conn, head, dict(existing, state=state, **detail))

    @execution_fence()
    def start(self):
        if self.receipt is not None or self.started is not None:
            raise RunStoreError('execution_interval_closed')
        try:
            if not self.binding or self.binding['legacy_runs']:
                self.store.require_external_clear()
            self.store.require_task_not_stopped(self.store.verify_spec_snapshot_integrity())
            if self.binding and not _identity(self.store, self.binding).items() <= self.item.items():
                raise RunStoreError('resource_owner_changed')
            stamp = clock_witness()
            wall, tick = _clock()
            if not _number(wall) or not _number(tick):
                raise RunStoreError('invalid_resource_clock')
            self._record('running', start=wall, start_clock=stamp,
                         snapshot_sha256=(self.binding or {}).get('snapshot_sha256'))
        except (RunStoreError, OSError, ValueError):
            self._record('cancelled', reason='preflight_failed')
            raise
        self.started = tick
        return self

    @execution_fence()
    def finish(self, outcome, *, peak=None, verified_end=True):
        if self.receipt is not None:
            if self.receipt['outcome'] != outcome:
                raise RunStoreError('settlement_conflict')
            return self.receipt
        if self.started is None:
            raise RunStoreError('execution_not_started')
        self.sample(peak)
        elapsed = _clock()[1] - self.started
        if not _number(elapsed) or not _number(elapsed * self.item['cores']):
            self._record('uncertain', reason='invalid_resource_clock')
            raise RunStoreError('invalid_resource_clock')
        values = dict(execution_seconds=elapsed, core_seconds=self.item['cores'] * elapsed,
                      outcome=outcome, peak_sampled_rss_bytes=self.peak)
        if not verified_end and 'external' not in self.item:
            values['external'] = dict(state='unverified')
        proven = verified_end and not self.external_pending
        self._record('settled' if proven else 'uncertain', finish_clock=clock_witness(), **values)
        self.receipt = dict(values, task_id=self.item.get('task_id'), attempt_id=self.item['attempt_id'])
        return self.receipt

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, traceback):
        if self.receipt is None:
            self.finish('failed' if exc_type else 'completed')


class _UsageMixin:
    def _external_attempts(self, binding):
        with self.read_snapshot() as snapshot, snapshot._connect() as conn:
            if binding:
                return _journal(conn, binding)[0]
            row = snapshot.get_kv('task_external_legacy')
            return {row['attempt_id']: row} if row else {}

    def _local_holds(self, binding, current):
        return _conflicts(binding or {}, self._external_attempts(binding), current)

    def _external_conflicts(self, binding, root, current=None):
        yield from root._local_holds(binding, current)
        if (binding and not binding['legacy_runs']) or self.run_dir.parent.name != 'runs':
            return
        anchor = self.verify_spec_snapshot_integrity()
        def relevant(conn):
            return conn.execute("SELECT 1 FROM run_kv WHERE key IN ('task_external_legacy','task_usage_head')").fetchone()
        for other in self._matching_task_ledgers(anchor, relevant):
            yield from other._local_holds(other.get_kv('task_lineage'), current)

    def solve_cleanup_error(self, job):
        """Read the final Worker's receipts, not another point's or a later native check's."""
        root, binding = resolve_task(self)
        for row in root._external_attempts(binding).values():
            if (row.get('member_id') != (binding or {}).get('member_id') or
                    row.get('operation') not in ('solve', 'retry', 'resume') or
                    row.get('job_id', job['job_id']) != job['job_id'] or
                    row.get('generation', job.get('generation')) != job.get('generation')):
                continue
            if _outstanding(row):
                return 'session_exit_not_verified'
            if row.get('reason') == 'invalid_resource_clock':
                return 'resource_settlement_unverified'
        return None

    def external_holds(self):
        root, binding = resolve_task(self)
        return [dict(attempt_id=row['attempt_id'], run_id=row['run_id'], operation=row['operation'],
                     state=row.get('external', {}).get('state', 'unverified'))
                for row in self._external_conflicts(binding, root)]

    def has_live_external_process(self) -> bool:
        """Return True if any outstanding external attempt has a provably alive OS process."""
        root, binding = resolve_task(self)
        for row in self._external_conflicts(binding, root):
            fact = row.get('external')
            if fact and exit_observation(fact)[0] == 'alive':
                return True
        return False

    def require_external_clear(self, *, continuing=False):
        root, binding = resolve_task(self)
        conflict = next(self._external_conflicts(binding, root, self.execution_meter if continuing else None), None)
        if conflict:
            _raise_external(binding or {}, conflict)

    def external_reserved(self, task_id, attempt_id):
        """Consulted by the workstation index; never repair a missing ledger from that index."""
        from ._lineage import _birth
        origin = _birth(self)
        if task_id != (origin or {}).get('task_id'):
            raise RunStoreError('task_identity_conflict')
        row = self._external_attempts(origin).get(attempt_id)
        return row is None or _outstanding(row)

    @execution_fence()
    def reconcile_execution(self, attempt_id):
        """Verify OS evidence only; neither settle unknown elapsed time nor alter Saga or Grant."""
        from ._external import exit_observation, process_observation
        root, binding = resolve_task(self)
        with root._connect(write=True) as conn:
            if binding:
                attempts, head = _journal(conn, binding)
                row = attempts.get(attempt_id)
            else:
                row = root._read_view(conn).get_kv('task_external_legacy')
            if (not row or row['attempt_id'] != attempt_id or row.get('member_id') != (binding or {}).get('member_id')):
                raise RunStoreError('unknown_execution_attempt')
            fact = row.get('external') or {}
            duplicate = fact.get('state') == 'exited'
            if not duplicate:
                state, proof = exit_observation(fact)
                if not proof:
                    raise RunStoreError('external_process_alive' if state == 'alive' else 'external_identity_unverified')
                if (row['state'] == 'running' and (binding or fact.get('state') != 'unverified')
                        and proof != 'host_rebooted' and process_observation(row) != 'exited'):
                    raise RunStoreError('execution_owner_not_released')
                fact = dict(fact, state='exited', proof=proof)
                updated = dict(row, state='uncertain', external=fact, reason='end_time_unverified')
                if binding:
                    if (proof == 'observed_tree_gone' and row.get('start_clock')
                            and row.get('reason') != 'invalid_resource_clock'):
                        updated['exit_clock'] = clock_witness()
                    _write(conn, head, updated)
                else:
                    _legacy_write(conn, updated)
            usage = 'settled' if row['state'] == 'settled' else 'unproven'
            return dict(status='ok', attempt_id=attempt_id, exit_proof=fact['proof'], duplicate=duplicate,
                        usage='bounded' if 'bound_version' in row else usage)

    def settle_usage(self, attempt_id, *, operator='local-meter'):
        """Record a proven upper-bound usage debit after OS exit verification."""
        if self._reader is not None:
            raise RunStoreError('read_only_snapshot')
        with execution_fence():
            root, binding = resolve_task(self)
            if not binding:
                raise RunStoreError('usage_identity_unverified')
            anchor = self.verify_spec_snapshot_integrity()
            if (not anchor['ok'] or not anchor.get('anchored')
                    or binding['snapshot_sha256'] != anchor['snapshot_file_sha256']):
                raise RunStoreError('invalid_spec_snapshot')
            if self.has_unresolved_transactions():
                raise RunStoreError('unresolved_transaction')
            with root._connect(write=True) as conn:
                if root._read_view(conn).has_unresolved_transactions():
                    raise RunStoreError('unresolved_transaction')
                attempts, head = _journal(conn, binding)
                row = attempts.get(attempt_id)
                if not row or any(row[k] != binding[k] for k in
                                  ('task_id', 'member_id', 'run_id', 'study_id', 'point_id')):
                    raise RunStoreError('unknown_execution_attempt')
                duplicate = 'bound_version' in row
                if not duplicate:
                    row = bounded_entry(row, clock_witness(), 'autonomous', head)
                    if row['snapshot_sha256'] != binding['snapshot_sha256']:
                        raise RunStoreError('invalid_spec_snapshot')
                    confirm_exit(row)
                    _write(conn, head, row)
                return dict(status='ok', usage='bounded', duplicate=duplicate, attempt_id=attempt_id,
                            task_id=row['task_id'], member_id=row['member_id'], run_id=row['run_id'],
                            source_sha256=row['source_sha256'], upper_bound_seconds=row['upper_bound_seconds'],
                            upper_bound_core_seconds=row['upper_bound_seconds'] * row['cores'],
                            verification_method=row['verification_method'])

    def check_execution_start(self):
        self.require_external_clear()
        return self.check_execution_budget()

    def task_usage(self):
        root, binding = resolve_task(self)
        if not binding:
            return _summarize(None, {})
        with root.read_snapshot() as snapshot, snapshot._connect() as conn:
            entries, _ = _journal(conn, binding)
        return _summarize(binding, entries)

    def check_execution_budget(self):
        report = self.task_usage()
        _allowance(report)
        return report

    @execution_fence()
    def reserve_execution(self, operation, cores, seconds, *, flexible=False):
        if (type(cores) is not int or cores < 1 or seconds is not None and
                (not _number(seconds) or not seconds or not _number(seconds * cores))):
            raise RunStoreError('invalid_resource_request')
        root, binding = resolve_task(self)
        item = dict(operation=operation, attempt_id=secrets.token_hex(16), cores=cores,
                    seconds=seconds, state='reserved')
        if not binding or binding['legacy_runs']:
            self.require_external_clear()
        if binding:
            if stop := stop_receipt(root, binding):
                raise RunStoreError(stop['scope'] + '_stopped')
            owner = _identity(self, binding)
            item.update(owner)
            with root._connect(write=True) as conn:
                entries, head = _journal(conn, binding)
                for row in entries.values():
                    if row['state'] in ('reserved', 'running') and not same_process(row, require_exit=True):
                        row.update(state='cancelled' if row['state'] == 'reserved' else 'uncertain', reason='owner_exited')
                        head = _write(conn, head, row)
                _require_clear(binding, entries)
                item['seconds'] = _allowance(_summarize(binding, entries), cores, seconds, flexible)
                _write(conn, head, item)
        return ExecutionMeter(self, root, binding, item)

    @execution_fence()
    def record_recovery_attempt(self, transaction, number):
        root, binding = resolve_task(self)
        if not binding:
            return
        if stop := stop_receipt(root, binding):
            raise RunStoreError(stop['scope'] + '_stopped')
        key = canonical_digest([binding['member_id'], transaction, number])
        owner = _identity(self, binding)
        with root._connect(write=True) as conn:
            entries, head = _journal(conn, binding)
            if key in entries:
                return
            budget = _summarize(binding, entries)
            if 'recoveries' in binding['budget'] and not budget['remaining']['recoveries']:
                raise RunStoreError('task_recovery_budget_exhausted')
            _write(conn, head, dict(owner, state='recovery', attempt_id=key, tx_id=transaction, attempt=number))
