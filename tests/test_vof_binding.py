"""VOF observations with an isolated solver double. No process, license or user files."""
import contextlib
import io
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser
from omp_platform.store import sha256_file
from pyfluent_mcp_compat.backends.vof_binding import backflow_composition, phase_order
from pyfluent_mcp_compat.backends.vof_controls import compare_controls
from pyfluent_mcp_compat.backends.vof_cutoff import compare_cutoff, reported_limits
from pyfluent_mcp_compat.vof_native import compare_case_properties
from tests.test_regional_preflight import Group
from tests.test_vof import raw, compile_demo
from tests.test_vof_native import SavedPairFixture, properties, native_values
from tests.test_wave2_compressible_farfield import _FakeNode as Node


class Binding(unittest.TestCase):
    def setUp(self):
        self.spec, _ = compile_demo(raw())
        self.vof = self.spec['vof']
        self.activity = dict(air=True, water=False)
        self.controls = compare_controls(self.vof, 'vof', native_values())['controls']

    def test_arbitrary_ids_names_and_iteration_order(self):
        config = dict(primary='zinc', secondary='argon')
        for names in [('argon', 'zinc'), ('zinc', 'argon')]:
            result = phase_order(config, names, ['continuity', 'vf-argon'], False, dict(zinc=False, argon=True))
            self.assertTrue(result['matches_spec'])
            self.assertEqual(result['roles'], config)
        rows = properties() + [('residuals/settings', [['vf-air']]), ('mp/phase-continuity/n-phase?', False)]
        rows[2][1][0][0][0] = 77
        result = compare_case_properties(rows, self.spec)
        self.assertEqual(result['phase_order']['residual_secondary'], 'air')
        self.assertIsNone(result['phase_order']['roles'])

    def test_inactive_snapshot_and_solve_all_not_evidence(self):
        rows = properties() + [('residuals/settings-transient', [['vf-water']]), ('mp/phase-continuity/n-phase?', False)]
        self.assertEqual(compare_case_properties(rows, self.spec)['phase_order']['residuals'], [])
        for eq, all_phases, state in [([], False, self.activity), (['vf-air'], True, self.activity),
                                      (['vf-air'], 0, self.activity), (['vf-air'], None, self.activity),
                                      (['vf-air', 'vf-water'], False, self.activity),
                                      (['vf-air'], False, dict(air=True)),
                                      (['vf-air'], False, dict(water=None, air=True)),
                                      (['vf-air'], False, dict(water=True, air=True))]:
            order = phase_order(self.vof, ['water', 'air'], eq, all_phases, state)
            self.assertIsNone(order['roles'])

    def test_evidence_conflicts_and_spec_reversal_are_distinct(self):
        eq = ['vf-water']
        conflict = phase_order(self.vof, ['water', 'air'], eq, False, self.activity)
        self.assertEqual(conflict['state'], 'conflict')
        reversed_order = phase_order(self.vof, ['water', 'air'], eq, False, dict(air=False, water=True))
        self.assertFalse(reversed_order['matches_spec'])
        self.assertEqual(reversed_order['roles']['primary'], 'air')

    def test_reversed_phase_order_can_still_have_the_requested_composition(self):
        activity = dict(water=True, air=False)
        order = phase_order(self.vof, ['water', 'air'], ['vf-water'], False, activity)
        conditions = dict(water=dict(active=True, method='Backflow Volume Fraction', option='value', value=0))
        self.assertFalse(order['matches_spec'])
        composition = backflow_composition(self.vof, order, conditions)
        self.assertTrue(composition['matches_spec'])
        self.assertEqual(composition['fractions'], {'air': 1., 'water': 0.})
        conditions['water']['method'] = 'From Neighboring Cell'
        self.assertIsNone(backflow_composition(self.vof, order, conditions))

    def test_cutoff_summary_label_scope_and_correspondence(self):
        text = ('Velocity limiting VOF cutoff 0.99\nVolume fraction filtering cut-off 0.01\n'
                'volume fraction cutoff = 1e-6\nExplicit VOF Cutoff 1.0e-4\n')
        report = reported_limits(text)
        self.assertEqual(report, [1.e-6])
        limits = {'vof/explicit-low-limit': 1.e-6}
        self.assertEqual(compare_cutoff(self.controls, limits)['state'], 'ambiguous_defaults')
        result = compare_cutoff(self.controls, limits, report=report)
        self.assertEqual(result['state'], 'value_corroborated')
        self.assertFalse(result['mapping_confirmed'])
        self.assertEqual(compare_cutoff(self.controls, limits, setting=0., report=report)['state'], 'conflict')
        self.assertEqual(compare_cutoff(self.controls, {}, report=report * 2)['state'], 'ambiguous_summary')
        self.assertEqual(compare_cutoff(self.controls, {}, setting=False)['state'], 'invalid_setting')
        self.assertEqual(compare_cutoff(self.controls, {}, report=[float('inf')])['state'], 'invalid_summary')

    def test_missing_or_inactive_candidate_cannot_pass_from_report(self):
        for model, scheme in [('off', 0), ('vof', 1)]:
            values = {**native_values(), 'mp/scheme-type': scheme}
            checks = compare_controls(self.vof, model, values)['controls']
            self.assertEqual(compare_cutoff(checks, {}, report=[1.e-6])['state'], 'unconfirmed')


class SolverFixture(SavedPairFixture):
    def setUp(self):
        super().setUp()
        mp = NS(models=Node('vof'), number_of_phases=Node(2))
        self.values = {**native_values(), 'number-of-iterations': 12, 'flow-time': 0.,
                       'mp/phase-continuity/n-phase?': False, 'vof/explicit-low-limit': 1.e-6}
        self.cells = Group()
        for zone in ('mrf', 'tank'):
            phases = Group(air=NS(general=NS(material=Node('air'))),
                           water=NS(general=NS(material=Node('water-liquid'))))
            self.cells[zone] = NS(phase=phases)
        self.outlet = Group()
        for name, active in [('water', False), ('air', True)]:
            volume = NS(option=Node('value'), value=Node(1.), is_active=lambda v=active: v)
            self.outlet[name] = NS(multiphase=NS(volume_frac_spec_method=Node('Backflow Volume Fraction', active=active),
                                                 backflow_volume_fraction=volume))
        setup = NS(models=NS(multiphase=mp), cell_zone_conditions=NS(fluid=self.cells),
                   boundary_conditions=NS(pressure_outlet={'tank_top': NS(phase=self.outlet)}))
        def constant(value):
            return NS(option=Node('constant'), value=Node(value))
        setup.materials = NS(fluid={m['name']: NS(density=constant(m['density_kg_m3']),
                                                   viscosity=constant(m['viscosity_pa_s']))
                                    for m in self.spec['materials'].values()})
        self.equations = Group({'continuity': {}, 'vf-air': {}})
        solution = NS(monitor=NS(residual=NS(equations=self.equations)))
        def summary(*, write_to_file, file_name):
            self.assertTrue(write_to_file)
            Path(file_name).write_text('Volume Fraction Cutoff = 1e-6', encoding='ascii')
        def load(*, file_name):
            path = Path(file_name)
            self.assertNotEqual(path, self.case)
            self.assertEqual(sha256_file(path), sha256_file(self.case))
            self.assertEqual(sha256_file(path.with_name('reopen.dat.h5')), sha256_file(self.data))
        settings = NS(setup=setup, solution=solution, file=NS(read_case_data=Mock(side_effect=load)),
                      results=NS(report=NS(summary=summary)))
        self.solver = NS(settings=settings, health_check=NS(is_serving=True),
                         get_fluent_version=lambda: NS(value='24.2.0'), rp_vars=Mock(side_effect=self.values.__getitem__),
                         application_runtime=NS(get_build_info=lambda: NS(build_id=123)))
        self.backend = Mock()
        self.backend._require_session.return_value = self.solver
        self.backend.disconnect.return_value = dict(exited=True)
        fake = patch('pyfluent_mcp_compat.vof_reopen.PyFluentBackend', return_value=self.backend)
        self.factory = fake.start()
        self.addCleanup(fake.stop)
        self.argv = ['vof-native-check', str(self.run_dir), '--reopen', '--case', str(self.case),
                     '--data', str(self.data)]


class Reopen(SolverFixture):
    def probe(self, expected=2):
        result = []
        self.assertEqual(dispatch_extended_command(build_parser().parse_args(self.argv), result.append), expected)
        return result[0]

    def test_one_core_no_iterations_and_copied_files(self):
        result = self.probe(0)
        self.assertEqual(result['iterations_requested'], 0)
        self.assertEqual(result['license_probe'], 'PROBE_PASS')
        self.assertFalse(result['live_solve'] or result['qualified'] or result['writable'])
        self.assertTrue(result['counters_unchanged'])
        self.assertEqual(result['phase_binding']['order']['case_groups'], dict(primary='phase-3', secondary='phase-2'))
        self.assertTrue(all(len(c.args) == 1 and not c.kwargs for c in self.solver.rp_vars.call_args_list))
        self.assertFalse(result['cutoff']['mapping_confirmed'])
        self.backend.disconnect.assert_called_once()

    def test_property_drift_despite_matching_zone_names(self):
        import h5py
        self.solver.settings.setup.materials.fluid['air'].density.value = Node(1000.)
        with h5py.File(self.data, 'r+') as f:
            del f['results/1/phase-2/cells/SV_DENSITY']
            f['results/1/phase-2/cells/SV_VOF/1'][0] = 4.e-7
            f['results/1/phase-3/cells/SV_VOF/1'][0] = 1. - 4.e-7
        result = self.probe()
        self.assertCountEqual(result['mismatches'], ['live_properties', 'saved_properties'])
        self.assertFalse(result['phase_binding']['binding_matches'])
        air = result['saved_phase_fields']['fields']['air']
        self.assertEqual(air['properties']['density_kg_m3']['state'], 'missing')
        self.assertEqual(air['below_spec_cutoff'], 1)

    def test_reversed_order_and_materials(self):
        self.equations.clear()
        self.equations['vf-water'] = {}
        self.outlet['water'], self.outlet['air'] = self.outlet['air'], self.outlet['water']
        self.cells['mrf'].phase['water'].general.material = Node('air')
        result = self.probe()
        self.assertIn('phase_order', result['mismatches'])
        self.assertIn('zone_materials', result['mismatches'])
        self.assertFalse(result['phase_binding']['binding_matches'])

    def test_inactive_or_missing_phase_and_missing_cutoff_report(self):
        del self.outlet['water']
        self.solver.settings.results.report.summary = Mock(side_effect=RuntimeError('missing'))
        result = self.probe()
        self.assertIn('phase_order', result['mismatches'])
        self.assertIn('cutoff_value', result['mismatches'])
        self.assertEqual(result['cutoff']['state'], 'ambiguous_defaults')

    def test_stale_profile_and_invalid_pair_never_launch(self):
        with patch.dict(self.profile, operation_evidence=dict(reason='profile_sha256_mismatch')):
            self.assertIn('profile', self.probe()['reason'])
        self.data.write_bytes(b'invalid')
        self.probe()
        self.factory.assert_not_called()

    def test_extra_server_fields_and_conflicting_report(self):
        mp = self.solver.settings.setup.models.multiphase
        mp.path = 'setup/models/multiphase'
        mp.flproxy = NS(get_var=Mock(return_value={'vof-parameters': {'vof-cutoff': 0.}}))
        result = self.probe()
        self.assertEqual(result['cutoff']['state'], 'conflict')
        mp.flproxy.get_var.assert_called_once_with(mp.path)

    def test_changed_iteration_counter_and_wrong_build_block(self):
        self.solver.application_runtime.get_build_info = lambda: NS(build_id=456)
        result = self.probe()
        self.assertEqual(result['failed_stage'], 'build')
        self.solver.settings.file.read_case_data.assert_not_called()
        self.solver.application_runtime.get_build_info = lambda: NS(build_id=123)
        self.solver.settings.results.report.summary = lambda **kw: self.values.update({'number-of-iterations': 13})
        self.assertEqual(self.probe()['failed_stage'], 'readback')

    def test_drift_disconnect_and_no_exception_leaks(self):
        self.solver.settings.file.read_case_data.side_effect = RuntimeError('private diagnostic')
        result = self.probe()
        self.assertEqual(result['failed_stage'], 'read_case_data')
        self.assertNotIn('private diagnostic', str(result))
        self.backend.disconnect.assert_called_once()
        self.solver.settings.file.read_case_data.side_effect = None
        self.backend.disconnect.return_value = dict(exited=False)
        self.assertFalse(self.probe()['session_exited'])

    def test_delayed_windows_release_does_not_erase_observations(self):
        import shutil
        remove = shutil.rmtree
        calls = []
        def delayed(path):
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError('locked transcript')
            remove(path)
        with patch('pyfluent_mcp_compat.vof_reopen.shutil.rmtree', delayed):
            result = self.probe(0)
        self.assertEqual(result['cleanup'], 'removed')
        self.assertEqual(len(calls), 2)
        self.assertTrue(result['live_observed'])

    def test_permanent_lock_blocks_but_preserves_data(self):
        import shutil
        with patch('pyfluent_mcp_compat.vof_reopen.shutil.rmtree', side_effect=PermissionError) as remove, \
                patch('pyfluent_mcp_compat.vof_reopen.time.sleep'):
            result = self.probe()
        shutil.rmtree(remove.call_args.args[0])
        self.assertEqual(result['cleanup'], 'incomplete')
        self.assertIn('phase_binding', result)
        self.assertTrue(result['session_exited'])

    def test_readback_cannot_fall_through_to_normal_reopen(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_parser().parse_args([*self.argv, '--iterations', '1'])
        self.argv = self.argv[:-2]
        self.assertIn('paired_data', self.probe()['reason'])
        self.factory.assert_not_called()
