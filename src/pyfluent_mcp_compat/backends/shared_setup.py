"""One SP0 setup/readback path for fresh cases, restarts and regional models."""
from __future__ import annotations

import hashlib
import math

from .measurements import configure_measurements
from .shared_boundaries import choice_node as _choice, same_value as _same, setting_node as _setting
from .shared_expressions import apply_named_expressions
from .shared_physics import _ensure_species_mixture, _flow_boundaries, _flow_models, energy_options


_PROPERTIES = {'density_kg_m3': 'density', 'viscosity_pa_s': 'viscosity',
               'thermal_conductivity_w_m_k': 'thermal_conductivity', 'specific_heat_j_kg_k': 'specific_heat'}


def scale_mesh(session, dimension, factor):
    scale = float(factor)
    if dimension not in (2, 3) or not math.isfinite(scale) or scale <= 0:
        raise ValueError('invalid coordinate scale or dimension')
    session.settings.mesh.scale(**{f'{axis}_scale': scale for axis in 'xyz'[:dimension]})
    return scale


def _mrf_vector(frame, vector, component, write, key):
    # Fluent 24.2 exposes reference-frame components as a ListObject of value nodes.
    native = getattr(frame, 'reference_frame_axis_' + component, None)
    if native is not None:
        if len(native) != 3:
            raise ValueError(f'{key}: expected three components')
        return [_setting(native[i].value, value, write, f'{key}[{i}]') for i, value in enumerate(vector)]
    node = getattr(frame, 'rotation_axis_' + component)
    if write:
        node.set_state(vector)
    return node.get_state()


def _zone_settings(settings):
    """Expand a frozen single-material operation without mutating its preview."""
    if 'materials' in settings:
        return settings
    material = settings['material']
    name = material['name']
    kind = 'mixture' if material.get('species') else 'fluid'
    return dict(settings, materials={name: dict(material, kind=kind)},
                cells={z: dict(kind='fluid', material=name) for z in settings['regions']},
                faces=settings['conditions'], interfaces={})


def _space(session, settings, dimension, write, observed):
    setup = session.settings.setup
    if write and settings.get('scale_factor') is not None:
        observed['scaled_factor'] = scale_mesh(session, dimension, settings['scale_factor'])
    if dimension != 2:
        return
    mode = settings['physics'].get('two_dim_space') or 'planar'
    space = 'two_dim_space' if 'material' in settings else 'space'
    observed[space] = _choice(setup.general.solver.two_dim_space, mode, write and mode == 'axisymmetric', space)
    if mode == 'planar':
        planar = settings.get('planar')
        key = 'reference_depth_m' if planar else 'depth'
        depth = planar['reference_depth_m'] if planar else 1.
        observed[key] = _setting(setup.reference_values.depth, depth, write and not planar, key)


def _mixture(session, physics, mat, write, observe):
    setup = session.settings.setup
    name, species = mat['name'], mat['species']
    reacting = physics.get('reactions') in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
    if write and not reacting:
        _ensure_species_mixture(session, setup, name, species, energy_enabled=bool(physics['energy']))
    fluid = setup.materials.mixture[name]
    observe(fluid.density.option, mat['density_law'], 'density_law')
    if mat.get('diffusivity_m2_s') is not None:
        observe(fluid.mass_diffusivity.option, 'constant-dilute-appx', 'diffusivity.option')
        observe(fluid.mass_diffusivity.value, mat['diffusivity_m2_s'], 'diffusivity_m2_s')
    if 'turbulent_schmidt' in physics:
        # SP0's Settings turbulent_schmidt selector is a UDF name, not the coefficient.
        _same('Schmidt UDF', 'none', session.rp_vars('udf/viscous/schmidt-fcn').strip('"'))
        value = physics['turbulent_schmidt']
        if write:
            session.rp_vars('species/sct', value)
        _same('species/sct', value, session.rp_vars('species/sct'))
    return fluid


def _sutherland(fluid, mat, observe):
    suth = mat.get('sutherland') or {}
    observe(fluid.viscosity.option, 'sutherland', 'viscosity_law')
    observe(fluid.viscosity.sutherland.option, suth.get('option', 'three-coefficient-method'), 'sutherland.option')
    observe(fluid.viscosity.sutherland.reference_viscosity, suth['reference_viscosity_pa_s'], 'sutherland.reference_viscosity')
    observe(fluid.viscosity.sutherland.reference_temperature, suth['reference_temperature_k'], 'sutherland.reference_temperature')
    observe(fluid.viscosity.sutherland.effective_temperature, suth['effective_temperature_k'], 'sutherland.effective_temperature')


def _wall_conditions(settings):
    conditions = dict(settings['faces'])
    for name, bc in settings['faces'].items():
        if 'shadow_owner' in bc:
            peer = settings.get('wall_shadows', {}).get(name)
            if not peer or peer in conditions:
                raise ValueError('missing_or_duplicate_wall_shadow:' + name)
            conditions[peer] = dict(kind='wall', owner=bc['shadow_owner'], shear_condition='no-slip',
                                    wall_motion='stationary')
    return conditions


def _verify_cells(setup, settings):
    for kind in ('fluid', 'solid'):
        expected = sorted(name for name, cell in settings['cells'].items() if cell['kind'] == kind)
        _same(kind + ' regions', expected, sorted(getattr(setup.cell_zone_conditions, kind).get_object_names()))


def configure_flow(session, settings, *, write):
    dimension = settings.get('dimension') or (settings.get('regional') or {}).get('dimension')
    if dimension is None:
        dimension = 2 if 'planar' in settings or settings['physics'].get('two_dim_space') == 'axisymmetric' else 3
    return configure_settings(session, settings, dimension, None, write=write)


def configure_settings(session, settings, dimension, guard, *, write):
    settings = _zone_settings(settings)
    setup = session.settings.setup
    _verify_cells(setup, settings)
    observed = {}

    def observe(node, expected, key):
        observed[key] = _setting(node, expected, write, key)

    def constant(node, value, key):
        select = _setting if 'material' in settings else _choice
        observed[key + '.option'] = select(node.option, 'constant', write, key + '.option')
        observe(node.value, value, key)

    def apply_property(node, value, key, *, material_obj=None):
        if not isinstance(value, dict):
            constant(node, value, key)
            return
        if value.get('model') == 'boussinesq':
            observed[key + '.option'] = _choice(node.option, 'boussinesq', write, key)
            observe(node.value, float(value['reference_density_kg_m3']), key + '.reference_density_kg_m3')
            if material_obj is not None:
                # Verified on live Fluent 24.2 SP0 (build 10192): node is `therm_exp_coeff`
                te = getattr(material_obj, 'therm_exp_coeff', None)
                if te is None:
                    raise ValueError(f'missing_therm_exp_coeff_node:{key}')
                constant(te, float(value['thermal_expansion_1_k']), key + '.thermal_expansion_1_k')
            op_temp = getattr(setup.general.operating_conditions, 'operating_temperature', None)
            if op_temp is None:
                raise ValueError(f'missing_operating_temperature_node:{key}')
            observe(op_temp, float(value['operating_temperature_k']), key + '.operating_temperature_k')
            return
        if value.get('model') != 'piecewise-linear':
            raise ValueError(f'unsupported_property_law:{key}')
        points = [[float(t), float(v)] for t, v in value['data']]
        observed[key + '.option'] = _choice(node.option, 'piecewise-linear', write, key)
        # Verified on live Fluent 24.2 SP0 (build 10192): `node.piecewise_linear.data_points`
        pwl_group = getattr(node, 'piecewise_linear', None)
        data_node = getattr(pwl_group, 'data_points', None) if pwl_group is not None else None
        if data_node is None:
            raise ValueError(f'unsupported_piecewise_linear_node:{key}')
        sp0_payload = [{'item': t, 'value': v} for t, v in points]
        if write:
            data_node.set_state(sp0_payload)
        actual = data_node.get_state()
        parsed_actual: list[list[float]] = []
        if not isinstance(actual, (list, tuple)) or len(actual) != len(points):
            raise ValueError(f'{key}: piecewise-linear readback mismatch: expected {points!r}, got {actual!r}')
        for row, exp in zip(actual, points):
            if isinstance(row, dict) and 'item' in row and 'value' in row:
                a_t, a_v = row['item'], row['value']
            elif isinstance(row, (list, tuple)) and len(row) == 2:
                a_t, a_v = row[0], row[1]
            else:
                raise ValueError(f'{key}: piecewise-linear readback mismatch: expected {points!r}, got {actual!r}')
            if not _same_float(a_t, exp[0]) or not _same_float(a_v, exp[1]):
                raise ValueError(f'{key}: piecewise-linear readback mismatch: expected {points!r}, got {actual!r}')
            parsed_actual.append([float(a_t), float(a_v)])
        observed[key] = parsed_actual

    def _same_float(a, b):
        return (isinstance(a, (int, float)) and not isinstance(a, bool)
                and math.isfinite(float(a)) and math.isfinite(float(b))
                and abs(float(a) - float(b)) <= max(1e-12, 1e-9 * max(abs(float(a)), abs(float(b)))))

    physics = settings['physics']
    if guard:
        guard()
    _space(session, settings, dimension, write, observed)
    mixture = next((m for m in settings['materials'].values() if m.get('species')), {})
    species = mixture.get('species', [])
    if physics['solver'] != 'conduction':
        _flow_models(setup, physics, species, observe, mixture_material=mixture.get('fluent_database_mixture'))
        if physics.get('gravity_m_s2') is not None:
            gravity = setup.general.operating_conditions.gravity
            observe(gravity.enable, True, 'gravity.enable')
            vec = [float(g) for g in physics['gravity_m_s2']]
            if write:
                gravity.components.set_state(vec)
            actual_g = gravity.components.get_state()
            if (not isinstance(actual_g, (list, tuple)) or len(actual_g) != len(vec)
                    or any(not _same_float(a, b) for a, b in zip(actual_g, vec))):
                raise ValueError(f'gravity.components readback mismatch: expected {vec!r}, got {actual_g!r}')
            observed['gravity.components'] = [float(x) for x in actual_g]
    else:
        observe(setup.general.solver.time, 'steady', 'time')
    observe(setup.models.energy.enabled, physics['energy'], 'energy')
    if physics.get('radiation') in ('p1', 'do'):
        rad_model = 'p1' if physics['radiation'] == 'p1' else 'discrete-ordinates'
        observe(setup.models.radiation.model, rad_model, 'radiation')
    if physics['solver'] == 'conduction':
        eq = session.settings.solution.controls.equations
        desired = {k: (k == 'temperature') for k in eq.get_state()}
        if 'temperature' not in desired:
            raise ValueError('missing_temperature_equation')
        if write and eq.get_state() != desired:
            eq.set_state(desired)
        _same('conduction.equations', desired, eq.get_state())
        observed['conduction.equations'] = dict(eq.get_state())
    for role, mat in sorted(settings['materials'].items()):
        if guard:
            guard()
        prefix = '' if 'material' in settings else f'materials.{role}.'
        if mat['kind'] == 'mixture':
            material = _mixture(session, physics, mat, write, observe)
        else:
            group = getattr(setup.materials, mat['kind'])
            if write and mat['name'] not in group.get_object_names():
                group.create(mat['name'])
            material = group[mat['name']]
        ideal_gas = mat.get('density_law') == 'ideal-gas'
        sutherland = mat.get('viscosity_law') == 'sutherland'
        if ideal_gas and mat['kind'] != 'mixture':
            observe(material.density.option, 'ideal-gas', prefix + 'density_law')
            if mat.get('molecular_weight_kg_kmol') is not None:
                constant(material.molecular_weight, mat['molecular_weight_kg_kmol'], prefix + 'molecular_weight_kg_kmol')
        if sutherland:
            _sutherland(material, mat, observe)
        for prop, attr in _PROPERTIES.items():
            if mat.get(prop) is None or (attr == 'density' and (ideal_gas or mat['kind'] == 'mixture')):
                continue
            if attr == 'viscosity' and sutherland:
                continue
            if attr in ('specific_heat', 'thermal_conductivity') and not physics['energy']:
                continue
            apply_property(getattr(material, attr), mat[prop], prefix + prop, material_obj=material)
    if settings.get('named_expressions'):
        apply_named_expressions(
            session,
            settings['named_expressions'],
            write=write,
            guard=guard,
            observed=observed,
        )
    for name, config in settings['cells'].items():
        if guard:
            guard()
        cell = getattr(setup.cell_zone_conditions, config['kind'])[name]
        # After VOF activation the mixture has no single material. Check the saved phase threads separately.
        if write or not settings.get('vof'):
            observe(cell.general.material, config['material'], name + '.material')
        else:
            cell = cell.phase['mixture']
        if config.get('porous') is not None:
            porous_cfg = config['porous']
            # Verified on live Fluent 24.2 SP0 (build 10192): `cell.porous_zone.porous` + dict entries
            p_node = getattr(cell, 'porous_zone', None)
            if p_node is None or getattr(p_node, 'porous', None) is None:
                raise ValueError(f'{name}: missing native porous_zone settings node')
            observe(p_node.porous, True, name + '.porous.enable')
            if porous_cfg.get('laminar_zone') is not None:
                observe(cell.general.laminar, bool(porous_cfg['laminar_zone']), name + '.porous.laminar')
            for p_field, p_attr in (('viscous_resistance_1_m2', 'viscous_resistance'),
                                    ('inertial_resistance_1_m', 'inertial_resistance')):
                vec = [float(x) for x in porous_cfg[p_field]]
                sub_node = getattr(p_node, p_attr)
                sp0_vec = [{'option': 'value', 'value': x} for x in vec]
                if write:
                    sub_node.set_state(sp0_vec)
                actual_p = sub_node.get_state()
                if not isinstance(actual_p, (list, tuple)) or len(actual_p) < len(vec):
                    raise ValueError(f'{name}.porous.{p_field} readback mismatch: expected {vec!r}, got {actual_p!r}')
                parsed_vec: list[float] = []
                for idx_c, item in enumerate(actual_p):
                    val = item['value'] if isinstance(item, dict) and 'value' in item else item
                    if idx_c < len(vec):
                        if not _same_float(val, vec[idx_c]):
                            raise ValueError(f'{name}.porous.{p_field} readback mismatch: expected {vec!r}, got {actual_p!r}')
                        parsed_vec.append(float(val))
                    elif not _same_float(val, 0.0):
                        # Fluent 24.2 SP0 pads 2D inertial_resistance with a 3rd zero component
                        raise ValueError(f'{name}.porous.{p_field} unexpected trailing component: {actual_p!r}')
                observed[f'{name}.porous.{p_field}'] = parsed_vec
        if config.get('mrf') is not None:
            mrf_cfg = config['mrf']
            rf = getattr(cell, 'reference_frame', None)
            if rf is None:
                raise ValueError(f'{name}: missing native reference_frame settings node')
            observe(rf.frame_motion, True, name + '.mrf.enable')
            observe(rf.mrf_omega.value, float(mrf_cfg['omega_rad_s']), name + '.mrf.omega_rad_s')
            for vec_key, component in (('origin_m', 'origin'), ('axis', 'direction')):
                vec = [float(x) for x in mrf_cfg[vec_key]]
                actual_v = _mrf_vector(rf, vec, component, write, f'{name}.mrf.{vec_key}')
                if (not isinstance(actual_v, (list, tuple)) or len(actual_v) != 3
                        or any(not _same_float(a, b) for a, b in zip(actual_v, vec))):
                    raise ValueError(f'{name}.mrf.{vec_key} readback mismatch: expected {vec!r}, got {actual_v!r}')
                observed[f'{name}.mrf.{vec_key}'] = [float(x) for x in actual_v]
        if 'power_density_w_m3' not in config:
            continue
        power = config['power_density_w_m3']
        if 'udf' in settings:
            from .regional_udf import bind_sources
            bind_sources(cell, name, power, settings['udf'], observed, write)
            continue
        observe(cell.sources.enable, power is not None, name + '.sources')
        if power is not None:
            terms = cell.sources.terms
            if 'energy' not in terms.get_object_names():
                raise ValueError(f'{name}: missing energy source term: {terms.get_object_names()}')
            energy = terms['energy']
            if write:
                energy.resize(size=1)
            _same(name + '.energy_sources', 1, energy.get_size())
            term = energy[0]
            observe(term.option, 'value', name + '.source_option')
            observe(term.value, power, name + '.power_density_w_m3')
    if physics.get('viscous_heating'):
        observed['energy_options'] = energy_options(setup.models, write=write)
    _flow_boundaries(setup, physics, _wall_conditions(settings), species, write, observe, observed,
                     dimension=dimension, cells=settings['cells'], guard=guard, vof=bool(settings.get('vof')) and not write)
    if settings.get('reference_values') or settings.get('measurements'):
        observed.update(
            configure_measurements(
                session,
                settings.get('measurements'),
                reference_values=settings.get('reference_values'),
                write=write,
            )
        )
    if settings.get('periodic_pairs'):
        periodic_group = getattr(setup.boundary_conditions, 'periodic', None)
        if periodic_group is None:
            raise ValueError('missing_periodic_boundary_conditions_node')
        live_periodic = set(periodic_group.get_object_names())
        for role, pair in sorted(settings['periodic_pairs'].items()):
            pz = pair['zone']
            if pz not in live_periodic:
                raise ValueError(f'missing_periodic_zone:{role}:{pz}')
            observed[f'periodic.{role}.zone'] = pz
            p_obj = periodic_group[pz]
            p_type_node = getattr(p_obj, 'type', None) or getattr(p_obj, 'periodic_type', None)
            if p_type_node is not None and hasattr(p_type_node, 'get_state'):
                obs_raw = p_type_node.get_state()
                obs_type = obs_raw.get('option', obs_raw) if isinstance(obs_raw, dict) else obs_raw
                if str(obs_type).lower() != pair['periodic_type']:
                    raise ValueError(f'periodic_type_mismatch:{role}:{obs_type}')
                observed[f'periodic.{role}.type'] = str(obs_type).lower()
    for name, contact in settings['interfaces'].items():
        if contact['kind'] != 'thermal-contact':
            continue
        if guard:
            guard()
        role = contact['role']
        prefix = 'interface.' + role
        iw = (settings.get('interface_walls') or {}).get(role)
        side_a = iw['a'] if iw else name
        side_b = iw['b'] if iw else contact['shadow']
        r_th = float(contact.get('resistance_m2_k_w') or 0.)
        mat_name = 'omp_rc_' + hashlib.sha256(role.encode()).hexdigest()[:12]
        if r_th > 0:
            mats = setup.materials.solid
            if write and mat_name not in mats.get_object_names():
                mats.create(mat_name)
            constant(mats[mat_name].thermal_conductivity, 1.0, prefix + '.rc_material_k')
        # Set the contact law on side A only; Fluent couples the shadow side automatically.
        # Verify both sides afterwards without writing shadow wall_thickness independently.
        for side, wname in (('a', side_a), ('b', side_b)):
            key = prefix + '.' + side
            thermal = setup.boundary_conditions.wall[wname].thermal
            observed[key + '.thermal'] = _choice(thermal.thermal_condition, 'coupled', write, key)
            if side == 'a' and write:
                if r_th > 0:
                    thermal.material.set_state(mat_name)
                    thermal.wall_thickness.value.set_state(r_th)
            if r_th > 0:
                observed[key + '.material'] = _setting(thermal.material, mat_name, False, key + '.material')
                observed[key + '.wall_thickness'] = _setting(thermal.wall_thickness.value, r_th, False, key + '.wall_thickness')
            else:
                observe(thermal.wall_thickness.value, 0., key + '.wall_thickness')
            observe(thermal.heat_generation_rate.value, 0., key + '.heat_generation_rate')
    return observed
