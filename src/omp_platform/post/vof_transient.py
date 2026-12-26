"""Offline audit of backward-Euler VOF samples from the Wave 3 time history."""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..convergence.transient import TransientStatsWindow
from ..store import sha256_file
from ..tx.ir_types import is_finite_number
from ..tx.measurements import verify_measurement_values


def _phase_values(row, keys):
    if not isinstance(row, dict) or set(row) != set(keys) or not all(is_finite_number(v) for v in row.values()):
        raise ValueError('vof_history_missing_phase')
    return row


def replay_phase_history(spec, initial_volumes, history, expected_sha256):
    """A positive report rate is inflow. Internal exchanges cancel for the entire domain."""
    stage, = spec['solution']['stages']
    if (spec['physics']['time_mode'] != 'transient' or stage.get('time_mode') != 'transient'
            or stage.get('transient_formulation') != 'first-order-implicit'
            or stage.get('batch_time_steps') != 1 or spec.get('sources')):
        raise ValueError('vof_history_requires_each_physical_step')
    cfg = spec['vof']
    phases = (cfg['primary'], cfg['secondary'])
    vent = spec['bindings'][cfg['vent']]['zone']
    _phase_values(initial_volumes, phases)
    if min(initial_volumes.values()) <= 0:
        raise ValueError('vof_history_initial_volume')
    density = {p: spec['materials'][p]['density_kg_m3'] for p in phases}
    dt, count = stage['time_step_s'], stage['num_time_steps']
    tm = stage['transient_monitor']
    window = TransientStatsWindow(burn_in_time_s=tm['burn_in_time_s'], min_samples=tm['min_samples'],
                                  min_window_s=tm.get('min_window_s') or dt * (tm['min_samples'] - 1),
                                  mean_abs_tol=tm['mean_abs_tol'], mean_rel_tol=tm['mean_rel_tol'])
    path = Path(history)
    if sha256_file(path) != expected_sha256:
        raise ValueError('vof_history_hash_mismatch')
    previous = initial_volumes
    incoming = dict.fromkeys(phases, 0.)
    audit = []
    tol = cfg['vent_mass_abs_tol_kg_s']
    with path.open(encoding='utf8') as stream:
        for index, line in enumerate(stream, 1):
            row = json.loads(line)
            required = dict(batch=index, step_count=1, steps_parsed=1, total_steps_completed=index,
                            remaining_steps=count - index)
            if (index > count or any(type(row.get(k)) is not int or row[k] != v for k, v in required.items())
                    or not is_finite_number(row.get('time_step_s')) or row['time_step_s'] != dt
                    or not is_finite_number(row.get('flow_time_s'))
                    or not math.isclose(row['flow_time_s'], index * dt, rel_tol=0., abs_tol=dt * 1.e-6)
                    or type(row.get('all_inner_converged')) is not bool):
                raise ValueError('vof_history_physical_time_mismatch')
            measures = row.get('measurements')
            verify_measurement_values(spec['measurements'], measures)
            window.observe(time_s=row['flow_time_s'], inner_converged=row['all_inner_converged'], metrics=measures)
            volumes = _phase_values(row['inventory']['phase_volume_m3'], phases)
            rates = _phase_values(row['fluxes']['mass_flow_kg_s'][vent], (*phases, 'mixture'))
            if min(volumes.values()) < 0 or not math.isclose(sum(volumes.values()), sum(initial_volumes.values()),
                                                            rel_tol=1.e-6, abs_tol=0.):
                raise ValueError('vof_history_volume_closure')
            closure = rates['mixture'] - math.fsum(rates[p] for p in phases)
            step, integrated = {}, {}
            for p in phases:
                incoming[p] += dt * rates[p]
                step[p] = density[p] * (volumes[p] - previous[p]) / dt - rates[p]
                integrated[p] = density[p] * (volumes[p] - initial_volumes[p]) - incoming[p]
            if not all(math.isfinite(v) for v in (closure, *step.values(), *integrated.values())):
                raise ValueError('vof_history_nonfinite_balance')
            ok = all(abs(v) <= tol for v in (closure, *step.values()))
            audit.append(dict(flow_time_s=row['flow_time_s'], phase_error_kg_s=step, phase_error_kg=integrated,
                              mixture_minus_phases_kg_s=closure, within_limits=ok,
                              inner_converged=row['all_inner_converged']))
            previous = volumes
    if len(audit) != count or sha256_file(path) != expected_sha256:
        raise ValueError('vof_history_incomplete_or_changed')
    return dict(scope='offline_phase_history', qualified=False, steps=audit, time_history_sha256=expected_sha256,
                stats_window=window.evaluate(), within_mass_limits=all(r['within_limits'] for r in audit),
                all_inner_converged=all(r['inner_converged'] for r in audit))
