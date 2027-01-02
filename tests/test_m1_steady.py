import json
from pathlib import Path
import tempfile
import unittest

import h5py

from tests._demo_fixtures import prepare_synthetic_project as prepare_case_project
from omp_platform.post.cff_pair import validate_pair
from omp_platform.post.solve_evidence import conservation_metrics
from pyfluent_mcp_compat.backends.shared_setup import configure_flow
from omp_platform.post.trn_parser import stage_result
from pyfluent_mcp_compat.backends.monitored import surface_reports
from omp_platform.project import check_project, init_project_run, register_input_file
from omp_platform.store import RunStore, RunStoreError
from pyfluent_mcp_compat.server import OmpMcpServer


class TestSteadyInputs(unittest.TestCase):
    def test_actual_readback_and_planar_flux_units(self):
        from types import SimpleNamespace as Node
        class Value:
            def __init__(self, value):
                self.value = value
            def get_state(self):
                return self.value
            def allowed_values(self):
                return [self.value]
            def set_state(self, value):
                self.value = value
        class Objects(dict):
            def get_object_names(self):
                return list(self)
            def create(self, name):
                self[name] = Node(report_type=Value(None), field=Value(None), surface_names=Value(None), boundaries=Value(None))
                return self[name]
        def const(v):
            return Node(option=Value('constant'), value=Value(v))
        fluid = Node(density=const(1.00000001), viscosity=const(.001))
        momentum = Node(reference_frame=Value('Absolute'), mass_flow_specification=Value('Mass Flow Rate'),
                        direction_specification=Value('Normal to Boundary'), mass_flow_rate=const(1.))
        setup = Node(general=Node(solver=Node(type=Value('pressure-based'), time=Value('steady'), two_dim_space=Value('planar')),
                                 operating_conditions=Node(operating_pressure=Value(1e5))),
                     models=Node(viscous=Node(model=Value('laminar')), species=Node(model=Node(option=Value('off'))),
                                 energy=Node(enabled=Value(False))),
                     reference_values=Node(depth=Value(1.)), materials=Node(fluid=Objects(gas=fluid)),
                     cell_zone_conditions=Node(fluid=Objects(core=Node(general=Node(material=Value('gas')))), solid=Objects()),
                     boundary_conditions=Node(mass_flow_inlet=Objects(feed=Node(momentum=momentum))))
        session = Node(settings=Node(setup=setup))
        settings = dict(physics=dict(solver='pressure-based', time_mode='steady', turbulence='laminar',
                                     energy=False, operating_pressure_pa=1e5), material=dict(name='gas', density_kg_m3=1., viscosity_pa_s=.001),
                        planar=dict(reference_depth_m=1., integral_scale=.25), regions=['core'],
                        conditions=dict(feed=dict(kind='mass-flow-inlet', mass_flow_kg_s=1.)))
        snap = configure_flow(session, settings, write=False)
        self.assertEqual(snap['density_kg_m3'], 1.00000001)
        self.assertEqual(snap['feed.selectors']['direction_specification'], 'Normal to Boundary')
        setup.reference_values.depth.set_state(2.)
        with self.assertRaisesRegex(ValueError, 'reference_depth_m'):
            configure_flow(session, settings, write=False)
        setup.reference_values.depth.set_state(1.)
        setup.cell_zone_conditions.solid['plate'] = object()
        with self.assertRaisesRegex(ValueError, 'solid regions'):
            configure_flow(session, settings, write=False)
        settings['physics']['energy'] = True
        reports = Node(surface=Objects(), flux=Objects())
        def compute(report_defs):
            return [{k: [8. if k in reports.flux else 300. if reports.surface[k].field.value else 4.]} for k in report_defs]
        reports.compute = compute
        session.settings.solution = Node(report_definitions=reports)
        from tests.test_b5_stages import RecordingControl
        with surface_reports(session, settings, guard=RecordingControl()) as observe:
            sample = observe()['feed']
        self.assertEqual((sample['heat_rate_w'], sample['mass_flow_kg_s'], sample['temperature_k']), (2., 1., 300.))

    def test_job_claim_survives_client_exit_and_blocks_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(tmp)
            store.init_run(decision='queue')
            grant = store.get_active_grant()
            opts = {'grant_id': grant['grant_id'], 'preview_sha256': 'approved-plan'}
            store.transition_solve_job('one', 'submit', **opts)
            reopened = RunStore(tmp)
            self.assertEqual(reopened.transition_solve_job('one', 'submit', **opts)['state'], 'queued')
            reopened.transition_solve_job('one', 'claim', worker='owner')
            with self.assertRaises(RunStoreError):
                store.transition_solve_job('one', 'claim', worker='other')
            with self.assertRaises(RunStoreError):
                store.transition_solve_job('one', 'completed', worker='owner')
            with self.assertRaises(RunStoreError):
                store.begin_transaction(idempotency_key='one', layer='solve', preview_sha256='approved-plan', request={})
            store.revoke_active_grant(reason='changed plan')
            with self.assertRaises(RunStoreError):
                reopened.begin_transaction(idempotency_key='one', layer='solve', preview_sha256='approved-plan',
                                           request={}, worker='owner')
            self.assertEqual(store.list_transactions(), [])
            self.assertEqual(reopened.transition_solve_job('one', 'blocked', worker='owner')['state'], 'blocked')

    def test_restart_baseline_is_not_an_iteration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'stage.trn'
            header = 'iter continuity x-velocity y-velocity time/iter\n'
            baseline = '82 0.0005 0.0001 0.0001 0:00:00 5\n! 82 solution is converged\n'
            path.write_text(header + baseline)
            with self.assertRaises(ValueError):
                stage_result(path, 5)
            path.write_text(header + baseline + '83 0.0004 0.0001 0.0001 0:00:00 4\n! 83 solution is converged\n')
            result = stage_result(path, 5)
            self.assertEqual((result['initial_iteration'], result['completed']), (82, 1))

    def test_inactive_species_is_not_zero_error(self):
        spec = dict(expanded_boundaries={'entry':dict(kind='mass-flow-inlet', zone='a'),
                                         'exit':dict(kind='pressure-outlet', zone='b')},
                    physics=dict(thermal=dict(enabled=False),
                                 species=dict(enabled=True, reactions='off', components=['gas','inactive'])))
        samples = {name: {'fractions': {'gas': 1., 'inactive': 0.}, 'mass_flow_kg_s': flow}
                   for name, flow in [('a', 2.), ('b', -1.8)]}
        result = conservation_metrics(spec, samples)
        self.assertAlmostEqual(result['species:gas'], .1)
        self.assertIsNone(result['species:inactive'])
        del samples['b']
        with self.assertRaisesRegex(ValueError, 'coverage'):
            conservation_metrics(spec, samples)

    def test_renamed_zones_and_independent_fresh_plans(self):
        for case_id in ('01-mixing-elbow', '04-species-transport'):
            with self.subTest(case=case_id), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cases = []
                for variant in (False, True):
                    proj = prepare_case_project(root / str(variant), case_id, variant=variant)
                    checked = check_project(proj)
                    self.assertEqual(checked['route'], 'solve')
                    run = init_project_run(proj, decision='offline variant')
                    self.assertEqual(checked['physical_sha256'], run['physical_sha256'])
                    srv = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
                    args = {'run_dir': run['run_dir']}
                    srv.call_tool('set_workflow_phase', {**args, 'layer': 'solve'})
                    tx = {**args, 'patch': {'solve_spec': True}}
                    preview = srv.call_tool('cfd_transaction', {**tx, 'dry_run': True})
                    self.assertEqual(preview['status'], 'preview', preview)
                    self.assertEqual(srv.call_tool('cfd_transaction', tx)['error_code'], 'invalid_arguments')
                    tx.update(preview_sha256=preview['preview_sha256'], idempotency_key='offline-attempt')
                    self.assertEqual(srv.call_tool('cfd_transaction', tx)['error_code'], 'live_solver_required')
                    self.assertFalse(RunStore(run['run_dir']).list_transactions())
                    cases.append(preview)
                self.assertNotEqual(cases[0]['preview_sha256'], cases[1]['preview_sha256'])
                self.assertNotEqual(cases[0]['expected_readback']['boundary_zones'], cases[1]['expected_readback']['boundary_zones'])
                for variant, case in enumerate(cases):
                    setup = next(op['params'] for op in case['compiled_ops'] if op['op_type'] == 'configure_flow')
                    by_kind = list(case['expected_readback']['boundary_zones'].values())
                    self.assertEqual(by_kind.count('velocity-inlet'), 2 if case_id == '01-mixing-elbow' else 2 + variant)
                    self.assertEqual(set(setup['conditions']), set(case['expected_readback']['boundary_zones']))
                    if 'species' in setup['material']:
                        outgoing = next(bc for bc in setup['conditions'].values() if bc['kind'] == 'pressure-outlet')
                        self.assertAlmostEqual(outgoing['mass_fractions']['o2'], 0.23)
                        self.assertAlmostEqual(outgoing['mass_fractions']['n2'], 0.77)

    def test_resume_never_reinitializes_or_ignores_bad_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = prepare_case_project(root, '06-exhaust-system-ftm')
            source = project / 'project.json'
            spec = json.loads(source.read_text())
            for wrong in (True, False):
                stem = 'bad' if wrong else 'good'
                case, data = root / f'{stem}.cas.h5', root / f'{stem}.dat.h5'
                with h5py.File(case, 'w') as f, h5py.File(data, 'w') as g:
                    for key in ('Version', 'Solver', 'Origin'):
                        f['settings/' + key] = g['settings/' + key] = [b'fixture']
                    g['settings/Case File'] = [b'wrong.cas.h5' if wrong else case.name.encode()]
                    mesh = f.create_group('meshes/1')
                    mesh.attrs.update(dimension=3, cellCount=3)
                    mesh['nodes/coords/1'] = [[0., 0., 0.], [1., 1., 1.]]
                    mesh['cells/zoneTopology/minId'] = [1]
                    mesh['cells/zoneTopology/maxId'] = [3]
                    mesh['cells/zoneTopology/name'] = [b'fluid-region-1']
                    mesh['cells/zoneTopology/id'] = [11]
                    mesh['cells/zoneTopology/zoneType'] = [1]
                    faces = mesh.create_group('faces/zoneTopology')
                    faces['name'] = [b'inlet-1;inlet-2;inlet-3;outlet-1;main.1;flow-pipe;outpipe3.1;object2.1;object1.1']
                    faces['zoneType'] = [10, 10, 10, 5, 3, 3, 3, 3, 3]
                    faces['c0'], faces['c1'] = [11]*9, [0]*9
                    for key in ('SV_U', 'SV_V', 'SV_W', 'SV_P', 'SV_K', 'SV_O'):
                        g['results/1/phase-1/cells/' + key + '/1'] = [1., 2., 3.]
                c, d = (register_input_file(project, file, category='reference') for file in (case, data))
                spec['source'].update(kind='case_data', rel_path=c['rel_path'], sha256=c['sha256'],
                                      data_rel_path=d['rel_path'], data_sha256=d['sha256'], cell_count=3)
                spec['execution']['stages'] = [{'iterations': 20}, {'iterations': 45}]
                source.write_text(json.dumps(spec))
                run = init_project_run(project, run_id=stem, decision='resume')
                srv = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
                args = {'run_dir': run['run_dir']}
                srv.call_tool('set_workflow_phase', {**args, 'layer': 'solve'})
                pre = srv.call_tool('cfd_transaction', {**args, 'patch': {'solve_spec': True}, 'dry_run': True})
                if wrong:
                    self.assertEqual(pre['error_code'], 'restart_mismatch')
                    self.assertNotIn('preview_sha256', pre)
                else:
                    ops = pre['compiled_ops']
                    self.assertEqual(ops[0]['op_type'], 'load_case_data')
                    self.assertIn('verify_setup', [op['op_type'] for op in ops])
                    self.assertNotIn('initialize', [op['op_type'] for op in ops])
                    self.assertEqual([op['params']['iterations'] for op in ops if op['op_type'] == 'solve_stage'], [20, 45])

    def test_paired_restart_and_shards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas, dat = root / 'restart.cas.h5', root / 'restart.dat.h5'
            with h5py.File(cas, 'w') as f, h5py.File(dat, 'w') as g:
                for key in ('Solver', 'Version', 'Origin'):
                    f['settings/' + key] = g['settings/' + key] = [b'fixture']
                f['settings/Rampant Variables'] = [b'(blend mixture (chemical-formula . #f) (species (names vapor carrier)))']
                g['settings/Case File'] = [b'restart.cas.h5']
                m = f.create_group('meshes/1')
                m.attrs.update(dimension=2, cellCount=4)
                m['nodes/coords/1'] = [[0., 0.], [1., 1.]]
                m['cells/zoneTopology/minId'] = [1]
                m['cells/zoneTopology/maxId'] = [4]
                cells = g.create_group('results/1/phase-1/cells')
                for field in ('SV_U', 'SV_V', 'SV_P'):
                    cells[field+'/1'] = [1., 2., 3., 4.]
                for i in (1, 2):
                    ds = cells.create_dataset(f'SV_Y/{3-i}', data=[[.4, .6], [.5, .5]])
                    ds.attrs.update(minId=i*2-1, maxId=i*2)
            spec = {'fluid': {'name': 'blend', 'species': ['vapor', 'carrier']}}
            self.assertEqual(validate_pair(cas, dat, spec)['cell_count'], 4)
            with self.assertRaisesRegex(ValueError, 'species order'):
                validate_pair(cas, dat, {'fluid': {'name': 'blend', 'species': ['carrier', 'vapor']}})
            with h5py.File(dat, 'r+') as g:
                g['results/1/phase-1/cells/SV_Y/1'].attrs.update(minId=2, maxId=3)
            with self.assertRaisesRegex(ValueError, 'overlap'):
                validate_pair(cas, dat, spec)
            with h5py.File(dat, 'r+') as g:
                del g['results/1/phase-1/cells/SV_P']
            with self.assertRaises(KeyError):
                validate_pair(cas, dat, spec)
            with h5py.File(dat, 'r+') as g:
                g['settings/Case File'][0] = b'other.cas.h5'
            with self.assertRaisesRegex(ValueError, 'different Case'):
                validate_pair(cas, dat, spec)

    def test_multicore_preview_matches_connected_session_config(self):
        from unittest.mock import patch
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.profile import _OPERATIONS

        fake_matrix = {
            'profile_sha256': '0' * 64,
            'profile_status': 'matched_receipts',
            'build_id': '10192',
            'product_version': '24.2.0',
            'service_pack': 0,
            'pyfluent_version': '0.45.0',
            'dimension': 3,
            'mode': 'solver',
            'operations': [
                {'operation': op, 'state': 'verified_live', 'available': True, 'values': values, 'evidence': 'sdk-' + op}
                for op, (_, _, values) in _OPERATIONS.items()
            ],
            'license_status': 'UNKNOWN',
            'license_requires': 'PROBE_PASS',
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch('pyfluent_mcp_compat.server.create_backend', return_value=PyFluentBackend(launcher=lambda **kw: None)), \
             patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', return_value=fake_matrix):
            root = Path(tmp)
            proj = prepare_case_project(root, '01-mixing-elbow')
            run = init_project_run(proj, decision='multicore preview parity')
            srv = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[root])
            args = {'run_dir': run['run_dir']}
            srv.call_tool('set_workflow_phase', {**args, 'layer': 'solve'})
            before = srv.call_tool('cfd_transaction', {**args, 'patch': {'solve_spec': True}, 'dry_run': True})
            self.assertEqual(before['status'], 'preview', before)
            self.assertEqual(before['context']['session']['cores'], 2)
            srv._session_config = {'dimension': 3, 'cores': 2, 'mode': 'solver'}
            after = srv.call_tool('cfd_transaction', {**args, 'patch': {'solve_spec': True}, 'dry_run': True})
            self.assertEqual(after['preview_sha256'], before['preview_sha256'])
