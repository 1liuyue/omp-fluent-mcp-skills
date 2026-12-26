"""Shared Fluent 24.2 SP0 Named Expression and scalar-or-expression boundary adapter.

Reused by both v2 (`steady.py`) and v3 (`regional.py`) solver backends so Named Expression
creation, write, and exact readback happen through one verified code path.
"""
from __future__ import annotations

import math
from typing import Any

from omp_platform.tx.expressions import SinusoidalLaw, validate_fluent_expression

from .shared_boundaries import same_value


def _normalize_expr_text(value: Any) -> str:
    return ' '.join(str(value).strip().split())


def apply_named_expressions(
    session: Any,
    named_expressions: dict[str, Any] | None,
    *,
    write: bool,
    guard: Any = None,
    observed: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Create/write and strictly read back Fluent native Named Expressions."""
    out = observed if observed is not None else {}
    if not named_expressions:
        return {}
    ne = session.settings.setup.named_expressions
    existing = set(ne.get_object_names())
    result: dict[str, str] = {}
    for expr_name, expr_cfg in sorted(named_expressions.items()):
        if guard is not None:
            guard()
        defn = expr_cfg['definition'] if isinstance(expr_cfg, dict) else str(expr_cfg)
        if write:
            if expr_name not in existing:
                ne.create(expr_name)
                existing.add(expr_name)
            ne[expr_name].definition.set_state(defn)
        elif expr_name not in existing:
            raise ValueError(f'named_expression.{expr_name}: missing in Fluent session')
        actual_def = ne[expr_name].definition.get_state()
        if actual_def != defn:
            raise ValueError(f'named_expression.{expr_name}: expected {defn!r}, observed {actual_def!r}')
        out[f'named_expression.{expr_name}'] = actual_def
        result[expr_name] = actual_def
    return result


def boundary_value(condition, field):
    """Render a frozen harmonic law in SP0 syntax without altering its IR."""
    value = condition[field]
    meta = condition.get('expressions', {}).get(field, {})
    if meta.get('type') != 'sinusoidal':
        return value
    unit = {'total_pressure_pa': 'Pa', 'gauge_pressure_pa': 'Pa',
            'heat_flux_w_m2': 'W/m2', 'velocity_m_s': 'm/s'}[field]
    law = SinusoidalLaw(type='sinusoidal', mean=meta['mean_si'], amplitude=meta['amplitude_si'],
                        frequency_hz=meta['frequency_hz'], phase_rad=meta['phase_rad'], unit=unit)
    canonical, _ = law.compile_si(unit, field_path=field)
    if value != canonical or meta.get('compiled_expression') != canonical or meta.get('unit_si') != unit:
        raise ValueError(f'{field}: frozen sinusoidal expression mismatch')
    omega = math.tau * law.frequency_hz
    if not math.isfinite(omega):
        raise ValueError(f'{field}: non-finite angular frequency')
    # SP0 has no predefined pi. Unit suffixes attach to numeric literals.
    arg = f'{omega!r}[Hz]*t'
    if law.phase_rad:
        arg += f' + ({law.phase_rad!r})'
    suffix = canonical[canonical.rindex('['):]
    rendered = f'({law.mean!r} + {law.amplitude!r}*sin({arg}))*1.0{suffix}'
    return validate_fluent_expression(rendered, context=field)


def apply_scalar_or_expression(
    node: Any,
    expected: float | int | str,
    *,
    write: bool,
    key: str,
) -> float | str:
    """Write and read back a Fluent boundary value node that accepts either a scalar float or an expression string."""
    if isinstance(expected, str):
        if write:
            node.set_state(expected)
        actual = node.get_state()
        if not isinstance(actual, str) or _normalize_expr_text(actual) != _normalize_expr_text(expected):
            raise ValueError(f'{key}: expected expression {expected!r}, observed {actual!r}')
        return actual
    if write:
        node.set_state(expected)
    actual = node.get_state()
    same_value(key, expected, actual)
    return actual
