"""SP0 setup-only qualification: bind the mesh, apply physics, reload and re-read."""
from __future__ import annotations

import hashlib
import math

import h5py

from omp_platform.post.cff_pair import _scalar
from omp_platform.post.connectivity import nci_zones, zone_ranges, zone_table
from omp_platform.post.contact import Contact, resolve_contacts
from omp_platform.security import resolve_confined_path
from omp_platform.store import sha256_file
from .steady import _choice, _flow_boundaries, _flow_models, _same, _setting


_FACE_TYPES = {'wall': 3, 'symmetry': 7, 'velocity-inlet': 10, 'pressure-inlet': 4, 'pressure-outlet': 5, 'mass-flow-inlet': 20}
_PROPERTIES = {'density_kg_m3': 'density', 'viscosity_pa_s': 'viscosity',
               'thermal_conductivity_w_m_k': 'thermal_conductivity', 'specific_heat_j_kg_k': 'specific_heat'}


def _topology(path, source, settings, *, initial=False):
    """Build all bindings and area integrals in one open of this immutable snapshot."""
    with h5py.File(path, 'r') as case:
        mesh = case['meshes/1']
        count = _scalar(mesh.attrs['cellCount'])
        if (_scalar(mesh.attrs['dimension']) != source['dimension'] or count <= 0
                or source.get('cell_count') not in (None, count)):
            raise ValueError('regional_mesh_size_mismatch')
        cells = zone_table(mesh, 'cells', ('id', 'zoneType', 'minId', 'maxId'))
        faces = zone_table(mesh, 'faces', ('id', 'zoneType', 'c0', 'c1', 'shadowZoneId'))
        spans = zone_ranges(mesh)
        walls = _bind_mesh(mesh, cells, faces, spans, count, settings, source.get('planar_depth_m', 1.), initial)
    return dict(cells=cells, faces=faces, cell_count=count), walls, spans


def _bind_mesh(mesh, cells, faces, spans, count, settings, depth, initial):
    cursor = 1
    for name, cell in sorted(cells.items(), key=lambda item: item[1]['minId']):
        if cell['minId'] != cursor or cell['maxId'] < cursor:
            raise ValueError('regional_cell_span_mismatch')
        cursor = cell['maxId'] + 1
    if cursor != count + 1:
        raise ValueError('incomplete_regional_cells')
    if cells.keys() != settings['cells'].keys():
        raise ValueError(f'regional_cell_coverage:{sorted(cells)}')
    contacts = []
    used = set()
    for name, bc in settings['faces'].items():
        face = faces[name]
        if (face['zoneType'] != _FACE_TYPES[bc['kind']] or face['c0'] != cells[bc['owner']]['id']
                or face['c1'] or face['shadowZoneId'] or bc['zone_id'] not in (None, face['id'])):
            raise ValueError('regional_boundary_mismatch:' + name)
        used.add(name)
    for name, binding in settings['interfaces'].items():
        face = faces[name]
        a, b = (cells[binding[key]]['id'] for key in ('owner', 'neighbour'))
        other = binding['shadow']
        if binding['kind'] == 'fluid-continuity':
            if face['zoneType'] != 2 or face['shadowZoneId'] or {face['c0'], face['c1']} != {a, b}:
                raise ValueError('regional_continuity_mismatch:' + name)
            used.add(name)
            continue
        if initial and binding['connection'] == 'nonconformal':
            for side, owner_id in ((face, a), (faces[other], b)):
                if (side['zoneType'] != 3 or side['c0'] != owner_id or side['c1'] or side['shadowZoneId']):
                    raise ValueError('nonconformal_source_zone_mismatch:' + name)
        else:
            contacts.append(Contact(binding['role'], name, other, a, b, binding['connection']))
        used.update((name, other))
    prepaired_nci = settings.get('mesh_interfaces_mode') == 'prepaired-nci'
    walls, _ = resolve_contacts(
        mesh, faces, spans, contacts, depth, expected=settings.get('interface_walls'), allow_extra_nci=prepaired_nci
    )
    for row in walls.values():
        used.update((row['a'], row['b']))
    for role, pair in (settings.get('periodic_pairs') or {}).items():
        pz, sz = pair['zone'], pair['shadow_zone']
        if pz not in faces:
            raise ValueError('regional_periodic_missing:' + role)
        # Fluent 24.2 SP0 Solver canonicalizes periodic shadow zones (zoneType=8) to '<primary>-shadow'
        # upon read_case() while preserving exact face zone ID and bidirectional shadowZoneId.
        if sz not in faces and (pz + '-shadow') in faces and faces[pz + '-shadow']['id'] == faces[pz]['shadowZoneId']:
            sz = pz + '-shadow'
        if sz not in faces:
            raise ValueError('regional_periodic_missing:' + role)
        fa, fb = faces[pz], faces[sz]
        owner_id = cells[pair['owner']]['id']
        if (fa['c0'] != owner_id or fb['c0'] != owner_id
                or fa['shadowZoneId'] != fb['id'] or fb['shadowZoneId'] != fa['id']
                or {fa['zoneType'], fb['zoneType']} - {8, 12}):
            raise ValueError('regional_periodic_mismatch:' + role)
        used.update((pz, sz))
    ids = {c['id'] for c in cells.values()}
    nci = set(nci_zones(mesh, spans)) if prepaired_nci else set()
    face_by_id = {f['id']: f for f in faces.values()} if prepaired_nci else {}
    for name in faces.keys() - used:
        face = faces[name]
        if prepaired_nci:
            if face['zoneType'] == 24 and face['c0'] in ids and face['c1'] == 0 and face['shadowZoneId'] == 0:
                continue
            if name in nci and face['c0'] in ids:
                sh_id = face['shadowZoneId']
                if sh_id == 0:
                    continue
                peer = face_by_id.get(sh_id)
                if peer is not None and peer['c0'] in ids and peer['shadowZoneId'] == face['id']:
                    continue
        if (face['zoneType'] != 2 or face['c0'] != face['c1'] or face['c0'] not in ids or face['shadowZoneId']):
            raise ValueError('undeclared_regional_face:' + name)
    return walls


def _verify_cells(setup, settings):
    for kind in ('fluid', 'solid'):
        expected = sorted(name for name, cell in settings['cells'].items() if cell['kind'] == kind)
        _same(kind + ' regions', expected, sorted(getattr(setup.cell_zone_conditions, kind).get_object_names()))


def _settings(session, settings, dimension, guard, *, write):
    setup = session.settings.setup
    _verify_cells(setup, settings)
    observed = {}

    def observe(node, expected, key):
        observed[key] = _setting(node, expected, write, key)

    def constant(node, value, key):
        observed[key + '.option'] = _choice(node.option, 'constant', write, key)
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
    if physics['solver'] == 'pressure-based':
        _flow_models(setup, physics, [], observe)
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
    if dimension == 2:
        observed['space'] = _choice(setup.general.solver.two_dim_space, 'planar', False, 'space')
        observe(setup.reference_values.depth, 1., 'depth')
    for role, mat in sorted(settings['materials'].items()):
        if guard:
            guard()
        group = getattr(setup.materials, mat['kind'])
        if write and mat['name'] not in group.get_object_names():
            group.create(mat['name'])
        material = group[mat['name']]
        for prop, attr in _PROPERTIES.items():
            if prop in mat:
                apply_property(getattr(material, attr), mat[prop], f'materials.{role}.{prop}', material_obj=material)
    if settings.get('named_expressions'):
        ne = setup.named_expressions
        existing_ne = set(ne.get_object_names())
        for expr_name, expr_cfg in sorted(settings['named_expressions'].items()):
            if guard:
                guard()
            defn = expr_cfg['definition'] if isinstance(expr_cfg, dict) else str(expr_cfg)
            if write:
                if expr_name not in existing_ne:
                    ne.create(expr_name)
                    existing_ne.add(expr_name)
                ne[expr_name].definition.set_state(defn)
            actual_def = ne[expr_name].definition.get_state()
            if actual_def != defn:
                raise ValueError(f'named_expression.{expr_name}: expected {defn!r}, observed {actual_def!r}')
            observed[f'named_expression.{expr_name}'] = actual_def
    for name, config in settings['cells'].items():
        if guard:
            guard()
        cell = getattr(setup.cell_zone_conditions, config['kind'])[name]
        observe(cell.general.material, config['material'], name + '.material')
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
            for vec_key, attr in (('origin_m', 'rotation_axis_origin'), ('axis', 'rotation_axis_direction')):
                vec = [float(x) for x in mrf_cfg[vec_key]]
                node = getattr(rf, attr)
                if write:
                    node.set_state(vec)
                actual_v = node.get_state()
                if (not isinstance(actual_v, (list, tuple)) or len(actual_v) != 3
                        or any(not _same_float(a, b) for a, b in zip(actual_v, vec))):
                    raise ValueError(f'{name}.mrf.{vec_key} readback mismatch: expected {vec!r}, got {actual_v!r}')
                observed[f'{name}.mrf.{vec_key}'] = [float(x) for x in actual_v]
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
    ports = {}
    for name, bc in settings['faces'].items():
        if guard:
            guard()
        if bc['kind'] != 'wall':
            ports[name] = bc
            continue
        wall = setup.boundary_conditions.wall[name]
        if settings['cells'][bc['owner']]['kind'] == 'fluid':
            mom = wall.momentum
            velocity = bc.get('wall_velocity_m_s', [0.0] * dimension)
            moving = any(velocity)
            _choice(mom.shear_condition, 'No Slip', write, name + '.shear')
            observed[name + '.shear'] = 'No Slip'
            observed[name + '.wall_motion'] = _choice(
                mom.wall_motion, 'Moving Wall' if moving else 'Stationary Wall', write, name + '.wall_motion')
            if moving:
                observed[name + '.components'] = _setting(mom.components, True, write, name + '.components')
                rows = mom.velocity_components
                if write and rows.get_size() != len(velocity):
                    rows.resize(size=len(velocity))
                _same(name + '.velocity_count', len(velocity), rows.get_size())
                for axis, component in enumerate(velocity):
                    observed[f'{name}.velocity_{axis}'] = _setting(rows[axis].value, component, write, f'{name}.velocity_{axis}')
        if not physics['energy']:
            continue
        thermal = wall.thermal
        if 'temperature_k' in bc:
            mode, fields = 'temperature', {'temperature': 'temperature_k'}
        elif 'heat_flux_w_m2' in bc:
            mode, fields = 'heat flux', {'heat_flux': 'heat_flux_w_m2'}
        else:
            mode = 'convection'
            fields = {'heat_transfer_coeff': 'heat_transfer_coefficient_w_m2_k', 'free_stream_temp': 'ambient_temperature_k'}
        observed[name + '.thermal'] = _choice(thermal.thermal_condition, mode, write, name)
        for attr, field in fields.items():
            observe(getattr(thermal, attr).value, bc[field], name + '.' + field)
    _flow_boundaries(setup, physics, ports, [], write, observe, observed)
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


def setup_case(session, plan, run, guard, native_check):
    source = plan.spec_ir.extras['source']
    base_settings = plan.ops[1].params
    root = resolve_confined_path(run/'setup'/'physics'/guard.tx_id, [run])
    guard()
    root.mkdir(exist_ok=False, parents=True)
    before, paired, configured = root/'loaded.cas.h5', root/'paired.cas.h5', root/'configured.cas.h5'
    _verify_cells(session.settings.setup, base_settings)
    evidence = {}
    if profile := plan.ops[0].params.get('mesh_profile'):
        from .meshing import quality_reports
        from omp_platform.meshing import evaluate_mesh_quality
        from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
        metrics = quality_reports(session, root)
        metrics['min_cell_volume'] = native_check['minimum_volume']
        gate = evaluate_mesh_quality(metrics, profile=profile)
        if gate['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError(f'regional_mesh_quality_failed:{metrics}')
        evidence['regional_mesh_quality'] = dict(metrics=metrics, gate=gate,
            native_report_sha256=sha256_file(root/'native-quality.trn'), native_ranges_sha256=sha256_file(root/'ranges.json'))
        guard()
    session.settings.file.write_case(file_name=str(before))
    nonconformal = [(n, c) for n, c in sorted(base_settings['interfaces'].items())
                    if c['kind'] == 'thermal-contact' and c['connection'] == 'nonconformal']
    topology, interface_walls, _ = _topology(before, source, base_settings, initial=bool(nonconformal))
    if nonconformal:
        mesh_interfaces = session.settings.setup.mesh_interfaces
        for _, c in nonconformal:
            if (base_settings['cells'][c['owner']]['kind'] == 'solid'
                    and base_settings['cells'][c['neighbour']]['kind'] == 'solid'):
                mesh_interfaces.enforce_coupled_wall_between_solids.set_state(True)
                if mesh_interfaces.enforce_coupled_wall_between_solids.get_state() is not True:
                    raise ValueError('enforce_coupled_wall_between_solids_failed')
        for name, c in nonconformal:
            guard()
            prefix = 'ompnc' + hashlib.sha256(c['role'].encode()).hexdigest()[:10]
            mesh_interfaces.create_manually(name=prefix, zone_list_1=[name], zone_list_2=[c['shadow']])
        mi = mesh_interfaces.interface
        for mi_name in mi.get_object_names():
            obj = mi[mi_name]
            if 'coupled' in obj.child_names and obj.coupled.is_active() and obj.coupled.get_state() is False:
                obj.coupled.set_state(True)
        guard()
        session.settings.file.write_case(file_name=str(paired))
        topology, interface_walls, _ = _topology(paired, source, base_settings)
    settings = dict(base_settings, interface_walls=interface_walls)
    if 'regional' in settings:
        settings['regional'] = dict(settings['regional'], interface_walls=interface_walls)
    if 'udf' in settings:
        from .regional_udf import compile_and_load
        evidence['udf_build'] = compile_and_load(session, run, plan.spec_ir.extras, guard)
    initial = _settings(session, settings, source['dimension'], guard, write=True)
    guard()
    session.settings.file.write_case(file_name=str(configured))
    digest = sha256_file(configured)
    reloaded_topology, _, _ = _topology(configured, source, settings)
    if reloaded_topology != topology:
        raise ValueError('regional_topology_changed')
    guard()
    if 'udf' in settings:
        from omp_platform.tx.udf import verify_library
        verify_library(run, plan.spec_ir.extras, evidence['udf_build'])
    session.settings.file.read_case(file_name=str(configured))
    final = _settings(session, settings, source['dimension'], guard, write=False)
    if initial != final:
        diff = {k: (initial.get(k), final.get(k)) for k in initial.keys() | final.keys()
                if initial.get(k) != final.get(k)}
        raise ValueError(f'regional_settings_changed_on_reload:{diff}')
    # Verified on live Fluent 24.2 SP0: interior surface-massflowrate is positive INTO c0 (c1 -> c0),
    # matching the inward-positive boundary flux convention.
    continuity_signs = {
        binding['role']: (1 if topology['faces'][name]['c0'] == topology['cells'][binding['owner']]['id'] else -1)
        for name, binding in base_settings['interfaces'].items()
        if binding['kind'] == 'fluid-continuity'
    }
    return dict(regional_topology_verified=True, regional_settings_verified=True, regional_case_reloaded=True,
                configured_case_sha256=digest, regional_topology=topology, regional_settings=final,
                interface_walls=interface_walls, continuity_signs=continuity_signs, **evidence)
