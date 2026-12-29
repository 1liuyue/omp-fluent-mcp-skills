"""Conservative debits, not reconstructions of missing process exit times."""
from __future__ import annotations

import math
import os
import sys
import time

from ..spec_identity import canonical_digest
from ._external import exit_observation, local_host, process_index, process_observation
from ._schema import RunStoreError

_NS = 1_000_000_000


def clock_witness():
    """Sample a system-wide suspend-inclusive difference clock. No UTC fallback."""
    try:
        domain = local_host()
        if not domain['boot'] or not domain['host']:
            return None
        if sys.platform == 'win32':
            info = time.get_clock_info('perf_counter')
            if not info.monotonic or info.adjustable or info.implementation != 'QueryPerformanceCounter()':
                return None
            source, resolution = 'qpc', info.resolution
            ticks = time.perf_counter_ns()
        elif sys.platform.startswith('linux') and hasattr(time, 'CLOCK_BOOTTIME'):
            # BOOTTIME can be virtualized by Linux time namespaces.
            source = 'boottime:' + os.readlink('/proc/self/ns/time')
            resolution = time.clock_getres(time.CLOCK_BOOTTIME)
            ticks = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        else:
            return None
        return dict(domain, source=source, ns=ticks, utc_ns=time.time_ns(),
                    quantum_ns=max(1, math.ceil(resolution * _NS)))
    except (OSError, ValueError, OverflowError):
        return None


def _domain(stamp):
    if (not isinstance(stamp, dict) or any(type(stamp.get(k)) is not int or stamp[k] <= 0
                                           for k in ('ns', 'utc_ns', 'quantum_ns'))
            or any(not isinstance(stamp.get(k), str) or not stamp[k] for k in ('host', 'boot', 'source'))
            or not (stamp['source'] == 'qpc' or stamp['source'].startswith('boottime:time:['))):
        raise RunStoreError('usage_clock_domain')
    return stamp['host'], stamp['boot'], stamp['source'], stamp['quantum_ns']


def _interval(start, end):
    if _domain(start) != _domain(end):
        raise RunStoreError('usage_clock_domain')
    delta = end['ns'] - start['ns']
    wall = end['utc_ns'] - start['utc_ns']
    # UTC can veto an inconsistent pair but can never shorten the debit. Allow
    # 1 s timestamp skew plus 1 ms/s clock slew; duration uses only boot ticks.
    if delta <= 0 or wall < 0 or abs(wall - delta) > _NS + delta // 1000:
        raise RunStoreError('usage_clock_discontinuity')
    return start['ns'] - start['quantum_ns'], end['ns'] + end['quantum_ns']


def witnessed_tree(row, fact):
    """Pin live PID + creation time before disappearance. A missing PID alone is not a birth."""
    prior = row.get('external')
    seen = row.get('live_identities', [])
    if seen is None or fact.get('incomplete'):
        return None
    if fact['state'] == 'starting':
        if prior and prior.get('proof') != 'no_launch' and not _complete(prior, seen):
            return None
        return []
    seen = list(seen)
    for identity in fact.get('processes') or ():
        if identity not in seen:
            if process_observation(identity) != 'alive' or identity['pid'] == row['pid']:
                return None
            seen.append(identity)
    return seen


def _complete(fact, seen):
    processes = process_index(fact.get('processes'))
    return (fact.get('proof') == 'observed_tree_gone' and fact.get('state') == 'exited'
            and not fact.get('incomplete') and bool(processes) and processes == process_index(seen))


def bounded_entry(row, checked, method, previous):
    """Pure derivation, repeated on ledger replay without consulting today's OS."""
    fact = row.get('external') or {}
    if (row['state'] != 'uncertain' or row.get('reason') != 'end_time_unverified'
            or fact.get('state') != 'exited' or fact.get('proof') != 'observed_tree_gone'):
        raise RunStoreError('usage_exit_unverified')
    start, end = row.get('start_clock'), row.get('exit_clock')
    if not start:
        raise RunStoreError('usage_start_clock_missing')
    if not end:
        raise RunStoreError('usage_exit_clock_missing')
    left, right = _interval(start, end)
    _interval(end, checked)
    if (fact.get('host'), fact.get('boot')) != (start['host'], start['boot']):
        raise RunStoreError('usage_clock_domain')
    if (not fact.get('launch_id') or not _complete(fact, row.get('live_identities'))
            or type(row['cores']) is not int or row['cores'] < 1 or left < 0):
        raise RunStoreError('usage_process_identity_unverified')
    # Round both ends outwards. Neither a reservation nor the already measured
    # wrapper can cap the time between last RPC and the later OS observation.
    first, last = left // _NS, (right + _NS - 1) // _NS
    amount = last - first
    if ('execution_seconds' in row and not 0 <= row['execution_seconds'] <= (right - left) / _NS
            or abs(start['utc_ns'] / _NS - row['start']) > 1):
        raise RunStoreError('usage_clock_discontinuity')
    # Keep the original resource state. Older clients must see an uncertain
    # attempt, not an unfamiliar state that they might silently charge as zero.
    return dict(row, previous=previous, source_sha256=canonical_digest(row), bound_version=1,
                upper_bound_seconds=amount, first_second=first, checked_clock=checked, verification_method=method)


def check_link(prior, item):
    """Both clock endpoints must first appear at their respective causal boundaries."""
    if prior and 'bound_version' in prior:
        raise RunStoreError('invalid_task_usage')
    if 'bound_version' in item or 'upper_bound_seconds' in item:
        if not prior:
            raise RunStoreError('invalid_task_usage')
        expected = bounded_entry(prior, item['checked_clock'], item['verification_method'], item['previous'])
        if canonical_digest(expected) != canonical_digest(item):
            raise RunStoreError('invalid_task_usage')
        return
    if 'start_clock' not in item and not (prior and 'start_clock' in prior):
        return  # Original journal. No retrospective witness.
    if not prior or any(item[k] != prior[k] for k in (
            'member_id', 'run_id', 'point_id', 'study_id', 'operation', 'cores', 'seconds',
            'pid', 'process_start', 'instruction_id', 'grant_id', 'job_id', 'generation', 'worker')):
        raise RunStoreError('invalid_task_usage')
    if prior['state'] == 'reserved':
        if item['state'] != 'running' or 'external' in item:
            raise RunStoreError('invalid_task_usage')
    elif any(item[k] != prior[k] for k in ('start', 'start_clock', 'snapshot_sha256')):
        raise RunStoreError('invalid_task_usage')
    if 'exit_clock' in item:
        if ('exit_clock' in prior or item['state'] != 'uncertain'
                or prior['external']['state'] == 'exited' or prior.get('reason') == 'invalid_resource_clock'
                or item['external'] != dict(prior['external'], state='exited', proof='observed_tree_gone')
                or prior.get('live_identities') != item.get('live_identities')):
            raise RunStoreError('invalid_task_usage')


def confirm_exit(row):
    """Recheck the complete observed tree at the debit boundary, not at historical replay."""
    if exit_observation(row['external']) != ('exited', 'observed_tree_gone'):
        raise RunStoreError('usage_process_identity_unverified')
    # A finished wrapper may remain alive. A lost owner cannot still be running.
    owner = process_observation(row)
    if owner == 'unknown' or (owner == 'alive' and 'execution_seconds' not in row):
        raise RunStoreError('execution_owner_not_released')


def conservative_wall(rows, union):
    """Union only comparable periods. Older, incomparable measurements are additive."""
    groups = {}
    separate = 0.
    for row in rows:
        if 'bound_version' in row:
            start = row['first_second']
            end = start + row['upper_bound_seconds']
        elif row['state'] == 'settled':
            try:
                left, right = _interval(row.get('start_clock'), row.get('finish_clock'))
            except RunStoreError:
                separate += row['execution_seconds']
                continue
            if right - left < row['execution_seconds'] * _NS:
                separate += row['execution_seconds']
                continue
            start, end = left / _NS, right / _NS
        else:
            continue
        groups.setdefault(_domain(row['start_clock']), []).append((start, end))
    return separate + sum(union(group) for group in groups.values())
