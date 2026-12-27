"""Read-only per-cell safety diagnostics for a short VOF probe."""
from __future__ import annotations

import math

import h5py
import numpy as np

from .cff_pair import cell_shards, read_cell_field
from .vof_readback import _phase_field


def _mixture_field(dat, count, key):
    group = dat['results/1/phase-1/cells/' + key]
    cell_shards(group, count)
    x = read_cell_field(group)
    if x.shape != (count,) or not np.isfinite(x).all():
        raise ValueError('vof_guard_invalid_field:' + key)
    return x


def velocity_magnitude(dat, count):
    u, v, w = (_mixture_field(dat, count, key) for key in ('SV_U', 'SV_V', 'SV_W'))
    speed = np.hypot(np.hypot(u, v), w)
    if not np.isfinite(speed).all():
        raise ValueError('vof_guard_invalid_solution')
    return speed


def flow_fields(data, count, groups, *, compare=None, wall_monitor=None):
    if len(groups) != 2 or len(set(groups)) != 2:
        raise ValueError('vof_guard_phase_groups')
    with h5py.File(data, 'r') as dat:
        pressure = _mixture_field(dat, count, 'SV_P')
        speed = velocity_magnitude(dat, count)
        phases = [_phase_field(dat, group, count) for group in groups]
        extra = {}
        if wall_monitor is not None:
            extra['wall_layers'] = wall_monitor(dat, speed, pressure, dict(zip(groups, phases, strict=True)))
    closure = float(np.abs(phases[0] + phases[1] - 1.).max())
    if closure > 1.e-7:
        raise ValueError('vof_guard_invalid_solution')
    if compare is not None:
        with h5py.File(compare, 'r') as previous:
            for group, phase in zip(groups, phases, strict=True):
                if not np.allclose(phase, _phase_field(previous, group, count), rtol=0, atol=1.e-7):
                    raise ValueError('vof_static_fraction_changed')
    peak = int(speed.argmax())
    return pressure, dict(**extra, cells=count, peak_speed_m_s=float(speed[peak]), max_abs_closure_error=closure,
                          peak_cff_cell_id=peak + 1, pressure_at_peak_pa=float(pressure[peak]),
                          fractions_at_peak_by_group={k: float(v[peak]) for k, v in zip(groups, phases, strict=True)},
                          pressure_range_pa=[float(pressure.min()), float(pressure.max())])


def stopping_reasons(cfg, continuity, peak_speed, drift):
    limits = cfg['instability_guard']
    if set(drift) != {cfg['primary'], cfg['secondary']} or not continuity or any(
            type(x) not in (float, int) or not math.isfinite(x)
            for x in (*continuity, peak_speed, *drift.values())) or min(*continuity, peak_speed) < 0:
        raise ValueError('vof_guard_incomplete_sample')
    reasons = []
    if peak_speed >= limits['max_speed_m_s']:
        reasons.append('speed_limit')
    for phase, change in sorted(drift.items()):
        if abs(change) > cfg['phase_volume_rel_tol']:
            reasons.append('inventory_drift:' + phase)
    n = limits['growth_steps']
    tail = continuity[-(n + 1):]
    if (len(tail) == n + 1 and all(a < b for a, b in zip(tail, tail[1:]))
            and tail[-1] >= limits['continuity_factor'] * continuity[0]):
        reasons.append('continuity_growth')
    return reasons


def validate_progress(spec, progress, count, budget):
    """Replay decisions before accepting even a shortened diagnostic receipt."""
    cfg = spec['vof']
    if not cfg.get('instability_guard'):
        return count == budget
    rows = progress['rows']
    history = progress['samples']
    if type(count) is not int or not 1 <= count <= budget or len(rows) != count or len(history) != count:
        return False
    continuity = []
    for i, (row, state) in enumerate(zip(rows, history, strict=True), 1):
        bounds = state['pressure_range_pa']
        if (row['iter'] != i or state['iteration'] != i or state['cells'] != spec['source']['cell_count']
                or len(bounds) != 2 or not all(math.isfinite(v) for v in bounds) or bounds[0] > bounds[1]
                or not 0 <= state['max_abs_closure_error'] <= 1.e-7
                or row['values'].keys() != spec['solution']['residual_criteria'].keys()
                or any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in row['values'].values())):
            return False
        continuity.append(row['values']['continuity'])
        reasons = stopping_reasons(cfg, continuity, state['peak_speed_m_s'], state['relative_volume_change'])
        if reasons != state['reasons'] or (i < count and reasons):
            return False
    if reasons:
        return progress['stop'] == 'instability_guard'
    return (count == budget and progress['stop'] == 'iteration_limit') or progress['stop'] == 'converged'
