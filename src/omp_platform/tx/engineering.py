"""Bounded SI arithmetic shared by project validation, monitored runs and offline replay."""
from __future__ import annotations

import ast
import math
from graphlib import TopologicalSorter
import keyword
from typing import Annotated

from pydantic import Field, model_validator

from .simulation_spec import _Strict

# Exponents in kg, m, s, K. Absolute temperatures are in kelvin, never degrees Celsius.
UNITS = {'1': (0,0,0,0), 'K': (0,0,0,1), 'm': (0,1,0,0), 'm2': (0,2,0,0),
         'm3': (0,3,0,0), 's': (0,0,1,0), 'kg': (1,0,0,0), 'm/s': (0,1,-1,0),
         'kg/s': (1,0,-1,0), 'm3/s': (0,3,-1,0), 'kg/m3': (1,-3,0,0),
         'Pa': (1,-1,-2,0), 'W': (1,2,-3,0), 'W/m2': (1,0,-3,0), 'W/m3': (1,-1,-3,0),
         'K/W': (-1,-2,3,1), 'W/K': (1,2,-3,-1), 'J/(kg K)': (0,2,-2,-1),
         'W/(m2 K)': (1,0,-3,-1), 'K m3': (0,3,0,1)}
FIELDS = {'temperature_k':'K', 'mass_flow_kg_s':'kg/s', 'pressure_pa':'Pa', 'heat_rate_w':'W', 'speed_m_s':'m/s',
          'volume_m3':'m3', 'source_power_w':'W', 'temperature_integral_k_m3':'K m3'}


class Constant(_Strict):
    value: float
    unit: str


class Derived(_Strict):
    expression: str = Field(min_length=1, max_length=512)
    unit: str
    absolute_tol: float = Field(ge=0)
    relative_tol: float = Field(ge=0)
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode='after')
    def limits(self):
        if not (self.absolute_tol or self.relative_tol):
            raise ValueError('Specify a positive stability tolerance')
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError('Inverted engineering limits')
        return self


class Curve(_Strict):
    flow: str
    pressure: str
    points: list[Annotated[list[float], Field(min_length=2, max_length=2)]] = Field(min_length=2)
    tolerance_pa: float = Field(gt=0)

    @model_validator(mode='after')
    def ordered(self):
        if any(x < 0 or y < 0 for x, y in self.points) or any(a[0] >= b[0] for a,b in zip(self.points,self.points[1:])):
            raise ValueError('Pump curve requires increasing nonnegative m3/s and nonnegative Pa')
        return self


def _finite(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('nonfinite_engineering_metric')
    return value


def _walk(node, dimensions, values):
    if isinstance(node, ast.Name) and node.id in dimensions:
        return dimensions[node.id], None if values is None else _finite(values[node.id])
    if isinstance(node, ast.Constant) and type(node.value) in (float,int):
        return UNITS['1'], _finite(float(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        dim, value = _walk(node.operand, dimensions, values)
        return dim, -value if value is not None and isinstance(node.op, ast.USub) else value
    if not isinstance(node, ast.BinOp) or not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        raise ValueError('Unknown operand or forbidden engineering expression')
    a, x = _walk(node.left, dimensions, values)
    b, y = _walk(node.right, dimensions, values)
    if isinstance(node.op, (ast.Add, ast.Sub)):
        if a != b:
            raise ValueError('Cannot add or subtract unlike SI dimensions')
        return a, None if x is None or y is None else _finite(x+y if isinstance(node.op,ast.Add) else x-y)
    divide = isinstance(node.op, ast.Div)
    if divide and y == 0:
        raise ValueError('engineering_zero_denominator')
    dim = tuple(i-j if divide else i+j for i,j in zip(a,b))
    return dim, None if x is None or y is None else _finite(x/y if divide else x*y)


class Engineering(_Strict):
    constants: dict[str, Constant] = Field(default_factory=dict)
    derived: dict[str, Derived] = Field(min_length=1, max_length=64)
    pumps: dict[str, Curve] = Field(default_factory=dict)

    def compile(self, metrics):
        units = {name:FIELDS[row['field']] for name,row in metrics.items()}
        for name, row in [*self.constants.items(), *self.derived.items()]:
            if (not name.isascii() or not name.isidentifier() or keyword.iskeyword(name)
                    or name in units or row.unit not in UNITS):
                raise ValueError('Invalid or duplicate SI symbol: ' + name)
            units[name] = row.unit
        dimensions = {name:UNITS[unit] for name,unit in units.items()}
        parsed = {}
        dependencies = TopologicalSorter()
        for name in sorted(self.derived):
            row = self.derived[name]
            try:
                expr = ast.parse(row.expression, mode='eval').body
                if sum(1 for _ in ast.walk(expr)) > 96:
                    raise ValueError('Engineering expression too complex')
                dim, _ = _walk(expr, dimensions, None)
            except (SyntaxError, OverflowError, RecursionError) as exc:
                raise ValueError('Invalid engineering expression: ' + name) from exc
            if dim != dimensions[name]:
                raise ValueError('Incorrect SI output unit: ' + name)
            refs = {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}
            if not refs - self.constants.keys():
                raise ValueError('Metric must depend on measurements: ' + name)
            dependencies.add(name, *sorted(refs & self.derived.keys()))
            parsed[name] = expr
        steps = [(name, parsed[name]) for name in dependencies.static_order()]
        for name, curve in self.pumps.items():
            if (units.get(curve.flow) != 'm3/s' or units.get(curve.pressure) != 'Pa'
                    or curve.flow in self.constants or curve.pressure in self.constants):
                raise ValueError('Pump requires monitored flow [m3/s] and pressure [Pa]: ' + name)
        return steps, dimensions

    def values(self, metrics, measured):
        """Return derived values and declared bounds without performing a second check pass."""
        steps, dimensions = self.compile(metrics)
        values = {**{k: _finite(v) for k, v in measured.items()},
                  **{k: v.value for k, v in self.constants.items()}}
        for key, node in steps:
            _, value = _walk(node, dimensions, values)
            values[key] = value
        return {k: values[k] for k in self.derived}


def evaluate(metrics, cfg, measured):
    """Derived expressions are ordered explicitly, not by JSON object iteration order."""
    law = Engineering.model_validate(cfg)
    steps, dimensions = law.compile(metrics)
    if measured.keys() != metrics.keys():
        raise ValueError('engineering_measurement_coverage')
    values = {**{k:_finite(v) for k,v in measured.items()}, **{k:v.value for k,v in law.constants.items()}}
    gates = {}
    for key, node in steps:
        _, value = _walk(node, dimensions, values)
        values[key] = value
        limits = law.derived[key]
        if limits.minimum is not None:
            gates['minimum:'+key] = (max(0.,limits.minimum-value),0.,limits.unit)
        if limits.maximum is not None:
            gates['maximum:'+key] = (max(0.,value-limits.maximum),0.,limits.unit)
    for key, curve in law.pumps.items():
        q, dp = values[curve.flow], values[curve.pressure]
        for (x0,y0),(x1,y1) in zip(curve.points,curve.points[1:]):
            if x0 <= q <= x1:
                expected = y0+(y1-y0)*((q-x0)/(x1-x0))
                gates['pump:'+key] = (abs(dp-expected),curve.tolerance_pa,'Pa')
                break
        else:
            raise ValueError('pump_curve_extrapolation:'+key)
    return {k:values[k] for k in law.derived}, gates
