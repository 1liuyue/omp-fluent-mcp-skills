"""Frozen reference scales for signed mass fluxes across a bidirectional far field."""
from __future__ import annotations

import math

from .ir_types import is_finite_number

# J/(kmol K), with molecular weights expressed in kg/kmol.
_GAS_CONSTANT = 8314.462618


def _positive(value, field):
    if not is_finite_number(value) or value <= 0:
        raise ValueError(f'far_field_reference: expected positive finite {field}')
    return float(value)


def far_field_reference(spec: dict) -> dict[str, float]:
    """Resolve rho, U and A once from the initial SI inputs, independent of net flow."""
    ref = spec.get('reference_values') or {}
    fluid = spec['fluid']
    physics = spec['physics']
    if 'area_m2' in ref:
        area = _positive(ref['area_m2'], 'reference_values.area_m2')
    else:
        source = spec.get('source', {})
        length = _positive(spec.get('operating_point', {}).get('characteristic_length_m'), 'characteristic_length_m')
        if source.get('dimension') == 3:
            area = length * length
        elif source.get('dimension') == 2 and physics.get('two_dim_space') != 'axisymmetric':
            area = length * _positive(source.get('planar_depth_m'), 'source.planar_depth_m')
        else:
            raise ValueError('far_field_reference: require reference_values.area_m2 for this source.dimension')

    rho = _positive(ref['density_kg_m3'], 'reference_values.density_kg_m3') if 'density_kg_m3' in ref else None
    speed = _positive(ref['velocity_m_s'], 'reference_values.velocity_m_s') if 'velocity_m_s' in ref else None
    if rho is None or speed is None:
        if fluid.get('density_law') != 'ideal-gas':
            raise ValueError('far_field_reference: require ideal-gas or explicit reference_values')
        gas_r = _GAS_CONSTANT / _positive(fluid.get('molecular_weight_kg_kmol'), 'fluid.molecular_weight_kg_kmol')
        if speed is None:
            cp = _positive(fluid.get('specific_heat_j_kg_k'), 'fluid.specific_heat_j_kg_k')
            if cp <= gas_r:
                raise ValueError('far_field_reference: specific_heat_j_kg_k must exceed the specific gas constant')
            gamma = cp / (cp - gas_r)
        scales = set()
        for bc in spec['boundaries'].values():
            if bc['kind'] != 'pressure-far-field':
                continue
            rt = _positive(gas_r * _positive(bc.get('temperature_k'), 'temperature_k'), 'R*T')
            density, velocity = rho, speed
            if density is None:
                operating, gauge = physics.get('operating_pressure_pa'), bc.get('gauge_pressure_pa')
                if not is_finite_number(operating) or not is_finite_number(gauge):
                    raise ValueError('far_field_reference: require constant pressure or reference_values.density_kg_m3')
                density = _positive(operating + gauge, 'absolute pressure') / rt
            if velocity is None:
                velocity = _positive(bc.get('mach_number'), 'mach_number') * math.sqrt(gamma * rt)
            scales.add((density, velocity))
        if len(scales) != 1:
            raise ValueError('far_field_reference: distinct freestreams require explicit reference_values')
        rho, speed = scales.pop()

    _positive(rho * speed * area, 'reference mass flux')
    return dict(density_kg_m3=rho, velocity_m_s=speed, area_m2=area)


def far_field_mass_flux(spec: dict) -> float:
    ref = far_field_reference(spec)
    return ref['density_kg_m3'] * ref['velocity_m_s'] * ref['area_m2']
