"""Read only the three VOF controls that lack v242 Settings leaves."""
from __future__ import annotations

import math

# sg_mphase.h names mp/scheme-type and defines VOF_NULL=-1, VOF_IMPLICIT=0, VOF_EXPLICIT=1.
# Never substitute a similarly named MP variable or explicit filtering cutoff for the candidate.
ROUTES = {
    'formulation': ('vof_parameters.vof_formulation', 'mp/scheme-type'),
    'implicit_body_force': ('advanced_formulation.implicit_body_force', 'implicit-bf?'),
    'cutoff': ('vof_parameters.vof_cutoff', 'vof/implicit-low-limit'),
}


def control_routes(config):
    return {name: dict(settings_path='setup.models.multiphase.' + leaf, rp_variable=key,
                       expected=config[name], mapping='candidate' if name == 'cutoff' else 'native',
                       writable=False)
            for name, (leaf, key) in ROUTES.items()}


def _decode(name, value):
    if name == 'formulation':
        return {0: 'implicit', 1: 'explicit'}.get(value) if type(value) is int else None
    if name == 'implicit_body_force':
        return value if type(value) is bool else None
    if type(value) in (float, int) and 0 <= value <= 1.e-6:
        return float(value)
    return None


def compare_controls(config, model, values):
    """Retain missing/invalid/inactive states. Never turn dormant single-phase defaults into evidence."""
    checks = control_routes(config)
    scheme = _decode('formulation', values.get(checks['formulation']['rp_variable']))
    for name, row in checks.items():
        key = row['rp_variable']
        value = values.get(key)
        row['present'] = key in values
        if type(value) in (int, bool) or (type(value) is float and math.isfinite(value)):
            row['raw'] = value
        if model != 'vof':
            row['state'] = 'inactive' if model is not None else 'model_unknown'
        elif name == 'cutoff' and scheme != 'implicit':
            row['state'] = 'implicit_scheme_unconfirmed'
        elif key not in values:
            row['state'] = 'missing'
        elif (observed := _decode(name, value)) is None:
            row['state'] = 'invalid'
        else:
            row['observed'] = observed
            matches = (math.isclose(observed, config[name], rel_tol=1.e-7, abs_tol=0.)
                       if name == 'cutoff' else observed == config[name])
            row['state'] = ('candidate_match' if name == 'cutoff' else 'match') if matches else 'mismatch'
    return dict(model=model, controls=checks, qualified=False, writable=False,
                values_consistent=all(row['state'] in ('match', 'candidate_match') for row in checks.values()))


def inspect_native_controls(session, spec):
    """Read a caller-owned solver. No session creation, mutation, TUI evaluation or name supplied by the caller."""
    node = session.settings.setup.models.multiphase.models
    if hasattr(node, 'is_active') and node.is_active() is not True:
        return compare_controls(spec['vof'], None, {})
    model = node.get_state()
    values = {}
    if model == 'vof':
        for _, key in ROUTES.values():
            try:
                values[key] = session.rp_vars(key)
            except (KeyError, ValueError, RuntimeError, AttributeError):
                # Keep other independent readbacks. The missing key remains a blocker.
                continue
        if node.get_state() != model:
            raise ValueError('vof_model_changed_during_readback')
    return compare_controls(spec['vof'], model, values)
