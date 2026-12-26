"""Offline Wave 4B contracts. No external meshes, Fluent sessions or grants required."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import h5py
import numpy as np

from omp_platform.jobs.convergence import Convergence
from omp_platform.post.regional_balance import thermal_balance
from omp_platform.post.vof import cell_geometry, patch_inventory, preview_mesh, preview_run
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.capabilities import assess_physical_wellposedness, get_capability
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.measurements import configure_measurements
from pyfluent_mcp_compat.backends.pyfluent_backend import BackendUnavailableError, PyFluentBackend
from pyfluent_mcp_compat.backends.shared_boundaries import apply_wall_momentum
from pyfluent_mcp_compat.handlers_solve import _handle_cfd_transaction
from tests.test_wave2_compressible_farfield import _FakeNode as Node


def raw():
    return json.loads((Path(__file__).parents[1] / 'demo/multiphase/11-steady-vortex/project.json').read_bytes())


def compile_demo(data):
    spec, _ = normalize_project(data)
    return spec, compile_transaction_plan(spec, {'solve_spec': True}, registered_source='test.msh.h5')


class Reports(dict):
    def get_object_names(self):
        return list(self)

    def create(self, name):
        kinds = ['surface-areaavg', 'surface-facetmin', 'surface-facetmax']
        self[name] = NS(report_type=Node(None, kinds), surface_names=Node(), field=Node(), iso_values=Node())


class VOFContract(unittest.TestCase):
    def test_vented_setup_and_explicit_background_before_patch(self):
        spec, plan = compile_demo(raw())
        policy = assess_physical_wellposedness(spec)
        self.assertTrue(policy['well_posed'])
        self.assertEqual(policy['dimensions']['mass_exchange'], 'vented_free_surface')
        self.assertEqual(policy['dimensions']['conservation_policy'], 'phase_inventory_and_vent_mass')
        caps = {'multiphase.vof', 'initialization.volume_fraction_patch', 'measurement.iso_surface',
                'conservation.phase_inventory', 'wall.rotating'}
        self.assertTrue(caps.issubset(policy['capabilities']))
        self.assertEqual(len({get_capability(key).qualification_key for key in caps}), len(caps))
        self.assertIn('vf-air', spec['solution']['residual_criteria'])
        self.assertEqual([op.op_type for op in plan.ops], ['load_mesh', 'regional_setup', 'setup_numerics',
                                                            'initialize', 'solve_stage', 'save_verify'])
        init = plan.ops[3].params
        self.assertEqual(init['method'], 'standard')
        steps = init['volume_fraction_patch']
        background, fill = steps['commands']
        self.assertEqual(background['cell_zones'], ['mrf', 'tank'])
        self.assertEqual(background['value'], 1.)
        self.assertEqual(fill['registers'], [steps['cell_register']['name']])
        self.assertEqual((fill['domain'], fill['variable'], fill['value']), ('air', 'mp', 0.))
        self.assertEqual(steps['cell_register']['type']['hexahedron']['max_point'][-1], .19)
        for key in ('phase_assignment', 'volume_fraction_patch', 'phase_inventory', 'iso_surfaces'):
            self.assertTrue(plan.expected_readback[key + '_verified'])
        with self.assertRaises(BackendUnavailableError):
            PyFluentBackend.solve_plan(None, plan, self.fail)
        with self.assertRaises(BackendUnavailableError):
            PyFluentBackend.apply_plan(None, plan)

    def test_secondary_patch_keeps_its_fractions(self):
        data = raw()
        data['vof']['patch'].update(phase='air', inside_fraction=.125, outside_fraction=.75)
        _, plan = compile_demo(data)
        commands = plan.ops[3].params['volume_fraction_patch']['commands']
        self.assertEqual([(c['domain'], c['value']) for c in commands], [('air', .75), ('air', .125)])

    def test_bad_physics_and_ambiguous_measurements(self):
        for path, value in [
            ('vof.secondary', 'water'), ('vof.patch.phase', 'steam'), ('vof.patch.inside_fraction', 1.1),
            ('vof.patch.max_point_m', [0, 0, -100]), ('vof.patch.outside_fraction', 1),
            ('vof.vent', 'shell'), ('vof.primary_backflow_fraction', float('nan')),
            ('source.coord_unit', 'mm'), ('physics.gravity_m_s2', None), ('physics.energy', True),
            ('solution.initialization', 'hybrid'), ('acceptance.mass_balance_rel_tol', .01),
            ('boundaries.upper_shaft.wall_motion', 'stationary'),
            ('boundaries.upper_shaft.wall_velocity_m_s', [1, 0, 0]), ('boundaries.upper_shaft.rotation.axis', [0]*3),
            ('measurements.surface_min.iso_surface.value', .0000001), ('measurements.surface_min.role', 'shell'),
            ('measurements.surface_max.iso_surface.phase', 'vapor'), ('measurements.surface_mean.field', 'pressure_pa'),
            ('measurements.surface_min.moment_axis', [1, 0, 0]), ('measurements', {}), ('interfaces', {}),
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                data = section = raw()
                *prefix, key = path.split('.')
                for k in prefix:
                    section = section[k]
                section[key] = value
                compile_demo(data)

    def test_isosurface_and_rotating_wall_readback_drift(self):
        spec, plan = compile_demo(raw())
        definitions = NS(surface=Reports())
        iso = Reports()
        session = NS(settings=NS(solution=NS(report_definitions=definitions), results=NS(surfaces=NS(iso_surface=iso))))
        measurements = plan.ops[1].params['measurements']
        first = configure_measurements(session, measurements, write=True)
        self.assertEqual(first, configure_measurements(session, measurements, write=False))
        self.assertEqual(first['surface_reports']['surface_min']['iso_field'], 'water-vof')
        self.assertEqual(first['surface_reports']['surface_mean']['field'], 'z-coordinate')
        iso['omp_iso_surface_min'].iso_values.set_state([.4])
        with self.assertRaisesRegex(ValueError, 'iso_values'):
            configure_measurements(session, measurements, write=False)
        mom = NS(shear_condition=Node(None, ['No Slip']), wall_motion=Node(None, ['Moving Wall']),
                 relative=Node(), rotating=Node(), rotation_speed=NS(value=Node()),
                 rotation_axis_direction=Node(), rotation_axis_origin=Node())
        args = (NS(momentum=mom), 'shaft', spec['boundaries']['upper_shaft'])
        observed = {}
        apply_wall_momentum(*args, dimension=3, write=True, observed=observed)
        self.assertFalse(observed['shaft.relative'])
        self.assertAlmostEqual(observed['shaft.omega_rad_s'], 8*np.pi)
        mom.rotation_axis_direction.set_state([1., 0., 0.])
        with self.assertRaisesRegex(ValueError, 'shaft.axis'):
            apply_wall_momentum(*args, dimension=3, write=False, observed={})

    def test_vent_sign_inventory_and_replay(self):
        spec, plan = compile_demo(raw())
        settings = plan.ops[1].params
        contract = settings['regional']
        boundaries = {b['zone']: {} for b in contract['bindings'].values()}
        inventory = dict(phase='water', initial_volume_m3=.005, current_volume_m3=.005)
        sample = dict(regions={r: {'volume_m3': .004} for r in contract['regions']}, boundaries=boundaries,
                      interfaces={'internal': dict(mass_a_kg_s=0., mass_b_kg_s=0.)}, metrics={},
                      measurements=dict(surface_min=.16, surface_mean=.19, surface_max=.22), phase_inventory=inventory)

        def check():
            return thermal_balance(contract, sample, energy_enabled=False)['overall_verdict']

        for value in (0., 1.e-7, -1.e-7):
            boundaries['tank_top']['mass_flow_kg_s'] = value
            self.assertEqual(check(), 'EVIDENCE-COMPLETE')
        policy = spec['solution']['stages'][0]['monitor']
        residuals = dict.fromkeys(policy['residual_limits'], 1.e-8)
        online, replay = Convergence.for_settings(policy, settings), Convergence.from_spec(spec, 0)
        for step in range(10, 201, 10):
            row = online.sample(residuals, sample, .1, iteration=step)
            self.assertEqual(row, replay.sample(residuals, sample, .1, iteration=step))
        self.assertEqual(row['decision'], 'converged')
        boundaries['tank_top']['mass_flow_kg_s'] = -.001
        self.assertEqual(check(), 'FAIL')
        boundaries['tank_top']['mass_flow_kg_s'] = 0.
        inventory['current_volume_m3'] = .0051
        self.assertEqual(check(), 'FAIL')
        for value in (0., .008, None, np.inf, np.nan):
            inventory['current_volume_m3'] = value
            with self.assertRaises(ValueError):
                check()
        inventory.update(phase='air', current_volume_m3=.005)
        with self.assertRaisesRegex(ValueError, 'phase_inventory'):
            check()
        del sample['phase_inventory']
        with self.assertRaisesRegex(ValueError, 'phase_inventory'):
            check()


def two_tetrahedra(path):
    """Both cells have volume 1/6 and their shared triangular face lies at z=0."""
    with h5py.File(path, 'w') as hf:
        mesh = hf.create_group('meshes/1')
        mesh.attrs.update(dict(units='m', dimension=3, cellCount=2, nodeCount=5, faceCount=7))
        mesh['nodes/coords/1'] = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, -1]], float)
        mesh['faces/c0/1'] = [1, 1, 1, 1, 2, 2, 2]
        mesh['faces/c1/1'] = [2, 0, 0, 0, 0, 0, 0]
        shard = mesh.create_group('faces/nodes/1')
        shard.attrs.update(dict(minId=1, maxId=7))
        shard['nnodes'] = [3]*7
        shard['nodes'] = [1, 2, 3, 1, 4, 2, 1, 3, 4, 2, 4, 3, 1, 2, 5, 1, 5, 3, 2, 3, 5]
        for kind, names, lo, hi in [
                ('cells', b'mrf;tank', [1, 2], [1, 2]),
                ('faces', b'mrf-tank;shaft_mrf;wall_impeller;wall_tank;shaft_tank;tank_top',
                 [1, 2, 3, 5, 6, 7], [1, 2, 4, 5, 6, 7])]:
            table = mesh.create_group(kind + '/zoneTopology')
            table['name'] = [names]
            table['id'] = np.arange(1, len(lo)+1)
            table['minId'], table['maxId'] = lo, hi
        table['zoneType'] = [15, 3, 3, 3, 3, 5]


class InitialField(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = raw()
        self.path = self.root / Path(self.data['source']['rel_path']).name
        two_tetrahedra(self.path)
        self.data['source'].update(cell_count=2, sha256=sha256_file(self.path))
        self.data['vof']['patch']['max_point_m'][-1] = 0.
        self.spec, _ = normalize_project(self.data)

    def test_volumes_centroids_and_secondary_complement(self):
        with h5py.File(self.path, 'r') as hf:
            centers, volumes, *_ = cell_geometry(hf['meshes/1'])
        np.testing.assert_allclose(centers, [[.25, .25, .25], [.25, .25, -.25]])
        np.testing.assert_allclose(volumes, [1/6, 1/6])
        self.spec['vof']['patch'].update(phase='air', inside_fraction=.8, outside_fraction=.1)
        result = preview_mesh(self.path, self.spec)
        self.assertAlmostEqual(result['phase_volume_m3']['water'], 1.1/6)
        self.assertEqual(result['selected_cells'], 1)
        self.assertAlmostEqual(result['regions']['rotor']['phase_volume_m3']['air'], .1/6)
        self.assertEqual(result['initial_edge_crossings']['water@0.5']['crossings'], 1)
        self.spec['vof']['patch']['max_point_m'][-1] = 1.
        with self.assertRaisesRegex(ValueError, 'nonempty'):
            patch_inventory(centers, volumes, self.spec['vof']['patch'])

    def test_inverted_field_fails_despite_identical_phase_volumes(self):
        _, plan = compile_demo(self.data)
        steps = plan.ops[3].params['volume_fraction_patch']
        for command in steps['commands']:
            command['value'] = 1. - command['value']
        with self.assertRaisesRegex(ValueError, 'field_mismatch'):
            preview_mesh(self.path, self.spec, patch_steps=steps)
        steps['commands'][0]['cell_zones'].pop()
        with self.assertRaisesRegex(ValueError, 'patch_target'):
            preview_mesh(self.path, self.spec, patch_steps=steps)

    def test_invalid_orientation_and_units(self):
        with h5py.File(self.path, 'r+') as hf:
            hf['meshes/1/faces/nodes/1/nodes'][:3] = [3, 2, 1]
            with self.assertRaisesRegex(ValueError, 'unclosed'):
                cell_geometry(hf['meshes/1'])
            del hf['meshes/1'].attrs['units']
        with self.assertRaisesRegex(ValueError, 'hash_mismatch'):
            preview_mesh(self.path, self.spec)
        self.spec['source']['sha256'] = sha256_file(self.path)
        with self.assertRaisesRegex(ValueError, 'confirmed_si'):
            preview_mesh(self.path, self.spec)

    def test_topology_mismatch(self):
        self.spec['boundaries']['vent']['region'] = 'rotor'
        with self.assertRaisesRegex(ValueError, 'face_binding_mismatch'):
            preview_mesh(self.path, self.spec)

    def test_registered_run_and_snapshot_integrity(self):
        project = Path(init_project(self.root / 'isolated', 'vof-test')['project_dir'])
        register_input_file(project, self.path, category='geometry')
        prompt = self.root / 'scope.md'
        prompt.write_text('Offline preview', encoding='utf8')
        register_input_file(project, prompt, category='prompts')
        self.data['project_slug'] = project.name
        (project / 'project.json').write_text(json.dumps(self.data), encoding='utf8')
        run = Path(init_project_run(project, decision='Offline preview', run_id='preview')['run_dir'])
        result = preview_run(run)
        self.assertEqual(result['scope'], 'offline_initial_field_preview')
        self.assertFalse(result['live_solve'])
        store = RunStore(run)
        store.set_session_layer('offline', 'solve')
        server = NS(backend=NS(backend_status='simulated'), session_id='offline', progress_lease=None,
                    _require_authorized_write=lambda *args, **kwargs: None)
        result_write = _handle_cfd_transaction(server, {'patch': {'solve_spec': True}}, store)
        self.assertEqual(result_write['error_code'], 'vof_phase_binding_unverified')
        self.assertIsNone(store.get_active_grant())
        self.assertAlmostEqual(result['mesh']['phase_volume_m3']['water'], 1/6)
        self.assertAlmostEqual(result['mesh']['initial_edge_crossings']['water@0.5']['min_m'][2], 0.)
        snapshot, = run.rglob('spec-snapshot.json')
        snapshot.write_text('{}', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'frozen_vof_spec'):
            preview_run(run)
