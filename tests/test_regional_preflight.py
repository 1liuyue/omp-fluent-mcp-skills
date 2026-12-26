"""v242 binding, initial CFF and negative checks. No Fluent process is created."""
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import h5py
import numpy as np

from omp_platform.post.vof import preview_mesh
from omp_platform.post.vof_readback import audit_initial_pair
from omp_platform.store import sha256_file
from omp_platform.tx.capabilities import capability_qualification_status, extract_spec_capabilities, get_capability
from pyfluent_mcp_compat.backends.regional import _bind_mesh, runtime_settings
from pyfluent_mcp_compat.backends.shared_setup import _wall_conditions
from pyfluent_mcp_compat.backends.vof import inspect_vof_setup
from pyfluent_mcp_compat.handlers_solve import handle_solve_tool
from pyfluent_mcp_compat.regional_preflight import inspect_paths, _mesh
from tests.test_performance_curve import raw as fan
from tests.test_vof import raw as tank, compile_demo, two_tetrahedra
from tests.test_wave2_compressible_farfield import _FakeNode as Node


class Group(dict):
    def get_object_names(self):
        return list(self)


class SolverTopology(unittest.TestCase):
    def setUp(self):
        self.spec, plan = compile_demo(fan())
        self.settings = plan.ops[1].params
        self.name = self.spec['bindings']['partition']['zone']
        self.cells = {'left': dict(id=21, minId=1, maxId=2), 'right': dict(id=22, minId=3, maxId=4)}
        self.faces = {'outer': dict(id=3, zoneType=3, c0=21, c1=22, shadowZoneId=11),
                      'renamed': dict(id=11, zoneType=3, c0=22, c1=21, shadowZoneId=3),
                      'inner': dict(id=25, zoneType=2, c0=22, c1=21, shadowZoneId=0)}
        self.spans = {k: (slice(i, i+1), False) for i, k in enumerate(self.faces)}
        self.cfg = dict(cells=self.cells, faces={'outer': dict(kind='wall', owner='left',
                        shadow_owner='right', zone_id=3)}, regional={},
                        interfaces={'inner': dict(kind='fluid-continuity', owner='left', neighbour='right',
                                                  role='link', shadow=None)})

    def bind(self):
        return _bind_mesh(None, self.cells, self.faces, self.spans, 4, self.cfg, 1., False)

    def test_explicit_shadow_and_restore_sign(self):
        self.assertIn('wall.two_sided', extract_spec_capabilities(self.spec))
        self.assertEqual(self.settings['faces'][self.name]['shadow_owner'], 'rotating-fan')
        self.assertEqual(self.bind(), {})
        runtime = runtime_settings(self.cfg, dict(cells=self.cells, faces=self.faces), {})
        self.assertEqual(runtime['regional']['continuity_signs'], {'link': -1})
        self.assertEqual(_wall_conditions(runtime)['renamed']['owner'], 'right')
        self.assertNotIn('renamed', self.cfg['faces'])
        with self.assertRaisesRegex(ValueError, 'duplicate_wall_shadow'):
            _wall_conditions(self.cfg)

    def test_fan_requires_independent_sp0_readbacks(self):
        capabilities = extract_spec_capabilities(self.spec)
        extra = {'mesh.regional_scale', 'turbulence.sst_options', 'measurement.moment',
                 'measurement.volume_flow', 'wall.two_sided'}
        self.assertTrue(extra.issubset(capabilities))
        legacy = {name: {'state': 'verified_live'} for name in (
            'configure_flow', 'measurement_force_coefficient', 'measurement_surface', 'regional_mrf')}
        rows = capability_qualification_status([get_capability(k).to_dict() for k in extra],
                                               operation_states=legacy)
        self.assertTrue(all(row['state'] == 'declared_offline' for row in rows))
        self.assertEqual(len({row['qualification_key'] for row in rows}), len(extra))

    def test_bad_shadow_owner_id_or_size(self):
        for changes in (dict(c0=21), dict(shadowZoneId=17), dict(zoneType=2), dict(c1=23)):
            with self.subTest(changes=changes), patch.dict(self.faces['renamed'], changes):
                with self.assertRaises(ValueError):
                    self.bind()
        self.spans['renamed'] = (slice(1, 5), False)
        with self.assertRaisesRegex(ValueError, 'size_mismatch'):
            self.bind()
        del self.cfg['faces']['outer']['shadow_owner']
        with self.assertRaisesRegex(ValueError, 'boundary_mismatch'):
            self.bind()

    def test_only_stationary_isothermal_paired_walls(self):
        for values in (dict(shadow_region='upstream'), dict(shadow_region='absent'),
                       dict(wall_velocity_m_s=[1, 0, 0]), dict(shear_condition='specified-shear')):
            data = fan()
            data['boundaries']['partition'].update(values)
            with self.subTest(values=values), self.assertRaises(ValueError):
                compile_demo(data)

    def test_generated_signature_and_missing_keyword(self):
        spec, plan = compile_demo(tank())
        def lookup(path, query):
            if path.endswith('.vof_cutoff'):
                return {'status': 'error'}
            return dict(status='ok', arguments=['report_defs', 'write_to_file', 'file_name', 'domain',
                                                'variable', 'cell_zones', 'value',
                                                'reference_frame', 'use_custom_field_function'])
        with patch('pyfluent_mcp_compat.regional_preflight.discover_settings', lookup):
            report = inspect_paths(spec, plan)
        self.assertFalse(report['runtime_verified'])
        self.assertEqual(report['status'], 'incomplete')
        command, = (c for c in report['checks'] if c['missing_arguments'])
        self.assertEqual(command['missing_arguments'], ['registers'])
        self.assertEqual(len(report['gaps']), 2)


class NativeVOF(unittest.TestCase):
    def setUp(self):
        self.spec, plan = compile_demo(tank())
        mp = NS(models=Node('vof'), number_of_phases=Node(2))
        cells = Group()
        for zone in ('tank', 'mrf'):
            phases = Group(air=NS(general=NS(material=Node('air'))),
                           water=NS(general=NS(material=Node('water-liquid'))))
            cells[zone] = NS(phase=phases)
        self.backflow = NS(option=Node('value'), value=Node(1.))
        outlet = NS(phase=Group(air=NS(multiphase=NS(backflow_volume_fraction=self.backflow))))
        self.setup = NS(models=NS(multiphase=mp), cell_zone_conditions=NS(fluid=cells),
                        boundary_conditions=NS(pressure_outlet={'tank_top': outlet}))
        register = plan.ops[3].params['volume_fraction_patch']['cell_register']
        self.box = NS(**{key: Node(val) for key, val in register['type']['hexahedron'].items()})
        registers = Group({register['name']: NS(type=NS(option=Node('hexahedron'), hexahedron=self.box))})
        self.session = NS(settings=NS(setup=self.setup, solution=NS(cell_registers=registers)))

    def test_named_phase_readback_and_register_drift(self):
        result = inspect_vof_setup(self.session, self.spec)
        self.assertEqual(result['phase_materials']['tank']['water'], 'water-liquid')
        self.assertFalse(result['qualified'])
        self.assertIn('primary_phase_order', result['unverified'])
        self.box.max_point.set_state([100, 100, .2])
        with self.assertRaisesRegex(ValueError, 'register.max_point'):
            inspect_vof_setup(self.session, self.spec)

    def test_phase_assignment_and_backflow_must_be_active_and_correct(self):
        self.backflow.value = Node(1., active=False)
        with self.assertRaisesRegex(ValueError, 'inactive'):
            inspect_vof_setup(self.session, self.spec)
        self.backflow.value = Node(.5)
        with self.assertRaisesRegex(ValueError, 'backflow.value'):
            inspect_vof_setup(self.session, self.spec)
        self.setup.cell_zone_conditions.fluid['mrf'].phase['air'].general.material = Node('water-liquid')
        with self.assertRaisesRegex(ValueError, 'mrf.air.material'):
            inspect_vof_setup(self.session, self.spec)

    def test_submit_or_retry_blocked_before_scheduling(self):
        server = NS(_require_authorized_write=lambda *args, **kw: None)
        store = NS(get_kv=lambda k: None, verify_spec_snapshot_integrity=lambda: dict(ok=True, spec=self.spec))
        for action in ('submit', 'retry', 'initialize', 'standard_initialize', 'hybrid_initialize', 'save_reload'):
            result = handle_solve_tool(server, 'solve_control', {'action': action}, store)
            self.assertEqual(result['error_code'], 'vof_phase_binding_unverified')


class InitialPair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'raw.msh.h5'
        self.case = self.path.with_name('initial.cas.h5')
        self.data = self.path.with_name('initial.dat.h5')
        two_tetrahedra(self.path)
        raw = tank()
        raw['source'].update(cell_count=2, sha256=sha256_file(self.path))
        raw['vof']['patch']['max_point_m'][-1] = 0.
        self.spec, _ = compile_demo(raw)
        self.ref = preview_mesh(self.path, self.spec)
        two_tetrahedra(self.case)
        with h5py.File(self.case, 'r+') as cas, h5py.File(self.data, 'w') as dat:
            for key in ('Version', 'Solver', 'Origin'):
                cas['settings/' + key] = dat['settings/' + key] = [b'synthetic']
            dat['settings/Case File'] = [self.case.name.encode()]
            faces = cas['meshes/1/faces']
            faces['zoneTopology/c0'] = [1, 1, 1, 2, 2, 2]
            faces['zoneTopology/c1'] = [2, 0, 0, 0, 0, 0]
            faces['c0/1'].attrs.update(minId=1, maxId=7)
            del faces['c1/1']
            faces.create_dataset('c1/1', data=[2]).attrs.update(minId=1, maxId=1)
            for group, fraction in [('phase-2', [0., 1.]), ('phase-3', [1., 0.])]:
                field = dat.create_group('results/1/' + group + '/cells/SV_VOF')
                for i, value in enumerate(fraction, 1):
                    field.create_dataset(str(3-i), data=[value]).attrs.update(minId=i, maxId=i)

    def audit(self, groups=('phase-2', 'phase-3')):
        return audit_initial_pair(self.case, groups, self.spec, self.ref)

    def test_inactive_coordinate_slots_may_be_cleared_but_referenced_points_must_match(self):
        for path, extra in [(self.path, [4., 5., 6.]), (self.case, [0., 0., 0.])]:
            with h5py.File(path, 'r+') as h:
                mesh = h['meshes/1']
                coords = mesh['nodes/coords/1'][:]
                del mesh['nodes/coords/1']
                mesh['nodes/coords/1'] = np.vstack((coords, extra))
                mesh.attrs['nodeCount'] = 6
        self.spec['source']['sha256'] = sha256_file(self.path)
        self.ref = preview_mesh(self.path, self.spec)
        self.assertEqual(self.audit()['referenced_geometry']['unused_slots'], 1)
        with h5py.File(self.case, 'r+') as h:
            h['meshes/1/nodes/coords/1'][0, 1] = 1.e-9
        with self.assertRaisesRegex(ValueError, 'mesh_size_or_bounds'):
            self.audit()

    def test_sparse_c1_and_sharded_phase_fields(self):
        result = self.audit()
        self.assertFalse(result['qualified'])
        self.assertAlmostEqual(result['phase_volume_m3']['water'], 1/6)
        self.assertEqual(result['max_abs_fraction_error'], 0.)
        self.assertEqual(_mesh(self.path, self.spec)['connections'], self.ref['connections'])
        with self.assertRaisesRegex(ValueError, 'field_mismatch'):
            self.audit(('phase-3', 'phase-2'))
        with self.assertRaisesRegex(ValueError, 'distinct_phase_groups'):
            self.audit(('phase-2', 'phase-2'))

    def test_missing_nonfinite_or_mispaired_data(self):
        with h5py.File(self.data, 'r+') as dat:
            dat['results/1/phase-2/cells/SV_VOF/1'][0] = np.nan
        with self.assertRaisesRegex(ValueError, 'invalid_cell_volume_fraction'):
            self.audit()
        with h5py.File(self.data, 'r+') as dat:
            del dat['results/1/phase-2/cells/SV_VOF/2']
        with self.assertRaisesRegex(ValueError, 'Gap|Incomplete'):
            self.audit()
        with h5py.File(self.data, 'r+') as dat:
            dat['settings/Case File'][0] = b'wrong.cas.h5'
        with self.assertRaisesRegex(ValueError, 'different Case'):
            self.audit()
