"""Frozen stationary two-phase controls and compiled reduced pressure in SI."""
from __future__ import annotations

from decimal import Decimal
import math
from typing import Literal

from pydantic import Field

from .spec_fields import _Strict


class HydrostaticInitializationSpec(_Strict):
    pressure_mode: Literal['zero', 'hydrostatic']
    sst_reference_velocity_m_s: float = Field(gt=0)
    pressure_abs_tol_pa: float = Field(gt=0)
    velocity_abs_tol_m_s: float = Field(gt=0)


class NumericalInstabilityGuard(_Strict):
    max_speed_m_s: float = Field(gt=0)
    growth_steps: int = Field(ge=2)
    continuity_factor: float = Field(gt=1)


def static_column(config, gravity, densities):
    patch = config['patch']
    axes = [i for i, g in enumerate(gravity) if g]
    if (len(gravity) != 3 or len(axes) != 1 or gravity[axes[0]] >= 0 or
            patch['phase'] != config['primary'] or patch['inside_fraction'] != 1 or
            patch['outside_fraction'] != 0 or config['primary_backflow_fraction'] != 0):
        raise ValueError('static VOF requires one negative gravity axis and pure primary fill below the vent')
    heavy, light = (densities[config[k]] for k in ('primary', 'secondary'))
    axis = axes[0]
    level = patch['max_point_m'][axis]
    slope = (heavy - light) * abs(gravity[axis])
    if not math.isfinite(slope) or slope <= 0:
        raise ValueError('static VOF requires a denser primary phase')
    return dict(axis=axis, level_m=level, operating_density_kg_m3=light, gradient_pa_m=slope)


def compile_pressure(spec, bounds=None):
    cfg = spec['vof']
    control = cfg['static_initialization']
    column = static_column(cfg, spec['physics']['gravity_m_s2'],
                           {p: v['density_kg_m3'] for p, v in spec['materials'].items()})
    axis = column['axis']
    patch = cfg['patch']
    if bounds is not None:
        if len(bounds['min']) != 3 or len(bounds['max']) != 3:
            raise ValueError('expected 3D VOF mesh bounds')
        for i, (low, high) in enumerate(zip(bounds['min'], bounds['max'], strict=True)):
            top = patch['max_point_m'][i]
            covers = low < top < high if i == axis else top >= high
            if (not math.isfinite(low) or not math.isfinite(high) or low >= high
                    or patch['min_point_m'][i] > low or not covers):
                raise ValueError('static VOF patch must span the complete lower column')
        head = column['gradient_pa_m'] * (column['level_m'] - bounds['min'][axis])
        if not math.isfinite(head) or head <= control['pressure_abs_tol_pa']:
            raise ValueError('unresolved static pressure head')
    result = dict(**column, **control, operating_density_method='minimum-phase-averaged')
    level = format(Decimal(str(column['level_m'])), 'f')
    slope = column['gradient_pa_m'] if control['pressure_mode'] == 'hydrostatic' else 0.
    depth = f"(({level})-({'xyz'[axis]}_coordinate))"
    formula = f"({format(Decimal(str(slope)), 'f')})*({depth}+abs({depth}))/2"
    name = 'ompvofpressure'
    command = dict(domain='mixture', variable='pressure', reference_frame='Relative to Cell Zone',
                   cell_zones=sorted(spec['region_bindings'].values()), registers=[],
                   use_custom_field_function=True, custom_field_function_name=name)
    result['field'] = dict(name=name, formula=formula, command=command)
    return result
