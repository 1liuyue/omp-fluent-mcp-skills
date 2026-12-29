"""One capacity view for admission and slot acquisition, including pre-account slots.

The index is a conservative claim, not exit evidence. Only an actual acquisition
may pin an observed legacy claim; status queries never create or retire anything.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import re

import psutil

from ..store import RunStoreError, _coordination as coord
from ..store._external import read_slot, retained, write_slot


_META = re.compile(r'omp-fluent-worker-slot-(\d+)\.meta\.json')
_LOCK = re.compile(r'omp-fluent-worker(?:-slot-(\d+))?\.lock')


def _entries(directory):
    try:
        coord.check_directory(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                name = os.path.normcase(entry.name)
                if _META.fullmatch(name) or _LOCK.fullmatch(name):
                    yield Path(entry.path)
    except FileNotFoundError:
        return


def _active(path, data, exclude_pid=None):
    pid, slot = data['pid'], data['slot_id']
    cores, ram = data['reserved_cores'], data['reserved_ram_gb']
    limit = data.get('max_slots', 1)  # Older leases did not declare capacity for coexistence.
    if (type(slot) is not int or slot < 0 or os.path.normcase(path.name) != f'omp-fluent-worker-slot-{slot}.meta.json'
            or type(pid) is not int or pid <= 0 or type(cores) is not int or cores < 0
            or type(ram) not in (int, float) or not 0 <= ram < math.inf or type(limit) is not int or limit < 1
            or type(data.get('detached', False)) is not bool
            or ('external' in data or data.get('detached')) and
                (not isinstance(data.get('external'), dict) or not data['external'])):
        raise ValueError('invalid workstation lease')
    # The v1 PID-only form can reserve capacity, never authorize process control.
    if not data.get('detached') and pid != exclude_pid:
        if coord.same_process(data, require_exit=True) if 'process_start' in data else psutil.pid_exists(pid):
            return True
    return retained(data)


def _legacy(root, *, acquire):
    """Carry observed occupancy across scratch cleanup and changes of client TEMP.

    Mixed-version writers are not supported. A busy old lock without any metadata
    must also block: a pre-upgrade worker could be between launch and observation.
    """
    index = root / 'inherited.json'
    try:
        previous = read_slot(index)
    except FileNotFoundError:
        previous = {}
    paths = {Path(path) for path in previous}
    _, old = coord._account_paths()
    for directory in set(old) | {p.parent for p in paths}:
        if directory != root:
            paths.update(_entries(directory))
    pins = {}
    for path in paths:
        name = os.path.normcase(path.name)
        key = str(path)
        if _LOCK.fullmatch(name):
            # Probe an existing handle without creating files or writing pins
            # during an advisory read. A released lock must not deadlock admission.
            with coord.workstation_file(path, lock=True) as stream:
                if not coord.try_lock(stream):
                    pins[key] = None
            continue
        if not _META.fullmatch(name):
            raise ValueError('unknown legacy claim')
        prior = previous.get(key)
        if prior is not None and _active(path, prior):
            pins[key] = prior
        try:
            data = read_slot(path)
        except FileNotFoundError:
            continue  # A missing file cannot discharge the pinned claim above.
        if _active(path, data):
            if key in pins and data != prior:
                raise RunStoreError('legacy_workstation_conflict')
            pins[key] = data
    if acquire and pins != previous:
        write_slot(index, pins)
    if None in pins.values():
        raise RunStoreError('legacy_workstation_busy')
    return pins.values()


def reservations(*, acquire=False, exclude_pid=None):
    root = coord.workstation_root()
    try:
        claims = list(_legacy(root, acquire=acquire))
        locks = []
        for path in _entries(root):
            if match := _LOCK.fullmatch(os.path.normcase(path.name)):
                if acquire:
                    locks.append((path, int(match[1] or 0)))
                continue
            try:
                row = read_slot(path)
            except FileNotFoundError:
                if acquire:
                    raise
                continue  # Concurrent release during an advisory read.
            if _active(path, row, exclude_pid):
                claims.append(row)
        if locks:
            occupied = {row['slot_id'] for row in claims}
            for path, slot_id in locks:
                if slot_id not in occupied:
                    with coord.workstation_file(path, lock=True) as stream:
                        if not coord.try_lock(stream):
                            raise RunStoreError('workstation_busy')
        return claims
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
        raise RunStoreError('invalid_workstation_reservation') from exc


def totals(claims):
    return {key: sum(row[key] for row in claims) for key in ('reserved_ram_gb', 'reserved_cores')}
