"""Shared declarative Fluent Named Expressions and unified boundary scalar sources.

Single source of truth reused by both v2 (`SimulationSpec`) and v3 (`RegionalSpec`).
Supports:
- `NamedExpression`: validated zero-UDF Fluent native expression
- `ExpressionRef`: reference to a declared NamedExpression or validated inline expression
- `SinusoidalLaw`: structured harmonic law compiled deterministically to Fluent SI expression
"""
from __future__ import annotations

from decimal import Decimal
import math
import re
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _StrictExpr(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, str_strip_whitespace=True)


_FORBIDDEN_EXPR_TOKENS: tuple[str, ...] = (
    ';',
    '\n',
    '\r',
    '`',
    '$',
    '__',
    'import ',
    'exec(',
    'eval(',
    'system(',
    'rp-var',
    'ti-menu',
)
_SAFE_EXPR_RE = re.compile(r'^[A-Za-z0-9_.\s+\-*/^(),\[\]<>=!&|?:]+$')
_BARE_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_BUILTIN_FLUENT_VARS: frozenset[str] = frozenset({'t', 'x', 'y', 'z', 'pi', 'e'})

_UNIT_CONVERSIONS: dict[tuple[str, str], str] = {
    ('Pa', 'Pa'): '1',
    ('kPa', 'Pa'): '1000',
    ('m/s', 'm/s'): '1',
    ('W/m2', 'W/m2'): '1',
}
_FLUENT_UNIT_BRACKET: dict[str, str] = {
    'Pa': 'Pa',
    'm/s': 'm s^-1',
    'W/m2': 'W m^-2',
}


def validate_fluent_expression(raw: str, *, context: str = 'named_expression') -> str:
    """Validate that a Fluent expression string is non-empty, balanced, and injection-free."""
    expr = raw.strip()
    if not expr:
        raise ValueError(f'{context} definition must not be empty')
    low = expr.lower()
    for bad in _FORBIDDEN_EXPR_TOKENS:
        if bad in low:
            raise ValueError(f'forbidden token in {context}: {bad!r}')
    if not _SAFE_EXPR_RE.fullmatch(expr):
        raise ValueError(f'unsupported character in {context}')
    depth_p = depth_b = 0
    for ch in expr:
        if ch == '(':
            depth_p += 1
        elif ch == ')':
            depth_p -= 1
            if depth_p < 0:
                raise ValueError(f'unbalanced parentheses in {context}')
        elif ch == '[':
            depth_b += 1
        elif ch == ']':
            depth_b -= 1
            if depth_b < 0:
                raise ValueError(f'unbalanced brackets in {context}')
    if depth_p != 0:
        raise ValueError(f'unbalanced parentheses in {context}')
    if depth_b != 0:
        raise ValueError(f'unbalanced brackets in {context}')
    return expr


class NamedExpression(_StrictExpr):
    """Fluent native Named Expression (zero-UDF declarative field/boundary/source law)."""

    definition: str = Field(min_length=1, max_length=512)
    description: str = Field(default='', max_length=256)
    unit: str | None = Field(default=None, max_length=32)

    @model_validator(mode='after')
    def check_safe_expression(self) -> Self:
        validate_fluent_expression(self.definition, context='named_expression')
        return self


class ExpressionRef(_StrictExpr):
    """Reference to a declared NamedExpression or validated inline Fluent expression."""

    type: Literal['expression']
    expression: str = Field(min_length=1, max_length=512)
    unit: str | None = Field(default=None, max_length=32)

    @model_validator(mode='after')
    def check_expr(self) -> Self:
        validate_fluent_expression(self.expression, context='expression')
        return self


class SinusoidalLaw(_StrictExpr):
    """Structured sinusoidal boundary law compiled deterministically to Fluent SI expression."""

    type: Literal['sinusoidal']
    mean: float
    amplitude: float = Field(gt=0)
    frequency_hz: float = Field(gt=0)
    phase_rad: float = 0.0
    unit: Literal['Pa', 'kPa', 'm/s', 'W/m2']

    @model_validator(mode='after')
    def check_finite(self) -> Self:
        for name in ('mean', 'amplitude', 'frequency_hz', 'phase_rad'):
            val = getattr(self, name)
            if not math.isfinite(float(val)):
                raise ValueError(f'sinusoidal.{name} must be finite')
        return self

    def compile_si(self, expected_si_unit: str, *, field_path: str) -> tuple[str, dict[str, Any]]:
        key = (self.unit, expected_si_unit)
        if key not in _UNIT_CONVERSIONS:
            raise ValueError(
                f'{field_path}: sinusoidal unit {self.unit!r} is incompatible with expected SI unit {expected_si_unit!r}'
            )
        factor = Decimal(_UNIT_CONVERSIONS[key])
        mean_si = float(Decimal(str(self.mean)) * factor)
        amp_si = float(Decimal(str(self.amplitude)) * factor)
        freq_hz = float(self.frequency_hz)
        phase = float(self.phase_rad)
        if not (math.isfinite(mean_si) and math.isfinite(amp_si)):
            raise ValueError(f'{field_path}: non-finite converted sinusoidal value')
        unit_bracket = _FLUENT_UNIT_BRACKET[expected_si_unit]
        if abs(phase) > 0.0:
            arg = f'2*pi*{freq_hz!r}[Hz]*t + {phase!r}'
        else:
            arg = f'2*pi*{freq_hz!r}[Hz]*t'
        compiled = f'({mean_si!r} + {amp_si!r}*sin({arg}))[{unit_bracket}]'
        validate_fluent_expression(compiled, context=field_path)
        meta = {
            'type': 'sinusoidal',
            'mean_si': mean_si,
            'amplitude_si': amp_si,
            'frequency_hz': freq_hz,
            'phase_rad': phase,
            'unit_si': expected_si_unit,
            'compiled_expression': compiled,
        }
        return compiled, meta


def resolve_expression_source(
    value: ExpressionRef | SinusoidalLaw,
    *,
    expected_si_unit: str,
    field_path: str,
    named_expressions: dict[str, NamedExpression] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Resolve an `ExpressionRef` or `SinusoidalLaw` to a Fluent expression string and provenance metadata."""
    if isinstance(value, SinusoidalLaw):
        return value.compile_si(expected_si_unit, field_path=field_path)
    expr = value.expression.strip()
    declared = named_expressions or {}
    if _BARE_IDENT_RE.fullmatch(expr):
        if expr in declared:
            return expr, {
                'type': 'named_expression_ref',
                'name': expr,
                'definition': declared[expr].definition,
                **({'unit': value.unit} if value.unit else {}),
            }
        if expr not in _BUILTIN_FLUENT_VARS:
            raise ValueError(
                f'{field_path}: undeclared named expression {expr!r}; declare it in top-level named_expressions'
            )
    return expr, {
        'type': 'expression',
        'expression': expr,
        **({'unit': value.unit} if value.unit else {}),
    }
