"""Host-local, read-only preflight for frozen 3D isothermal regional fluid solves."""
from __future__ import annotations

from pathlib import Path

import h5py

from omp_platform.meshing.h5_audit import audit_mesh_h5
from omp_platform.post.cff_pair import _scalar
from omp_platform.post.regional_mesh import neighbours, region_cells
from omp_platform.project import compute_required_actions
from omp_platform.project.manager import verify_live_project
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.capabilities import extract_spec_capabilities, get_capability
from .backends.vof import vof_targets
from .backends.vof_controls import control_routes
from .settings_schema import discover_settings


def _requirements(spec, plan):
    """Inspect generated paths used by the adapters, including command keyword names."""
    paths = {'solution.report_definitions.compute': {'report_defs'}}
    def fields(base, *names):
        paths.update({base + '.' + key: set() for key in names})

    initialization = next(op.params for op in plan.ops if op.op_type == 'initialize')
    paths['solution.initialization.' + initialization['method'] + '_initialize'] = set()
    if 'verify_scale_to_m' in plan.ops[0].params:
        paths['mesh.scale'] = {'x_scale', 'y_scale', 'z_scale'}
    if spec['physics'].get('gravity_m_s2'):
        fields('setup.general.operating_conditions.gravity', 'enable', 'components')
    if spec['physics'].get('sst_options'):
        fields('setup.models.viscous.options', 'curvature_correction', 'production_kato_launder_enabled',
               'production_limiter.enabled')
    if any(r.get('mrf') for r in spec['regions'].values()):
        fields('setup.cell_zone_conditions.fluid.*.reference_frame', 'frame_motion', 'mrf_omega.value',
               'reference_frame_axis_direction.*.value', 'reference_frame_axis_origin.*.value')
    for bc in spec['boundaries'].values():
        base = 'setup.boundary_conditions.' + bc['kind'].replace('-', '_') + '.*'
        if bc['kind'] == 'wall':
            fields(base + '.momentum', 'wall_motion', 'shear_condition')
            if bc.get('rotation'):
                fields(base + '.momentum', 'relative', 'rotating', 'rotation_speed.value',
                       'rotation_axis_direction.*', 'rotation_axis_origin.*')
        if bc['kind'] in ('pressure-inlet', 'pressure-outlet'):
            outlet = bc['kind'] == 'pressure-outlet'
            fields(base + '.momentum', 'gauge_pressure.value' if outlet else 'gauge_total_pressure.value')
            if 'turbulence_intensity' in bc:
                prefix = 'backflow_' if outlet else ''
                length = 'hydraulic_diameter' if 'hydraulic_diameter_m' in bc else 'turbulent_viscosity_ratio'
                fields(base + '.turbulence', 'turbulence_specification', prefix + 'turbulent_intensity', prefix + length)
    fields('solution.report_definitions.surface.*', 'report_type', 'field', 'surface_names')
    fields('solution.report_definitions.volume.*', 'report_type', 'cell_zones')
    if any(m.get('quantity') == 'moment' for m in spec.get('measurements', {}).values()):
        fields('solution.report_definitions.moment.*', 'zones', 'mom_axis', 'mom_center',
               'report_output_type', 'report_type')
    if spec.get('vof'):
        fields('setup.models.multiphase', 'models', 'number_of_phases')
        for row in control_routes(spec['vof']).values():
            paths[row['settings_path']] = set()
        fields('setup.cell_zone_conditions.fluid.*.phase.*.general', 'material')
        fields('setup.boundary_conditions.pressure_outlet.*.phase.*.multiphase', 'volume_frac_spec_method')
        fields('solution.monitor.residual', 'equations')
        paths['results.report.summary'] = {'write_to_file', 'file_name'}
        fields('setup.boundary_conditions.pressure_outlet.*.phase.*.multiphase.backflow_volume_fraction',
               'option', 'value')
        fields('solution.cell_registers.*.type', 'option', 'hexahedron.min_point',
               'hexahedron.max_point', 'hexahedron.inside')
        fields('results.surfaces.iso_surface.*', 'field', 'iso_values')
        commands = initialization['volume_fraction_patch']['commands']
        paths['solution.initialization.patch.calculate_patch'] = set().union(*(row.keys() for row in commands))
    return paths


def inspect_paths(spec, plan):
    checks = []
    for path, arguments in sorted(_requirements(spec, plan).items()):
        report = discover_settings('settings.' + path, '')
        if report['status'] == 'unavailable':
            return dict(status='unavailable', reason=report['reason'], runtime_verified=False)
        missing = sorted(arguments.difference(report.get('arguments', ())))
        checks.append(dict(path=path, found=report['status'] == 'ok', missing_arguments=missing))
    gaps = [check['path'] for check in checks if not check['found'] or check['missing_arguments']]
    return dict(status='incomplete' if gaps else 'ok', version='242', runtime_verified=False,
                checks=checks, gaps=gaps)


def _mesh(path, spec):
    source = spec['source']
    audit = audit_mesh_h5(path)
    if (audit['sha256'] != source['sha256'] or not audit.get('bbox_m') or audit['non_finite_coord_count']
            or audit['coord_unit'] != source['coord_unit']):
        raise ValueError('regional_mesh_unit_or_digest_mismatch')
    with h5py.File(path, 'r') as handle:
        mesh = handle['meshes/1']
        count, total = (_scalar(mesh.attrs[k]) for k in ('cellCount', 'faceCount'))
        if (_scalar(mesh.attrs['dimension']) != 3 or min(count, total) <= 0
                or source.get('cell_count') not in (None, count)):
            raise ValueError('regional_mesh_size_mismatch')
        a, b = (neighbours(mesh, key, total, count) for key in ('c0', 'c1'))
        if (a == b).any():
            raise ValueError('self_adjacent_face')
        spans, links = region_cells(mesh, spec, count, a, b)
    if sha256_file(path) != source['sha256']:
        raise ValueError('regional_mesh_changed_during_preflight')
    return dict(sha256=audit['sha256'], coord_unit=audit['coord_unit'], bbox_m=audit['bbox_m'],
                cell_count=count, face_count=total, connections=links,
                cells_by_region={r: span.stop-span.start for r, span in spans.items()})


def _initial_readback(run):
    """Report an anchored initialization separately from permission to iterate."""
    from omp_platform.project.artifact_view import ArtifactView

    snap = ArtifactView(run).inspect(verify_hashes=True)['setup_snapshot']
    if snap.get('phase') != 'vof_initialization_only' or snap.get('status') != 'ok':
        return dict(status='unavailable', reason=snap.get('reason', 'no_verified_initialization'))
    initial = snap['vof_initial']
    order = initial.get('binding', {}).get('order', {})
    fields = initial.get('fields', {})
    patch = initial['patch']
    diagnostics = [dict(tx_id=d['tx_id'], scope=d['scope'], cores=d['session_cores'],
                        iterations=d['readback']['iterations'], qualified=False,
                        mapping_confirmed=d['readback']['cutoff'].get('mapping_confirmed'))
                   for d in snap.get('diagnostics', ())]
    return dict(status='ok', scope=snap['phase'], qualified=False, tx_id=snap['tx_id'], diagnostics=diagnostics,
                session_cores=snap.get('session_cores'), roles=order.get('roles'),
                order_state=order.get('state'), cutoff_state=initial.get('cutoff', {}).get('state'),
                saved_zone_materials_match=initial.get('zones', {}).get('matches_spec'),
                live_zone_materials_confirmed=initial.get('live_zone_materials_confirmed'),
                field_properties_match=fields.get('properties_match'),
                cells_compared=patch.get('cells_compared'), phase_volume_m3=patch.get('phase_volume_m3'),
                max_abs_fraction_error=patch.get('max_abs_fraction_error'),
                max_abs_closure_error=patch.get('max_abs_closure_error'))


def regional_preflight(run_dir):
    """Check the frozen Run without starting a solver, creating jobs or issuing grants."""
    run = Path(run_dir).resolve(strict=True)
    if run.parent.name != 'runs' or not (run / '.evidence/state.db').is_file():
        raise ValueError('registered_regional_run_required')
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    verify_live_project(store, integrity)
    spec = integrity['spec']
    source = spec['source']
    if (spec.get('execution') != 'regional_solve' or source['kind'] != 'mesh' or source['dimension'] != 3
            or not source['rel_path'].lower().endswith('.msh.h5') or spec['physics']['energy']
            or spec.get('periodic_pairs') or spec.get('mesh_interfaces_mode') == 'prepaired-nci'
            or any(r['kind'] != 'fluid' for r in spec['regions'].values())):
        raise ValueError('expected_isothermal_3d_regional_fluid_mesh')
    project = run.parent.parent
    path = resolve_confined_path(project / source['rel_path'], [project/'inputs'], must_exist=True)
    plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source=str(path))
    mesh = _mesh(path, spec)
    schema = inspect_paths(spec, plan)
    blockers = []
    if schema['status'] != 'ok':
        blockers.append('v242_generated_settings_incomplete')
    if spec.get('vof'):
        initial = _initial_readback(run)
        if initial['status'] == 'ok':
            blockers.append('vof_solver_unqualified')
        else:
            blockers.append('vof_phase_binding_unverified')
    if store.has_unresolved_transactions():
        blockers.append('unresolved_transactions')
    qualifications = {name: get_capability(name).qualification_key for name in extract_spec_capabilities(spec)}
    return dict(status='blocked' if blockers else 'ok', scope='offline_regional_preflight',
                live_solve=False, runtime_verified=False, blockers=blockers, run_id=run.name,
                spec_sha256=integrity['spec_sha256'], snapshot_sha256=integrity['snapshot_file_sha256'],
                mesh=mesh, schema=schema, resources=spec['resource_limits'],
                required_actions=compute_required_actions(spec), operations=[op.op_type for op in plan.ops],
                qualification_keys=sorted(set(qualifications.values())), qualification_by_capability=qualifications,
                mrf={r: reg['mrf'] for r, reg in spec['regions'].items() if reg.get('mrf')},
                measurements=spec.get('measurements', {}),
                **({'vof_targets': vof_targets(spec), 'native_readback': control_routes(spec['vof']),
                    'vof_initialization': initial}
                   if spec.get('vof') else {}))
