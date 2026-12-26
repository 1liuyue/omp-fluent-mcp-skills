"""Two-phase, zero-iteration qualification. No Fluent process or real Grant."""
import json
from pathlib import Path
import shutil
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import h5py
import numpy as np

from omp_platform.project.artifact_view import ArtifactView
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.saga import SagaError, SagaExecutor
from omp_platform.tx.vof import is_initialization
from pyfluent_mcp_compat.backends import vof_initial as init
from pyfluent_mcp_compat.backends.pyfluent_backend import BackendUnavailableError, PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_vof_binding import SolverFixture
from tests.test_wave2_compressible_farfield import _FakeNode as Node


class InitialVOF(SolverFixture):
    def setUp(self):
        super().setUp()
        self.store = RunStore(self.run_dir)
        path = self.run_dir.parent.parent / self.spec['source']['rel_path']
        self.plan = compile_transaction_plan(self.spec, {'initialize_vof': True}, registered_source=str(path))
        self.values['number-of-iterations'] = 0
        self.menu = NS(change_phases_names=Mock(), phase_domains=NS(air=Mock(), water=Mock()))
        self.solver.tui = NS(define=NS(phases=NS(set_domain_properties=self.menu)))
        self.solver.settings.setup.general = NS(solver=NS(time=Node('steady')))
        self.solver.application_runtime.is_solution_data_available = Mock(return_value=True)
        self.initialization = Mock()
        solution = self.solver.settings.solution
        solution.methods = NS(p_v_coupling=NS(flow_scheme=Node('Coupled')))
        solution.initialization = self.initialization
        self.cff = Mock()
        self.solver.tui.define.custom_field_functions = self.cff
        self.guard = Mock(tx_id='test')
        self.root = self.run_dir / 'setup/physics/test'
        self.root.mkdir(parents=True)

        def write(*, file_name):
            case = Path(file_name)
            shutil.copyfile(self.case, case)
            data = case.with_name('initial.dat.h5')
            shutil.copyfile(self.data, data)
            with h5py.File(data, 'r+') as dat:
                del dat['settings/Case File']
                dat['settings/Case File'] = [case.name.encode()]
                dat['results/1/phase-3/cells/SV_VOF/1'][:] = [0., 1.]
                dat['results/1/phase-2/cells/SV_VOF/1'][:] = [1., 0.]

        self.solver.settings.file = NS(write_case_data=write, read_case_data=Mock())

    def test_only_the_compiled_zero_step_shape_is_admissible(self):
        self.assertTrue(is_initialization(self.plan))
        for request in ({'initialize_vof': 1}, {'initialize_vof': True, 'solve_spec': True}):
            with self.assertRaises(ValueError):
                compile_transaction_plan(self.spec, request, registered_source='source')
        with self.assertRaises(BackendUnavailableError):
            PyFluentBackend.apply_plan(None, self.plan)
        full = compile_transaction_plan(self.spec, {'solve_spec': True}, registered_source='source')
        self.plan.ops.append(full.ops[-2])
        self.assertFalse(is_initialization(self.plan))
        with self.assertRaises(BackendUnavailableError):
            PyFluentBackend.solve_plan(None, self.plan, self.fail)

    def test_dry_run_needs_no_grant_but_connect_and_apply_do(self):
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.run_dir.parent.parent])
        args = dict(run_dir=str(self.run_dir))
        server.call_tool('set_workflow_phase', dict(args, layer='frame'))
        result = server.call_tool('connect', args)
        self.assertEqual(result['error_code'], 'permission_denied')
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        request = dict(args, patch={'initialize_vof': True})
        result = server.call_tool('cfd_transaction', dict(request, dry_run=True))
        self.assertEqual(result['status'], 'preview')
        self.assertFalse(result['live_execution']['qualified'])
        result = server.call_tool('cfd_transaction', dict(request, idempotency_key='initial',
                                                         preview_sha256=result['preview_sha256']))
        self.assertEqual(result['error_code'], 'permission_denied')
        self.assertFalse(self.store.has_unresolved_transactions())

    def test_saga_checks_both_initial_files_and_rejects_worker_or_missing_qualify(self):
        backend = Mock(backend_status='available', backend_name='solver-double')
        backend.source_checkpoint.return_value = 'empty-owned:test'
        backend.rollback.return_value = dict(verified=True)
        self.plan.context['regional_setup'] = True
        executor = SagaExecutor(self.store, backend)
        args = dict(layer='solve', plan=self.plan)
        args.update(preview_sha256=executor.dry_run(**args)['preview_sha256'])
        grant = dict(scope='write-approved', grant_id='mock', approval_method='oob-tty', allow_actions=['solve'])

        def apply(plan, guard):
            root = self.run_dir / 'setup/physics' / guard.tx_id
            root.mkdir()
            observed = dict(plan.expected_readback)
            for name, key in [('configured.cas.h5', 'configured_case'), ('initial.cas.h5', 'initial_case'),
                              ('initial.dat.h5', 'initial_data')]:
                path = root / name
                path.write_bytes(name.encode())
                observed[key + '_sha256'] = sha256_file(path)
            observed.update(regional_topology={'cells': 2}, regional_settings={'time': 'steady'},
                            vof_initial=dict(patch=dict(case_sha256=observed['initial_case_sha256'],
                                                        data_sha256=observed['initial_data_sha256'])))
            if tamper:
                path.write_bytes(b'changed after readback')
            backend.readback.return_value = observed

        backend.solve_plan.side_effect = apply
        with patch.object(self.store, 'get_active_grant', return_value=grant):
            with self.assertRaises(SagaError):
                executor.execute(**args, idempotency_key='missing')
            grant['allow_actions'].append('qualify')
            with self.assertRaises(SagaError):
                executor.execute(**args, worker='worker', idempotency_key='worker')
            backend.solve_plan.assert_not_called()
            tamper = True
            failed = executor.execute(**args, idempotency_key='changed')
            self.assertEqual(failed['status'], 'rolled_back', failed)
            backend.rollback.assert_called_once()
            tamper = False
            ok = executor.execute(**args, idempotency_key='good')
            self.assertEqual(ok['status'], 'committed', ok)
            self.assertTrue(executor.execute(**args, idempotency_key='good')['duplicate'])
            self.assertEqual(backend.solve_plan.call_count, 2)
            view = ArtifactView(self.run_dir)
            summary = view.inspect(verify_hashes=True)
            self.assertEqual(summary['setup_snapshot']['phase'], 'vof_initialization_only')
            self.assertEqual(summary['final_integrity']['verdict'], 'UNKNOWN')
            from pyfluent_mcp_compat.regional_preflight import regional_preflight
            def preflight():
                with patch('pyfluent_mcp_compat.regional_preflight.inspect_paths', return_value={'status': 'ok'}):
                    return regional_preflight(self.run_dir)

            report = preflight()
            self.assertEqual(report['status'], 'blocked')
            self.assertEqual(report['blockers'], ['vof_solver_unqualified'])
            self.assertEqual(report['vof_initialization']['tx_id'], ok['tx_id'])
            self.assertFalse(report['vof_initialization']['qualified'])
            self.assertIsNone(report['vof_initialization']['max_abs_fraction_error'])
            data = self.run_dir / 'setup/physics' / ok['tx_id'] / 'initial.dat.h5'
            data.write_bytes(b'tampered')
            self.assertEqual(view.inspect(verify_hashes=True)['setup_snapshot']['reason'], 'unverified_vof_pair')
            report = preflight()
            self.assertEqual(report['blockers'], ['vof_phase_binding_unverified'])
            self.assertEqual(report['vof_initialization'], dict(status='unavailable', reason='unverified_vof_pair'))

    def run_initial(self):
        def setup(session, plan, run, guard, check):
            init.configure_phases(session, self.spec, guard)
            path = self.root / 'configured.cas.h5'
            shutil.copyfile(self.case, path)
            return dict(configured_case_sha256=sha256_file(path), regional_topology={})

        with patch.object(init, 'setup_case', setup), patch.object(init, '_topology', return_value=({}, {}, {})):
            return init.initialize_case(self.solver, self.plan, self.run_dir, self.guard, {})

    def test_compiled_field_contains_only_the_active_coordinate_planes(self):
        from omp_platform.tx.vof import compile_field_patch
        bbox = dict(min=[-1.] * 3, max=[1.] * 3)
        for i in range(3):
            hi = [2.] * 3
            hi[i] = .25
            self.spec['vof']['patch']['max_point_m'] = hi
            formula = compile_field_patch(self.spec, bbox)['formula']
            for j, axis in enumerate('xyz'):
                self.assertEqual(axis + '_coordinate' in formula, i == j)
            hi[(i + 1) % 3] = .5
            combined = compile_field_patch(self.spec, bbox)['formula']
            self.assertIn('xyz'[(i + 1) % 3] + '_coordinate', combined)

    def test_exact_discrete_mask_including_ties_on_both_sides(self):
        from omp_platform.post.vof import separating_planes
        cfg = dict(min_point_m=[0., -.5, -2.], max_point_m=[1., .5, 2.])
        points = np.array([[-.5, 0., 0.], [0., -.5, 0.], [.4, .5, 1.], [1., 0., 0.], [1.1, 1., .5]])
        planes = separating_planes(points, cfg)
        self.assertEqual(planes['changed_cells'], 0)
        self.assertEqual(planes['compared_cells'], 5)
        self.assertEqual(planes['min_point_m'], [-.25, -.5, -2.])
        self.assertEqual(planes['max_point_m'], [1.05, .75, 2.])
        points[-1, 0] = np.nextafter(1., np.inf)
        with self.assertRaisesRegex(ValueError, 'unrepresentable'):
            separating_planes(points, cfg)
        points[-1, 0] = np.nan
        with self.assertRaisesRegex(ValueError, 'invalid_cell_centroid'):
            separating_planes(points, cfg)

    def test_field_formula_cannot_be_injected_into_compiled_plan(self):
        self.plan.ops[2].params['field_patch']['formula'] = '0'
        self.assertFalse(is_initialization(self.plan))
        with self.assertRaises(BackendUnavailableError):
            PyFluentBackend.solve_plan(None, self.plan, self.fail)

    def test_sp0_field_parser_must_never_receive_exponent_tokens(self):
        from omp_platform.tx.vof import compile_field_patch
        bbox = dict(min=[-1.] * 3, max=[1.] * 3)
        self.spec['vof']['patch'].update(inside_fraction=1.e-7, outside_fraction=.123456,
                                         max_point_m=[1., 1., 2.e-8])
        field = compile_field_patch(self.spec, bbox)
        self.assertNotRegex(field['formula'], r'[0-9][Ee][-+]?\d')
        self.assertIn('0.00000002', field['formula'])
        self.assertIn('0.' + '0' * 29 + '1', field['formula'])
        self.assertFalse(field['command']['registers'])

    def test_named_phase_menus_secondary_patch_and_complete_pair(self):
        self.outlet['air'].multiphase.backflow_volume_fraction.value.set_state(0.)
        result = self.run_initial()
        self.assertFalse(result['qualified'])
        self.menu.change_phases_names.assert_called_once_with('air', 'water')
        self.menu.phase_domains.water.material.assert_called_once_with('yes', 'water-liquid')
        self.menu.phase_domains.air.material.assert_called_once_with('yes', 'air')
        field = self.plan.ops[2].params['field_patch']
        self.cff.define.assert_called_once_with(json.dumps(field['name']), json.dumps(field['formula']))
        self.assertTrue(field['command']['use_custom_field_function'])
        self.assertEqual(field['command']['domain'], 'air')
        self.assertEqual(self.initialization.mock_calls,
                         [call.standard_initialize(), call.patch.calculate_patch(**field['command'])])
        observation = result['vof_initial']
        self.assertFalse(observation['cutoff']['mapping_confirmed'])
        self.assertEqual(observation['patch']['phase_groups'], {'air': 'phase-2', 'water': 'phase-3'})
        self.assertAlmostEqual(observation['patch']['regions']['rotor']['phase_volume_m3']['air'], 1/6)
        self.assertEqual(observation['patch']['max_abs_fraction_error'], 0.)
        self.assertTrue(all(len(args.args) == 1 for args in self.solver.rp_vars.call_args_list))

    def test_residual_conflict_blocks_before_assignment(self):
        self.equations['vf-water'] = self.equations.pop('vf-air')
        with self.assertRaisesRegex(ValueError, 'phase_order_unconfirmed'):
            self.run_initial()
        self.menu.phase_domains.water.material.assert_not_called()
        self.initialization.standard_initialize.assert_not_called()

    def test_same_material_in_one_zone_or_wrong_viscosity_blocks_before_patch(self):
        self.threads[1][2][0] = ('material', 'air')
        with self.assertRaisesRegex(ValueError, 'zone_material_mismatch'):
            self.run_initial()
        self.threads[1][2][0] = ('material', 'water-liquid')
        self.solver.settings.setup.materials.fluid['air'].viscosity.value.set_state(.001003)
        with self.assertRaisesRegex(ValueError, 'properties_mismatch'):
            self.run_initial()
        self.initialization.standard_initialize.assert_not_called()

    def test_wrong_saved_density_even_if_settings_and_fraction_are_right(self):
        with h5py.File(self.data, 'r+') as dat:
            dat['results/1/phase-2/cells/SV_DENSITY/1'][1] = 998.2
        with self.assertRaisesRegex(ValueError, 'field_properties'):
            self.run_initial()

    def test_nonzero_reload_and_missing_cutoff(self):
        del self.values['vof/implicit-low-limit']
        with self.assertRaisesRegex(ValueError, 'native_controls_unconfirmed'):
            self.run_initial()
        self.values['vof/implicit-low-limit'] = 1.e-6
        self.solver.settings.file.read_case_data.side_effect = lambda **kw: self.values.update({'flow-time': .01})
        with self.assertRaisesRegex(ValueError, 'nonzero_solver_counters'):
            self.run_initial()
