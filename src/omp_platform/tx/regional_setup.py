"""Compile regional setup and monitored thermal qualification without flattening region roles."""
from __future__ import annotations

import math

from .execution_plan import attach_reports, compile_schedule
from .vof_probe import PROBES
from .case_spec_ir import CompiledTransactionPlan, PatchOp, UnsupportedRoute, regional_execution_issue
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


def setup_issues(spec):
    if spec.get('execution') not in ('regional_setup', 'regional_solve'):
        return [regional_execution_issue()]
    issues = []

    def reject(field, code, message):
        issues.append(dict(field=field, code=code, message=message))

    source = spec['source']
    has_cad_mesh = spec.get('mesh') is not None and source['kind'] == 'cad'
    mm_mesh = (source['kind'] == 'mesh' and source.get('rel_path', '').lower().endswith('.msh.h5')
               and source['coord_unit'] == 'mm' and source.get('scale_factor') == .001)
    if not has_cad_mesh and not mm_mesh and (source['kind'] not in ('mesh', 'case')
                                            or source['coord_unit'] != 'm' or source.get('scale_factor') not in (None, 1.)):
        reject('source', 'regional_mesh_required', 'Supply an SI Fluent mesh, a millimetre .msh.h5 with scale_factor=0.001, or CAD with mesh recipe')
    if 'udf' in spec:
        from .udf import validated_hooks
        validated_hooks(spec)
    if source['dimension'] == 2 and source['reference_depth_m'] != 1:
        reject('source.reference_depth', 'regional_unit_depth', 'Use 1 m Fluent reference depth and declare the physical planar depth')
    if not all(spec['resource_limits'].get(k) for k in ('max_wall_seconds', 'min_free_disk_gb')):
        reject('resources', 'missing_resource_limits', 'Specify a wall-time budget and free disk floor')
    names = set()
    for role, mat in spec['materials'].items():
        if mat['name'] in names:
            reject('materials.' + role, 'duplicate_material_name', 'Use distinct solver names or share a material role')
        names.add(mat['name'])
        for key, value in mat.items():
            if isinstance(value, dict):
                rows = value.get('data')
                valid_pwl = (
                    value.get('model') == 'piecewise-linear'
                    and isinstance(rows, list)
                    and len(rows) >= 2
                    and all(
                        isinstance(row, (list, tuple))
                        and len(row) == 2
                        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 for v in row)
                        for row in rows
                    )
                    and all(rows[i][0] < rows[i + 1][0] for i in range(len(rows) - 1))
                )
                valid_boussinesq = (
                    key == 'density_kg_m3'
                    and value.get('model') == 'boussinesq'
                    and all(
                        isinstance(value.get(f), (int, float))
                        and not isinstance(value.get(f), bool)
                        and math.isfinite(float(value.get(f)))
                        and float(value.get(f)) > 0
                        for f in ('reference_density_kg_m3', 'thermal_expansion_1_k', 'operating_temperature_k')
                    )
                )
                if not (valid_pwl or valid_boussinesq):
                    reject(
                        f'materials.{role}.{key}',
                        'unsupported_property_law',
                        'Only constant SI properties, piecewise-linear tables, or Boussinesq density can be applied',
                    )
    for role, face in spec['interfaces'].items():
        binding = spec['interface_bindings'][role]
        if face['kind'] == 'thermal-contact':
            if binding['connection'] not in ('conformal', 'nonconformal'):
                reject('interfaces.' + role, 'unsupported_connection', 'Only conformal or nonconformal connection is supported')
            if not binding.get('shadow_zone') or binding['shadow_zone'] == binding['zone']:
                reject('interfaces.' + role, 'shadow_binding_required', 'Bind both distinct sides of the contact explicitly')
        elif binding['connection'] != 'conformal':
            reject('interfaces.' + role, 'nonconformal_continuity_unverified', 'Nonconformal pairing is qualified only for thermal-contact')
    for role, src in spec['sources'].items():
        if src['kind'] != 'energy':
            reject('sources.' + role, 'unsupported_source', 'Only constant volumetric energy sources can be applied')
    if spec['execution'] == 'regional_solve':
        if not spec.get('solution'):
            reject('solution', 'missing_schedule', 'A frozen monitored solution is required')
        fluid_roles = [role for role, region in spec['regions'].items() if region['kind'] == 'fluid']
        closed = bool(fluid_roles) and all(bc['kind'] in ('wall', 'symmetry') for bc in spec['boundaries'].values())
        if not closed and fluid_roles:
            if spec.get('mesh_interfaces_mode') == 'prepaired-nci':
                ports = {bc['kind'] for bc in spec['boundaries'].values() if bc['region'] in set(fluid_roles)}
                if not any(k.endswith('-inlet') for k in ports) or 'pressure-outlet' not in ports:
                    reject(
                        'regions.' + min(fluid_roles),
                        'unbalanced_flow_path',
                        'Pre-paired NCI fluid assembly requires an inlet and pressure outlet',
                    )
            else:
                # Connected fluid regions coupled by conformal fluid-continuity share inlet/outlet flux closure.
                adj: dict[str, set[str]] = {role: set() for role in fluid_roles}
                for role, face in spec['interfaces'].items():
                    if face['kind'] == 'fluid-continuity' and spec['interface_bindings'][role]['connection'] == 'conformal':
                        a, b = face['region_a'], face['region_b']
                        if a in adj and b in adj:
                            adj[a].add(b)
                            adj[b].add(a)
                seen: set[str] = set()
                for start in sorted(fluid_roles):
                    if start in seen:
                        continue
                    comp: set[str] = set()
                    stack = [start]
                    while stack:
                        cur = stack.pop()
                        if cur in comp:
                            continue
                        comp.add(cur)
                        stack.extend(adj[cur] - comp)
                    seen.update(comp)
                    ports = {bc['kind'] for bc in spec['boundaries'].values() if bc['region'] in comp}
                    if spec.get('vof'):
                        if 'pressure-outlet' not in ports or len(comp) != len(fluid_roles):
                            reject('regions.' + min(comp), 'vof_vent_disconnected',
                                   'Every VOF fluid region must be connected to the pressure vent')
                    elif not any(k.endswith('-inlet') for k in ports) or 'pressure-outlet' not in ports:
                        reject(
                            'regions.' + min(comp),
                            'unbalanced_flow_path',
                            'Each open fluid component needs an inlet and pressure outlet; closed loops have none',
                        )
        limits = spec.get('tolerances') or spec.get('balance_limits') or {}
        if closed and 'closed_section_abs_tol_kg_s' not in limits:
            reject('acceptance.closed_section_abs_tol_kg_s', 'missing_closed_loop_limit',
                   'Closed fluid loops require absolute cross-section tolerance')
        for name, obs in spec.get('metrics', {}).items():
            target_binding = spec['interface_bindings'].get(obs['role'], {}) if obs['scope'] == 'interface' else {}
            if (obs['scope'] == 'interface' and obs['field'] == 'temperature_k'
                    and target_binding.get('connection') == 'nonconformal'):
                reject('metrics.' + name, 'nonconformal_interface_temp_monitor_unsupported',
                       'Fluent native surface reports do not support sliding interface zones; monitor region/boundary temperatures and interface heat_rate_w, and read side temperatures from the CFF audit')
            if closed and obs['scope'] == 'boundary' and obs['field'] in ('mass_flow_kg_s', 'pressure_pa'):
                reject('metrics.' + name, 'unclosed_boundary_metric', 'Closed loops have no open flow ports')
            if spec['physics']['solver'] == 'conduction' and obs['field'] in ('pressure_pa', 'speed_m_s', 'mass_flow_kg_s'):
                reject('metrics.' + name, 'unsupported_conduction_metric', 'Solid conduction metrics cannot observe flow fields')
        limits = spec.get('tolerances', spec.get('balance_limits', {}))
        if 'energy_balance_rel_tol' in limits and 'energy_reference_w' not in limits:
            reject('acceptance.energy_reference_w', 'missing_energy_reference', 'Relative thermal balances require a positive frozen watt reference')
    return issues


def regional_precheck(spec, patch, areas):
    issues = setup_issues(spec)
    if isinstance(patch, dict) and patch == {'build_mesh': True} and spec.get('mesh') is not None:
        if areas:
            issues.append(dict(field='patch', code='regional_patch_forbidden', message='build_mesh does not accept boundary areas'))
        return dict(overall_verdict=Verdict.BLOCKED.value if issues else MECHANICAL_MAX_VERDICT.value,
                    checks=[dict(check='execution_route', verdict=Verdict.BLOCKED.value, reason=i['code']) for i in issues],
                    repairs=issues)
    if spec.get('vof') and spec['physics']['time_mode'] == 'transient' and patch != {'solve_spec': True}:
        issues.append(dict(field='physics.time_mode', code='transient_vof_preview_only',
                           message='Transient VOF supports offline solve_spec preview only'))
    key = 'solve_spec' if spec.get('execution') == 'regional_solve' else 'regional_setup'
    if (spec.get('vof') and 'study_point' not in spec and not spec.get('mesh')
            and isinstance(patch, dict) and len(patch) == 1 and patch.keys() & (PROBES | {'initialize_vof'})):
        key = next(iter(patch))
    if not isinstance(patch, dict) or patch.keys() != {key} or patch[key] is not True or areas:
        issues.append(dict(field='patch', code='regional_patch_forbidden', message=f'Only {key}: true without area overrides is supported'))
    return dict(overall_verdict=Verdict.BLOCKED.value if issues else MECHANICAL_MAX_VERDICT.value,
                checks=[dict(check='execution_route', verdict=Verdict.BLOCKED.value, reason=i['code']) for i in issues],
                repairs=issues)


def regional_contract(spec):
    """Same SI measurement contract for online sampling and offline replay."""
    contract = {key: spec[key] for key in ('regions', 'region_bindings', 'boundaries', 'bindings', 'interfaces',
                                          'interface_bindings', 'metrics', 'sources')}
    contract['tolerances'] = spec['tolerances'] if 'tolerances' in spec else spec['balance_limits']
    contract['dimension'] = spec['source']['dimension']
    if spec.get('vof'):
        contract['vof'] = spec['vof']
    if not spec.get('physics', {}).get('energy', True):
        contract['energy_enabled'] = False
    monitored = {name: entry for name, entry in spec.get('measurements', {}).items() if 'absolute_tol' in entry}
    if monitored:
        contract['measurement_monitors'] = monitored
    if 'engineering' in spec:
        contract['engineering'] = spec['engineering']
    if spec['source'].get('integral_scale', 1.) != 1.:
        contract['integral_scale'] = spec['source']['integral_scale']
    contract['heat_basis'] = 'sp0_without_sources' if spec['sources'] else 'sp0_source_free'
    if spec.get('periodic_pairs'):
        contract['periodic_pairs'] = spec['periodic_pairs']
    if spec.get('mesh_interfaces_mode'):
        contract['mesh_interfaces_mode'] = spec['mesh_interfaces_mode']
    return contract


def compile_setup(ir, patch, registered_source, areas):
    spec = ir.extras
    pre = regional_precheck(spec, patch, areas)
    if pre['repairs']:
        raise UnsupportedRoute(pre['repairs'])
    if patch.keys() & PROBES:
        from .vof_probe import operations
        ops = operations(spec, next(iter(patch)))
        return CompiledTransactionPlan(ir, dict(patch), ops, dict(vof_checks_verified=True), pre, {})
    if not registered_source:
        raise ValueError('regional setup requires a registered mesh or CAD source')
    source = spec['source']
    if patch == {'build_mesh': True}:
        params = dict(
            recipe=spec['mesh'],
            source_path=registered_source,
            sha256=source['sha256'],
            zones={r: b['zone'] for r, b in spec['bindings'].items()},
            kinds={r: b['kind'] for r, b in spec['boundaries'].items()},
            regions=sorted(spec['region_bindings'].values()),
        )
        return CompiledTransactionPlan(ir, dict(patch), [PatchOp('build_mesh', 0, params)],
                                       {'input_sha256': source['sha256']}, pre, {})
    load = dict(source_path=registered_source, sha256=source['sha256'], dimension=source['dimension'])
    if source['kind'] == 'mesh' and source['coord_unit'] == 'mm':
        load['verify_scale_to_m'] = source['scale_factor']
    if spec.get('mesh_profile'):
        load['mesh_profile'] = spec['mesh_profile']
    cells, faces, interfaces = {}, {}, {}
    for role, region in sorted(spec['regions'].items()):
        zone = spec['region_bindings'][role]
        values = [src['power_density_w_m3'] for src in spec['sources'].values() if src['region'] == role]
        try:
            power = math.fsum(values) if values else None
        except OverflowError as exc:
            raise ValueError(f'nonfinite regional power density: {role}') from exc
        cells[zone] = dict(kind=region['kind'], material=spec['materials'][region['material']]['name'],
                           power_density_w_m3=power, porous=region.get('porous'), mrf=region.get('mrf'))
    for role, bc in sorted(spec['boundaries'].items()):
        binding = spec['bindings'][role]
        faces[binding['zone']] = dict(bc, owner=spec['region_bindings'][bc['region']], zone_id=binding['zone_id'])
        if bc.get('shadow_region'):
            faces[binding['zone']]['shadow_owner'] = spec['region_bindings'][bc['shadow_region']]
        if bc['kind'] == 'mass-flow-inlet' and source.get('integral_scale', 1.) != 1.:
            rate = bc['mass_flow_kg_s'] / source['integral_scale']
            if not 0 < rate < math.inf:
                raise ValueError('invalid_unit_depth_inlet_rate')
            faces[binding['zone']]['mass_flow_kg_s'] = rate
    for role, contact in sorted(spec['interfaces'].items()):
        binding = spec['interface_bindings'][role]
        interfaces[binding['zone']] = dict(kind=contact['kind'], shadow=binding.get('shadow_zone'),
            connection=binding['connection'], role=role,
            resistance_m2_k_w=contact.get('contact_resistance_m2_k_w') if contact['kind'] == 'thermal-contact' else None,
            owner=spec['region_bindings'][contact['region_a']], neighbour=spec['region_bindings'][contact['region_b']])
    settings = dict(physics=spec['physics'], materials=spec['materials'], cells=cells, faces=faces, interfaces=interfaces)
    if spec.get('periodic_pairs'):
        settings['periodic_pairs'] = {
            role: dict(pair, owner=spec['region_bindings'][pair['region']])
            for role, pair in sorted(spec['periodic_pairs'].items())
        }
    if spec.get('mesh_interfaces_mode'):
        settings['mesh_interfaces_mode'] = spec['mesh_interfaces_mode']
    if spec.get('vof'):
        settings['vof'] = spec['vof']
    if 'initialize_vof' not in patch:
        attach_reports(settings, spec)
    if 'udf' in spec:
        from .udf import library_name, validated_hooks
        settings['udf'] = dict(spec['udf'], library=library_name(spec), hooks=validated_hooks(spec))
    expected = dict(source_sha256=source['sha256'], regional_topology_verified=True,
                    regional_settings_verified=True, regional_case_reloaded=True)
    load_op = 'load_case' if source['kind'] == 'case' else 'load_mesh'
    ops = [PatchOp(load_op, 0, load), PatchOp('regional_setup', 10, settings)]
    if 'initialize_vof' in patch:
        from pathlib import Path
        from ..post.vof import preview_mesh
        from .vof import compile_field_patch, compile_patch
        steps = compile_patch(spec)
        reference = preview_mesh(Path(registered_source), spec, patch_steps=steps)
        settings['coupling'] = spec['solution']['coupling']
        params = dict(method='standard', volume_fraction_patch=steps, reference=reference,
                      field_patch=compile_field_patch(spec, reference['bbox_m'], reference['separating_planes_m']))
        ops.extend([PatchOp('initialize', 25, params),
                    PatchOp('verify_vof_initial', 30, dict(iterations=0, flow_time_s=0., reload=True))])
        expected.update(phase_assignment_verified=True, volume_fraction_patch_verified=True,
                        phase_inventory_verified=True, zero_steps_verified=True)
    elif spec['execution'] == 'regional_solve':
        schedule = spec['solution']
        settings.update(regional=regional_contract(spec), residual_criteria=schedule['residual_criteria'],
                        residual_basis=dict(scaling=schedule['residual_scaling'], normalize=schedule['normalize_residuals']))
        expected = dict(source_sha256=source['sha256'])
        compile_schedule(spec, ops, expected)
        if spec.get('vof'):
            expected.update(phase_assignment_verified=True, volume_fraction_patch_verified=True,
                            phase_inventory_verified=True, iso_surfaces_verified=True)
    return CompiledTransactionPlan(ir, dict(patch), ops, expected, pre, {})
