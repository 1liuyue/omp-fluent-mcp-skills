"""Vented two-phase VOF. Phase roles refer to frozen fluid material roles."""
from __future__ import annotations

from decimal import Decimal
import math
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .spec_fields import _Strict
from .vof_static import HydrostaticInitializationSpec, NumericalInstabilityGuard, static_column


Phase = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,31}$')]
Fraction = Annotated[float, Field(ge=0, le=1)]


class VolumeFractionPatch(_Strict):
    phase: Phase
    min_point_m: list[float] = Field(min_length=3, max_length=3)
    max_point_m: list[float] = Field(min_length=3, max_length=3)
    inside_fraction: Fraction
    outside_fraction: Fraction

    @model_validator(mode='after')
    def validate_patch(self):
        if any(a >= b for a, b in zip(self.min_point_m, self.max_point_m, strict=True)):
            raise ValueError('VOF patch requires ordered nonempty bounds in metres')
        if self.inside_fraction == self.outside_fraction:
            raise ValueError('VOF patch must separate two distinct volume fractions')
        return self


class VOFSpec(_Strict):
    primary: Phase
    secondary: Phase
    formulation: Literal['implicit']
    cutoff: float = Field(ge=0, le=1.e-6)
    implicit_body_force: bool
    vent: str = Field(min_length=1)
    primary_backflow_fraction: Fraction
    patch: VolumeFractionPatch
    static_initialization: HydrostaticInitializationSpec | None = None
    instability_guard: NumericalInstabilityGuard | None = None
    vent_mass_abs_tol_kg_s: float = Field(gt=0)
    phase_volume_rel_tol: float = Field(gt=0, lt=1)

    def validate_project(self, spec):
        if (spec.execution != 'regional_solve' or spec.source.dimension != 3 or spec.physics.energy
                or spec.physics.solver != 'pressure-based' or not spec.physics.gravity_m_s2
                or not spec.solution or spec.solution.initialization != 'standard'):
            raise ValueError('vented VOF requires 3D isothermal regional_solve, gravity and standard initialization')
        if (spec.source.kind != 'mesh' or not spec.source.rel_path.lower().endswith('.msh.h5')
                or spec.source.coord_unit != 'm' or spec.source.scale_factor not in (None, 1.)):
            raise ValueError('VOF preview requires a registered SI .msh.h5 mesh')
        if spec.udf or spec.sources or spec.closed_sections or spec.periodic_pairs or spec.mesh_interfaces_mode == 'prepaired-nci':
            raise ValueError('VOF requires explicit connected fluid regions without UDF, sources or periodic pairs')
        phases = {self.primary, self.secondary}
        if len(phases) != 2 or phases != spec.materials.keys() or self.patch.phase not in phases:
            raise ValueError('VOF requires two distinct material roles and a declared patch phase')
        for material in spec.materials.values():
            if (material.kind != 'fluid' or not isinstance(material.density_kg_m3, float)
                    or not isinstance(material.viscosity_pa_s, float)):
                raise ValueError('VOF requires constant density and viscosity for both fluid phases')
        if any(r.kind != 'fluid' or r.material != self.primary or r.porous for r in spec.regions.values()):
            raise ValueError('VOF fluid regions must reference the primary phase and cannot be porous')
        ports = {r: b.kind for r, b in spec.boundaries.items() if b.kind not in ('wall', 'symmetry')}
        if ports != {self.vent: 'pressure-outlet'} or spec.acceptance.mass_balance_rel_tol is not None:
            raise ValueError('vented VOF requires one pressure outlet and an absolute vent flux tolerance')
        if self.static_initialization:
            vent = spec.boundaries[self.vent]
            if (spec.physics.turbulence != 'sst-k-omega' or not self.instability_guard or
                    any(r.mrf for r in spec.regions.values()) or any(b.rotation for b in spec.boundaries.values())
                    or getattr(vent.gauge_pressure, 'value', None) != 0):
                raise ValueError('static VOF requires stationary walls and zones, SST, guard and zero vent pressure')
            static_column(self.model_dump(), spec.physics.gravity_m_s2,
                          {p: v.density_kg_m3 for p, v in spec.materials.items()})
        if any(stage.boundary_updates for stage in spec.solution.stages):
            raise ValueError('VOF requires frozen vent conditions')
        limits = sorted([self.patch.inside_fraction, self.patch.outside_fraction])
        for name, m in spec.measurements.items():
            if m.iso_surface:
                iso = m.iso_surface
                level = iso.value if iso.phase == self.patch.phase else 1. - iso.value
                if (iso.phase not in phases or not limits[0] < level < limits[1]
                        or not self.cutoff < iso.value < 1. - self.cutoff):
                    raise ValueError(f'measurements.{name}: VOF isovalue must cross the initialized phases')
        if not any(m.iso_surface and m.absolute_tol for m in spec.measurements.values()):
            raise ValueError('vented VOF requires a monitored volume-fraction isosurface')


def compile_patch(spec):
    """Patch the solved secondary fraction (Fluent 24.2 User's Guide §26.2.12.1)."""
    config = spec['vof']
    patch = config['patch']
    name = 'omp_vof_fill'
    box = dict(inside=True, min_point=patch['min_point_m'], max_point=patch['max_point_m'])
    register = dict(name=name, type=dict(option='hexahedron', hexahedron=box))

    def secondary_value(key):
        value = patch[key]
        return value if patch['phase'] == config['secondary'] else 1. - value

    base = dict(domain=config['secondary'], variable='mp', reference_frame='Relative to Cell Zone',
                use_custom_field_function=False)
    zones = sorted(spec['region_bindings'].values())
    return dict(cell_register=register, commands=[
        dict(base, cell_zones=zones, registers=[], value=secondary_value('outside_fraction')),
        dict(base, cell_zones=[], registers=[name], value=secondary_value('inside_fraction')),
    ])


def compile_field_patch(spec, bounds, planes=None):
    """Use only fixed Fluent coordinate symbols and frozen numeric literals in the field function."""
    steps = compile_patch(spec)
    outside, inside = steps['commands']
    box = steps['cell_register']['type']['hexahedron']
    if planes is not None:
        box = dict(min_point=planes['min_point_m'], max_point=planes['max_point_m'])
    # SP0's custom field parser tokenizes 1e-30 as 1 minus 30, silently changing the function.
    def number(value):
        return format(Decimal(str(value)), 'f')

    factors = []
    for i, axis in enumerate('xyz'):
        coordinate = axis + '_coordinate'
        if box['min_point'][i] > bounds['min'][i]:
            factors.append(f"({number(box['min_point'][i])}-({coordinate}))")
        if box['max_point'][i] < bounds['max'][i]:
            factors.append(f"({coordinate}-({number(box['max_point'][i])}))")
    if not factors:
        raise ValueError('empty_vof_complement')
    terms = [f"(1-(({s}+abs({s}))/(2*abs({s})+{number(1.e-30)})))" for s in factors]
    expr = f"({number(outside['value'])})+({number(inside['value']-outside['value'])})*" + '*'.join(terms)
    name = 'ompvoffill'
    command = dict(outside, use_custom_field_function=True, custom_field_function_name=name)
    del command['value']
    return dict(name=name, formula=expr, command=command)


def is_initialization(plan):
    """The only VOF plan permitted in an owned, empty solver during qualification."""
    if plan.normalized_patch.keys() != {'initialize_vof'} or plan.normalized_patch['initialize_vof'] is not True:
        return False
    spec = plan.spec_ir.extras
    return (spec.get('schema_version') == 3 and spec.get('execution') == 'regional_solve'
            and spec['physics']['time_mode'] == 'steady'
            and bool(spec.get('vof')) and spec['source']['kind'] == 'mesh'
            and not {'mesh', 'udf', 'study_point'}.intersection(spec)
            and [op.op_type for op in plan.ops] == ['load_mesh', 'regional_setup', 'initialize', 'verify_vof_initial']
            and plan.ops[0].params['sha256'] == spec['source']['sha256']
            and plan.ops[1].params.get('vof') == spec['vof']
            and plan.ops[2].params == dict(method='standard', volume_fraction_patch=compile_patch(spec),
                    field_patch=compile_field_patch(spec, plan.ops[2].params['reference']['bbox_m'],
                                                    plan.ops[2].params['reference']['separating_planes_m']),
                    reference=plan.ops[2].params['reference'])
            and plan.ops[3].params == dict(iterations=0, flow_time_s=0., reload=True))


def phase_balance(config, vent_rate, initial_volume, current_volume):
    """Independent vent and phase-inventory errors. A vanishing net vent flow is valid."""
    from .ir_types import is_finite_number
    if not all(is_finite_number(x) for x in (vent_rate, initial_volume, current_volume)):
        raise ValueError('missing_or_invalid_vof_balance_evidence')
    if initial_volume <= 0 or current_volume <= 0:
        raise ValueError('invalid_vof_volume')
    error = abs(current_volume - initial_volume) / initial_volume
    if not math.isfinite(error):
        raise ValueError('invalid_vof_volume_change')
    return {
        'vent_mass_abs_err_kg_s': (abs(vent_rate), config['vent_mass_abs_tol_kg_s']),
        'phase_volume_rel_err': (error, config['phase_volume_rel_tol']),
    }
