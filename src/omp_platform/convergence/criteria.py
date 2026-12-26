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
