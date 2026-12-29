"""Fluent 2024 R2 User's Guide §36.15.1.6. Only steady pressure-based runs execute here."""
from __future__ import annotations

import math


def equations(dimension, turbulence, energy, species=()):
    names = ['continuity', 'x-velocity', 'y-velocity']
    if dimension == 3:
        names.append('z-velocity')
    if turbulence == 'spalart-allmaras':
        names.append('nut')
    elif turbulence != 'laminar':
        names.extend(('k', 'omega' if turbulence == 'sst-k-omega' else 'epsilon'))
    if energy:
        names.append('energy')
    names.extend(species[:-1])
    if len(set(names)) != len(names):
        raise ValueError('ambiguous residual equation names')
    return names


def residual_plan(names, declared, monitors, *, scaling='global', normalize=False):
    """Merge explicit inputs once, before freeze. A stage cannot silently change another stage."""
    explicit = dict(declared)
    if unknown := explicit.keys() - set(names):
        raise ValueError(f'inactive residual equations: {sorted(unknown)}')
    for index, limits in enumerate(monitors):
        if not limits:
            continue
        if set(limits) != set(names):
            raise ValueError(f'stage {index}: monitor requires every coupled residual: {names}')
        for key, value in limits.items():
            if key in explicit and explicit[key] != value:
                raise ValueError(f'stage {index}: residual conflict for {key}: {explicit[key]} vs {value}')
            explicit[key] = value
    if scaling not in ('global', 'local', 'unscaled'):
        raise ValueError('unsupported residual scaling')
    if (normalize or scaling == 'unscaled') and set(explicit) != set(names):
        raise ValueError('normalized or unscaled residuals require explicit criteria for every equation')
    criteria, sources = {}, {}
    for name in names:
        default = 1e-5 if scaling == 'local' else (1e-6 if name in ('energy', 'do', 'p-1') else 1e-3)
        value = explicit.get(name, default)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'invalid residual criterion: {name}')
        criteria[name] = value
        sources[name] = 'explicit' if name in explicit else 'fluent-242-' + scaling
    return criteria, sources


def suggested_observables(boundaries, energy, species, *, reacting: bool = False):
    """Use only measured port fields. The caller can explicitly select different targets."""
    outlets = sorted(role for role, bc in boundaries.items() if bc.kind == 'pressure-outlet')
    inlets = sorted(role for role, bc in boundaries.items() if bc.kind.endswith('-inlet'))
    result = {}
    for outlet in outlets:
        if energy:
            temp_tol = dict(absolute_tol=.5, relative_tol=.0005) if reacting else dict(absolute_tol=.01, relative_tol=0.)
            result[f'temperature:{outlet}'] = dict(role=outlet, field='temperature_k', **temp_tol)
        for name in species[:-1]:
            result[f'fraction:{outlet}:{name}'] = dict(role=outlet, field='mass_fraction', species=name,
                                                      absolute_tol=1e-12, relative_tol=.005)
        if not energy and not species:
            for inlet in inlets:
                result[f'drop:{inlet}:{outlet}'] = dict(role=inlet, reference_role=outlet, field='pressure_pa',
                                                        absolute_tol=1e-6, relative_tol=.001)
    return result


def joint_monitor(policy, measurements):
    """Resolve the frozen measurement tolerances without mutating the serialized schedule."""
    targets = dict(policy.get('observables', {}))
    selected = policy.get('measurements')
    if selected is not None and (len(set(selected)) != len(selected) or not set(selected) <= measurements.keys()):
        raise ValueError('monitor.measurements requires distinct declared report names')
    for name in measurements if selected is None else selected:
        report = measurements[name]
        absolute, relative = report.get('absolute_tol'), report.get('relative_tol')
        if selected is None and absolute is None and relative is None:
            continue
        limits = [v for v in (absolute, relative) if v is not None]
        if (not limits or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in limits)
                or not any(limits)):
            raise ValueError(f'invalid monitored measurement: {name}')
        entry = dict(measurement=name, absolute_tol=absolute or 0., relative_tol=relative or 0.)
        key = 'measurement:' + name
        if key in targets and targets[key] != entry:
            raise ValueError(f'invalid monitored measurement: {name}')
        targets[key] = entry
    return dict(policy, observables=targets)


def measured_targets(observables, measurements):
    values = {}
    for key, obs in observables.items():
        if 'measurement' not in obs:
            continue
        value = (measurements or {}).get(obs['measurement'])
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError('invalid_monitored_measurement:' + obs['measurement'])
        values[key] = value
    return values


def validate_step_residuals(step, limits):
    """Verify every final equation in a time step, including intermediate steps in a batch."""
    values = step.get('last_residuals')
    if not limits or not isinstance(values, dict) or values.keys() != limits.keys():
        raise ValueError('missing_transient_residuals')
    for key, limit in limits.items():
        value = values[key]
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError('nan_or_inf')
        # A real, unconverged step may exceed its target. Never waive data quality.
        if (type(limit) not in (float, int) or not math.isfinite(limit) or limit <= 0
                or step.get('converged') is not False and value > limit):
            raise ValueError('transient_residual_limit:' + key)


def convergence_plan(spec):
    """Earliest possible acceptance at the scheduled cadence, without recovery or resets."""
    stages = (spec.get("solution") or {}).get("stages", [])
    result = []
    for index, cfg in enumerate(stages):
        mode = cfg.get("time_mode") or spec.get("physics", {}).get("time_mode", "steady")
        row = dict(stage=index, mode=mode)
        if mode == "transient":
            tm = cfg.get("transient_monitor") or {}
            total, cap = cfg.get("num_time_steps"), cfg.get("max_iter_per_step")
            row.update(policy="time_steps", steps=total, time_step_s=cfg.get("time_step_s"),
                       batch_steps=cfg.get("batch_time_steps") or tm.get("batch_time_steps") or total,
                       max_iter_per_step=cap, max_inner_iterations=total*cap if total and cap else None,
                       statistical_early_stop=False)
            if tm:
                from .transient_metrics import stats_window
                window = stats_window(tm, cfg["time_step_s"])
                row.update(burn_in_time_s=window.burn_in_time_s, required_window_s=window.min_window_s,
                           required_samples=window.min_samples)
        elif not (monitor := cfg.get("monitor")):
            row.update(policy="native_only", acceptance_possible=False, reason="missing_monitor")
        else:
            monitor = joint_monitor(monitor, spec.get("measurements", {}))
            batch = monitor["batch_iterations"]
            span = monitor.get("min_span_iterations", 0)
            first = max(2 * monitor["window"], 1 + (span + batch - 1) // batch)
            # Only the last requested batch can be shorter than the cadence.
            minimum = max((first + monitor["consecutive"] - 2) * batch + 1, batch + span)
            row.update(policy="joint", minimum_iterations=minimum, budget=cfg["iterations"],
                       acceptance_possible=cfg["iterations"] >= minimum,
                       batch_iterations=batch, span_iterations=span, consecutive=monitor["consecutive"],
                       residual_limits=monitor["residual_limits"], targets=sorted(monitor.get("observables", {})))
            if cfg["iterations"] < minimum:
                row["reason"] = "insufficient_monitor_budget"
            else:
                # Minimum feasible budget can end with a short batch. A longer run checks at full cadence.
                stop = min(cfg["iterations"], (first + monitor["consecutive"] - 1) * batch)
                row.update(earliest_scheduled_stop=stop, confirmation_span_iterations=max(0, stop - first * batch))
        result.append(row)
    return result
