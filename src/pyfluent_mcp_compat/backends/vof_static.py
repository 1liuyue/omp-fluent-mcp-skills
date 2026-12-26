"""Cross-check SP0 stationary initialization in native cell ordering and persisted CFF."""
from __future__ import annotations

import json
import math

import numpy as np

from omp_platform.post.vof_guard import flow_fields
from omp_platform.tx.vof_static import compile_pressure
from .vof_initial import _zero


def operating_state(session, spec, init):
    setup = session.settings.setup
    op = setup.general.operating_conditions
    method = op.operating_density.method.get_state()
    value = session.rp_vars('operating-density')
    code = session.rp_vars('mp/operating-density/method')
    if (method != init['operating_density_method'] or type(code) is not int or code != 0
            or type(value) not in (float, int) or not math.isclose(value, init['operating_density_kg_m3'])
            or op.gravity.enable.get_state() is not True
            or list(op.gravity.components.get_state()) != spec['physics']['gravity_m_s2']):
        raise ValueError(f'vof_static_operating_state:{method}:{code}:{value}')
    frames = {z: setup.cell_zone_conditions.fluid[z].phase['mixture'].reference_frame.frame_motion.get_state()
              for z in spec['region_bindings'].values()}
    walls = {}
    for role, boundary in spec['boundaries'].items():
        if boundary['kind'] == 'wall':
            zone = spec['bindings'][role]['zone']
            walls[zone] = setup.boundary_conditions.wall[zone].phase['mixture'].momentum.wall_motion.get_state()
    if any(v is not False for v in frames.values()) or any(v != 'Stationary Wall' for v in walls.values()):
        raise ValueError('vof_static_motion')
    return dict(method=method, method_code=code, density_kg_m3=value, frames=frames, walls=walls)


def apply_pressure(session, plan, reference, guard):
    spec = plan.spec_ir.extras
    expected = compile_pressure(spec, reference['bbox_m'])
    if plan.ops[3].op_type != 'prepare_pressure' or plan.ops[3].params != expected:
        raise ValueError('vof_static_plan_mismatch')
    operating_state(session, spec, expected)
    field = expected['field']
    guard()
    session.tui.define.custom_field_functions.define(json.dumps(field['name']), json.dumps(field['formula']))
    guard()
    session.settings.solution.initialization.patch.calculate_patch(**field['command'])
    _zero(session)


def pressure_error(init, centers, pressure):
    if (centers.shape != (len(pressure), 3) or pressure.ndim != 1 or not len(pressure)
            or not np.isfinite(centers).all() or not np.isfinite(pressure).all()):
        raise ValueError('vof_static_native_coverage')
    head = np.maximum(init['level_m'] - centers[:, init['axis']], 0.)
    target = init['gradient_pa_m'] * head if init['pressure_mode'] == 'hydrostatic' else np.zeros_like(head)
    error = float(np.max(np.abs(target - pressure)))
    if not math.isfinite(error) or error > init['pressure_abs_tol_pa']:
        raise ValueError(f'vof_static_pressure_mismatch:{error}')
    return error


def verify_static(session, spec, ref, data, groups, reports, *, compare=None):
    init = compile_pressure(spec, ref['bbox_m'])
    state = operating_state(session, spec, init)
    pressure, summary = flow_fields(data, ref['cells'], groups, compare=compare)
    if summary['peak_speed_m_s'] > init['velocity_abs_tol_m_s']:
        raise ValueError('vof_static_nonzero_speed')
    for row in reports['mass_flow_kg_s'].values():
        if any(not math.isfinite(x) or abs(x) > spec['vof']['vent_mass_abs_tol_kg_s'] for x in row.values()):
            raise ValueError('vof_static_nonzero_initial_flux')
    # Distributed SVAR order may differ from persisted CFF IDs. Pair native centers with
    # native pressure within each zone, then compare the complete sorted CFF distribution.
    interface = session.fields.solution_variable_data
    native, errors = [], {}
    for role, zone in spec['region_bindings'].items():
        def field(key):
            result = interface.get_data(variable_name=key, zone_names=[zone], domain_name='mixture')
            return np.asarray(result[zone], dtype=float)
        p = field('SV_P')
        centers = field('SV_CENTROID').reshape(-1, 3)
        if (len(p) != ref['regions'][role]['cells'] or np.any(centers < ref['bbox_m']['min'])
                or np.any(centers > ref['bbox_m']['max'])):
            raise ValueError('vof_static_zone_coverage')
        errors[zone] = pressure_error(init, centers, p)
        native.append(p)
    delta = float(np.max(np.abs(np.sort(pressure) - np.sort(np.concatenate(native)))))
    if delta > init['pressure_abs_tol_pa']:
        raise ValueError('vof_static_saved_pressure_mismatch')
    return dict(**summary, operating=state, pressure_mode=init['pressure_mode'],
                native_max_error_pa=max(errors.values()), cff_distribution_error_pa=delta)
