"""Read-only inspection of cell threads and phase fields in external Fluent CFF files."""
from __future__ import annotations

import re

import h5py
import numpy as np

from .cff_pair import _field_block, _scalar
from .connectivity import zone_table

_CELL_THREAD = re.compile(
    r'(?m)^\s*\(39\s+\((\d+)\s+(fluid|solid)\s+("[^"\r\n]+"|[^\s()"]+)\s+(\d+)\s*\)'
)
_AUX = ('SV_K', 'SV_D', 'SV_O', 'SV_NUT', 'SV_Y', 'SV_VOF')


def require_self_contained(file):
    """The two inventoried files must contain all data used by the inspection."""
    def check(_, obj):
        if isinstance(obj, h5py.Group):
            for name in obj:
                if not isinstance(obj.get(name, getlink=True), h5py.HardLink):
                    raise ValueError('indirect_cff_link')
        elif isinstance(obj, h5py.Dataset) and (obj.is_virtual or obj.external):
            raise ValueError('external_cff_storage')

    check('', file)
    file.visititems(check)


def region_contract(case, mesh, cells, phases):
    """IDs are unique within a phase. Phase 1 owns the complete mesh partition."""
    table = zone_table(mesh, 'cells', ('id', 'minId', 'maxId'))
    threads = {}
    for text in case['settings/Thread Variables'].asstr()[:]:
        for match in _CELL_THREAD.finditer(text):
            ident, kind, label, domain = match.groups()
            zone = label.strip('"')
            phase = 'phase-' + domain
            if (phase not in phases or zone not in table or table[zone]['id'] != int(ident)
                    or zone in threads.setdefault(phase, {})):
                raise ValueError('conflicting_cell_thread')
            threads[phase][zone] = kind
    primary = threads.get('phase-1', {})
    fluid = {k for k, v in primary.items() if v == 'fluid'}
    if not primary or primary.keys() != table.keys() or threads.keys() != set(phases):
        raise ValueError('incomplete_cell_thread_declarations')
    for phase, members in threads.items():
        if phase != 'phase-1' and (not fluid <= members.keys() or any(primary[k] != v for k, v in members.items())):
            raise ValueError('conflicting_cell_thread')
    spans = sorted((table[k]['minId'], table[k]['maxId']) for k in fluid)
    return dict(regions={k: dict(kind=v) for k, v in primary.items()},
                region_bindings={k: k for k in primary},
                physics=dict(energy='SV_T' in cells, turbulence=None)), spans


def _parts(group, count, spans, *, vector=False):
    """Require disjoint global IDs and complete coverage of every fluid region."""
    if not isinstance(group, h5py.Group) or not group:
        raise ValueError('invalid_phase_field')
    parts = []
    for ds in group.values():
        if not isinstance(ds, h5py.Dataset) or ds.dtype.kind != 'f' or ds.ndim != (2 if vector else 1):
            raise ValueError('invalid_phase_field_layout')
        if len(group) == 1 and not {'minId', 'maxId'}.intersection(ds.attrs) and len(ds) == count:
            lo, hi = 1, count
        else:
            lo, hi = (_scalar(ds.attrs[k]) for k in ('minId', 'maxId'))
        if not 1 <= lo <= hi <= count or len(ds) != hi-lo+1 or (vector and not ds.shape[1]):
            raise ValueError('invalid_phase_field_range')
        parts.append((lo, hi, ds))
    parts.sort(key=lambda p: p[0])
    if not parts or any(a[1] >= b[0] for a, b in zip(parts, parts[1:])):
        raise ValueError('overlapping_or_empty_phase_shards')
    if any(ds.shape[1:] != parts[0][2].shape[1:] for _, _, ds in parts):
        raise ValueError('phase_component_mismatch')
    for start, end in spans:
        if sum(max(0, min(hi, end) - max(lo, start) + 1) for lo, hi, _ in parts) != end - start + 1:
            raise ValueError('missing_fluid_cells:' + group.name)
    return parts


def _check_values(parts, field):
    for _, _, ds in parts:
        block = _field_block(ds)
        for start in range(0, len(ds), block):
            values = ds[start:start+block]
            if not np.isfinite(values).all():
                raise ValueError('nonfinite_phase_field:' + field)
            if field == 'SV_T' and np.any(values <= 0):
                raise ValueError('invalid_phase_temperature')
            if field in ('SV_VOF', 'SV_Y'):
                if np.any(values < -1e-8) or np.any(values > 1+1e-8):
                    raise ValueError('invalid_fraction_bounds:' + field)
                if field == 'SV_Y' and np.any(abs(values.sum(axis=1, dtype=np.float64) - 1) > 1e-6):
                    raise ValueError('invalid_species_sum')


def _check_phase_sum(columns, spans):
    """Align shards by cell ID, even if the partitions differ between phases."""
    for first, last in spans:
        for start in range(first, last + 1, 32768):
            stop = min(last + 1, start + 32768)
            total = np.zeros(stop - start, dtype=np.float64)
            for parts in columns:
                for lo, hi, ds in parts:
                    a, b = max(lo, start), min(hi+1, stop)
                    if a < b:
                        total[a-start:b-start] += ds[a-lo:b-lo]
            if np.any(abs(total - 1.) > 1e-6):
                raise ValueError('invalid_volume_fraction_sum')


def inspect_phase_fields(results, phases, spans, report):
    """Validate present auxiliary fields without claiming a material identity or a solve."""
    checked, fractions, missing = {}, [], []
    if report['region_counts']['solid'] and 'SV_T' not in report['fields']:
        missing.append('SV_T')
    for phase in phases:
        cells = results[phase]['cells']
        fields = list(report['fields']) if phase == 'phase-1' else []
        names = list(_AUX)
        if phase != 'phase-1':
            velocity = ['SV_U', 'SV_V'] + (['SV_W'] if report['dimension'] == 3 else [])
            if any(k in cells for k in velocity) and not all(k in cells for k in velocity):
                raise ValueError('incomplete_phase_velocity')
            names.extend(['SV_P', 'SV_T', *velocity])
        for name in names:
            if name not in cells:
                continue
            parts = _parts(cells[name], report['cell_count'], spans, vector=name == 'SV_Y')
            _check_values(parts, name)
            fields.append(name)
            if name == 'SV_VOF' and phase != 'phase-1':
                fractions.append(parts)
            if name == 'SV_Y':
                missing.append(phase + ':species_order')
        checked[phase] = fields
    if len(phases) > 1:
        if len(fractions) != len(phases)-1 or not spans:
            missing.append('phase_volume_fractions')
        else:
            _check_phase_sum(fractions, spans)
    report.update(phase_fields=checked, phase_count=len(phases), field_scope='external_cell_fields')
    if missing:
        report['unverified_fields'] = missing
