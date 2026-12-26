"""Native VOF diagnostics. Temporary CFF files and read-only solver doubles only."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import h5py

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, sha256_file
from pyfluent_mcp_compat.backends.vof_controls import compare_controls, inspect_native_controls
from pyfluent_mcp_compat.vof_native import compare_case_properties, inspect_case
from tests.test_vof import compile_demo, raw, two_tetrahedra


def native_values():
    return {'mp/scheme-type': 0, 'implicit-bf?': True, 'vof/implicit-low-limit': 1.e-6}


def properties():
    phases = [[[3, 'phase-domain', 'water'], ('material', 'water-liquid')],
              [[2, 'phase-domain', 'air'], ('material', 'air')]]
    return [('sg-mphase?', False), ('case-config', [('sg-mphase?', 'vof')]),
            ('domains', phases), ('rp-unsteady?', False), *native_values().items(),
            ('vof/explicit-low-limit', 1.e-6), ('mp/implicit-vof-low-limit', 0.)]


class ReadOnlyControls(unittest.TestCase):
    def setUp(self):
        self.spec, _ = compile_demo(raw())
        self.vof = self.spec['vof']
        self.model = NS(get_state=Mock(return_value='vof'))
        self.values = native_values()
        self.session = NS(settings=NS(setup=NS(models=NS(multiphase=NS(models=self.model)))),
                          rp_vars=Mock(side_effect=self.values.__getitem__))

    def test_read_only_fixed_names_and_no_signature_on_match(self):
        result = inspect_native_controls(self.session, self.spec)
        self.assertCountEqual(self.session.rp_vars.mock_calls, [call(key) for key in self.values])
        self.assertTrue(result['values_consistent'])
        self.assertEqual(result['controls']['cutoff']['state'], 'candidate_match')
        self.assertFalse(result['writable'] or result['qualified'])

    def test_missing_key_does_not_mask_other_readings(self):
        del self.values['implicit-bf?']
        result = inspect_native_controls(self.session, self.spec)
        self.assertFalse(result['values_consistent'])
        self.assertEqual(result['controls']['implicit_body_force']['state'], 'missing')
        self.assertEqual(result['controls']['formulation']['state'], 'match')

    def test_model_drift_or_inactive(self):
        self.model.get_state.side_effect = ['off', 'vof', 'off']
        inactive = inspect_native_controls(self.session, self.spec)
        self.assertFalse(inactive['values_consistent'])
        self.session.rp_vars.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'model_changed'):
            inspect_native_controls(self.session, self.spec)

    def test_explicit_null_and_incorrect_types(self):
        for value, state in [(1, 'mismatch'), (-1, 'invalid'), (False, 'invalid'), (0., 'invalid')]:
            self.values['mp/scheme-type'] = value
            checks = compare_controls(self.vof, 'vof', self.values)['controls']
            self.assertEqual(checks['formulation']['state'], state)
            self.assertEqual(checks['cutoff']['state'], 'implicit_scheme_unconfirmed')
        for value in [1, 0, 'true', None]:
            result = compare_controls(self.vof, 'vof', {**native_values(), 'implicit-bf?': value})
            self.assertEqual(result['controls']['implicit_body_force']['state'], 'invalid')

    def test_implicit_cutoff_range_and_nonfinite_readings(self):
        for value in (0., 1.e-6):
            config = raw()
            config['vof']['cutoff'] = value
            spec, _ = compile_demo(config)
            self.values['vof/implicit-low-limit'] = value
            self.assertTrue(compare_controls(spec['vof'], 'vof', self.values)['values_consistent'])
        for value in (-1.e-9, 1.01e-6, float('nan'), float('inf'), False):
            config['vof']['cutoff'] = value
            with self.assertRaises(ValueError):
                compile_demo(config)
            self.values['vof/implicit-low-limit'] = value
            result = compare_controls(self.vof, 'vof', self.values)
            self.assertEqual(result['controls']['cutoff']['state'], 'invalid')
            json.dumps(result, allow_nan=False)

    def test_nested_model_and_distinct_limit_names(self):
        rows = properties()
        result = compare_case_properties(rows, self.spec)
        self.assertTrue(result['values_consistent'])
        self.assertEqual(result['cutoff_context']['same_as_candidate'], ['vof/explicit-low-limit'])
        self.assertEqual(result['phase_domains']['water']['domain_id'], 3)
        rows.remove(('vof/implicit-low-limit', 1.e-6))
        self.assertEqual(compare_case_properties(rows, self.spec)['controls']['cutoff']['state'], 'missing')

    def test_dormant_defaults_are_not_vof(self):
        rows = properties()
        for mode in (False, 'drift-flux', None):
            rows[1] = ('case-config', [('sg-mphase?', mode)] if mode is not None else [])
            report = compare_case_properties(rows, self.spec)
            self.assertFalse(report['values_consistent'])
            for check in report['controls'].values():
                self.assertEqual(check['state'], 'model_unknown' if mode is None else 'inactive')

    def test_duplicate_properties_or_domain_ids(self):
        for row in properties()[1:7]:
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                compare_case_properties([*properties(), row], self.spec)
        rows = properties()
        rows[2][1][1][0][0] = 3
        with self.assertRaisesRegex(ValueError, 'ambiguous_phase_domain'):
            compare_case_properties(rows, self.spec)


class SavedPairFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config = raw()
        mesh = root / Path(config['source']['rel_path']).name
        two_tetrahedra(mesh)
        config['source'].update(cell_count=2, sha256=sha256_file(mesh))
        project = Path(init_project(root / 'tmp', 'native-test')['project_dir'])
        register_input_file(project, mesh, category='geometry')
        prompt = root / 'scope.md'
        prompt.write_text('Offline test', encoding='utf8')
        register_input_file(project, prompt, category='prompts')
        config['project_slug'] = project.name
        (project / 'project.json').write_text(json.dumps(config), encoding='utf8')
        self.run_dir = Path(init_project_run(project, decision='Read settings', run_id='native')['run_dir'])
        self.spec = RunStore(self.run_dir).verify_spec_snapshot_integrity()['spec']
        self.case, self.data = root / 'saved.cas.h5', root / 'saved.dat.h5'
        two_tetrahedra(self.case)
        with h5py.File(self.case, 'r+') as cas, h5py.File(self.data, 'w') as dat:
            for f in (cas, dat):
                f['settings/Version'] = [b'24.2']
                f['settings/Solver'] = [b'ANSYS_FLUENT']
                f['settings/Origin'] = [b'ANSYS_FLUENT 24.2 Build 123']
            cas['settings/Rampant Variables'] = [b'synthetic']
            cas['settings/Thread Variables'] = [b'synthetic']
            dat['settings/Case File'] = [self.case.name.encode()]
            dat['results/1/phase-2/cells/SV_VOF/1'] = [0., 1.]
            dat['results/1/phase-3/cells/SV_VOF/1'] = [1., 0.]
            for domain, name in [(2, 'air'), (3, 'water')]:
                cells = dat[f'results/1/phase-{domain}/cells']
                cells['SV_DENSITY/1'] = [self.spec['materials'][name]['density_kg_m3']] * 2
                cells['SV_MU_LAM/1'] = [self.spec['materials'][name]['viscosity_pa_s']] * 2
        self.profile = dict(verdict='EVIDENCE-COMPLETE', build_id='123', product_version='24.2.0',
                            service_pack=0, operation_evidence=dict(reason='binding_matched'))
        self.rows = properties()
        self.threads = [[39, [i, 'fluid', zone, domain], [('material', mat)]]
                        for i, zone in enumerate(('mrf', 'tank'), start=1)
                        for domain, mat in ((2, 'air'), (3, 'water-liquid'))]
        for target, value in [('profile.verify_profile', self.profile), ('vof_native._read_properties', self.rows),
                              ('vof_native._thread_rows', self.threads)]:
            mocked = patch('pyfluent_mcp_compat.' + target, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)


class SavedControls(SavedPairFixture):
    def cli(self, expected):
        args = build_parser().parse_args(['vof-native-check', str(self.run_dir), '--case', str(self.case),
                                          '--data', str(self.data)])
        results = []
        self.assertEqual(dispatch_extended_command(args, results.append), expected)
        return results[0]

    def test_diagnostic_without_solver_or_qualification(self):
        result = self.cli(0)
        self.assertFalse(result['qualified'] or result['live_solve'] or result['runtime_verified'])
        self.assertIn('cutoff_mapping', result['unverified'])
        self.assertEqual(result['phase_fields']['max_abs_closure_error'], 0.)
        self.assertEqual(result['phase_fields']['fields']['water']['group'], 'phase-3')
        self.assertIsNone(RunStore(self.run_dir).get_active_grant())

    def test_foreign_build_binding_and_duplicated_material(self):
        self.profile.update(build_id='999', operation_evidence=dict(reason='profile_sha256_mismatch'))
        self.rows[2][1][0][1] = ('material', 'air')
        self.assertCountEqual(self.cli(2)['mismatches'],
                              ['phase_material_names', 'profile_build', 'profile_binding', 'saved_zone_bindings'])

    def test_saved_threads_require_consistent_ids_domains_and_coverage(self):
        self.threads.reverse()
        self.assertTrue(self.cli(0)['saved_zones']['matches_domains'])
        self.threads.append(self.threads[0])
        self.assertIn('duplicate_vof_phase_thread', self.cli(2)['reason'])
        self.threads.pop()
        self.threads.pop()
        self.assertFalse(self.cli(2)['saved_zones']['complete'])
        self.threads[0][1][0] = 999
        self.assertIn('vof_thread_zone_mismatch', self.cli(2)['reason'])

    def test_invalid_data_ignored_until_requested_and_snapshot_required(self):
        with h5py.File(self.data, 'r+') as dat:
            dat['results/1/phase-3/cells/SV_VOF/1'][0] = .5
        self.assertNotIn('phase_fields', inspect_case(self.case, self.spec))
        self.assertEqual(self.cli(2)['mismatches'], ['phase_field_closure'])
        with h5py.File(self.data, 'r+') as dat:
            dat['settings/Case File'][0] = b'other'
        self.assertIn('different Case', self.cli(2)['reason'])
        (self.run_dir / 'input/spec-snapshot.json').write_text('{}', encoding='utf8')
        self.assertIn('spec-snapshot', self.cli(2)['reason'])
