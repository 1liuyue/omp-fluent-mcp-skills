"""VOF diagnostic constraints and negative readbacks without a Fluent license."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import h5py
import numpy as np

from omp_platform.post.cff_reader import read_cff_face_field_merged
from omp_platform.post.vof_balance import balance
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.vof_probe import is_probe
from pyfluent_mcp_compat.backends.vof_contrast import detailed_limit
from pyfluent_mcp_compat.backends.vof_probe import turbulence
from tests.test_vof import compile_demo, raw


class Diagnostic(unittest.TestCase):
    def setUp(self):
        self.spec, _ = compile_demo(raw())

    def plan(self, **kw):
        return compile_transaction_plan(self.spec, kw, registered_source='registered')

    def test_compiled_double_probe(self):
        first = self.plan(prepare_vof=True)
        self.assertTrue(is_probe(first))
        self.assertEqual(first.ops[-1].params['iterations'], 0)
        self.assertEqual(first.ops[1].params['writes'], [5.e-7, 1.e-6])
        seed = first.ops[2].params
        self.assertAlmostEqual(seed['k_m2_s2'], .02137756313276)
        self.assertAlmostEqual(seed['omega_s_inv'], 2127.525774588)
        first.ops[1].params['writes'][0] = 0.
        self.assertFalse(is_probe(first))
        batch = self.plan(probe_vof_batch=True)
        self.assertTrue(is_probe(batch))
        self.assertEqual(batch.ops[-1].params['iterations'], 10)
        batch.ops[-2].params['iterations'] += 1
        self.assertFalse(is_probe(batch))

    def test_scope(self):
        for patch in [dict(prepare_vof=1), dict(prepare_vof=True, probe_vof_batch=True),
                      dict(probe_vof_batch=True, solve_spec=True)]:
            with self.assertRaises(ValueError):
                self.plan(**patch)
        self.spec['solution']['stages'][0]['monitor']['batch_iterations'] = 11
        with self.assertRaisesRegex(ValueError, 'out_of_range'):
            self.plan(probe_vof_batch=True)

    def test_summary_never_uses_filter_or_stale_report(self):
        session = Mock()
        report = session.settings.results.report.multiphase_summary
        report.verbosity_option.allowed_values.return_value = ['basic', 'detailed']
        with tempfile.TemporaryDirectory() as tmp:
            for i, count in enumerate([0, 1, 2]):
                path = Path(tmp) / f'{i}.txt'
                def write(**kw):
                    path.write_text(' - Volume Fraction Filtering Cut-Off = 0.11\n' +
                                    '   - Volume Fraction Cut-Off = 5.00e-07\n' * count)
                report.side_effect = write
                if count == 1:
                    self.assertEqual(detailed_limit(session, path)['value'], 5.e-7)
                    with self.assertRaisesRegex(ValueError, 'exists'):
                        detailed_limit(session, path)
                else:
                    with self.assertRaisesRegex(ValueError, 'limit_count'):
                        detailed_limit(session, path)

    def test_phase_flux_and_inventory(self):
        row = dict(water=-1., air=1., mixture=0.)
        flow = {'tank_top': dict(row), 'mrf-tank': dict(row)}
        volumes = dict(water=2., air=1.)
        links = {'mrf-tank': dict(c0_region='rotor')}
        result = balance(self.spec, volumes, volumes, flow, links)
        self.assertFalse(result['within_mass_tolerance'])
        self.assertTrue(result['primary_volume_within_tolerance'])
        self.assertEqual(result['regional_net_kg_s']['vessel']['water'], 0.)
        self.assertEqual(result['regional_net_kg_s']['rotor']['water'], -1.)
        del flow['tank_top']['water']
        with self.assertRaisesRegex(ValueError, 'missing_vof_mass_flow'):
            balance(self.spec, volumes, volumes, flow, links)

    def test_residual_evidence_requires_exact_iteration_window(self):
        from pyfluent_mcp_compat.backends.vof_batch import iterations

        limits = self.spec['solution']['stages'][0]['monitor']['residual_limits']
        header = 'iter ' + ' '.join(limits) + ' time/iter\n'
        def row(i):
            return str(i) + ' 1e-1' * len(limits) + ' 0:00:01 ' + str(10-i) + '\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'iterations.trn'
            path.write_text(header + ''.join(row(i) for i in range(1, 11)))
            result = iterations(path, 10, limits)
            self.assertEqual(len(result['rows']), 10)
            self.assertFalse(result['residuals_within_limits'])
            for bad in (range(2, 11), range(1, 10), [1, 2, 4, 5, 6, 7, 8, 9, 10]):
                path.write_text(header + ''.join(row(i) for i in bad))
                with self.assertRaises(ValueError):
                    iterations(path, 10, limits)

    def test_default_or_negative_evidence_cannot_authorize_iteration(self):
        from omp_platform.tx.vof_probe import verified_preparation

        self.assertFalse(verified_preparation({}, self.spec))
        proof = dict(vof_checks_verified=True, ready_for_batch=True, iterations=0, qualified=False,
                     cutoff=dict(mapping_confirmed=False, samples=[]))
        self.assertFalse(verified_preparation(proof, self.spec))
        proof['cutoff'].update(mapping_confirmed=True, rp_variable='vof/implicit-low-limit',
                              samples=[dict(raw=1.e-6)] * 4)
        self.assertFalse(verified_preparation(proof, self.spec))

    def test_sp0_preparation_and_unstable_first_batch_are_distinct(self):
        import csv
        import json
        from omp_platform.tx.vof_probe import verified_preparation

        folder = Path(__file__).resolve().parents[1] / 'demo/multiphase/11-steady-vortex'
        receipt = json.loads((folder / 'batch_readback.json').read_bytes())
        prep = receipt['preparation']
        result = receipt['batch']['readback']
        self.assertEqual(result['parent_tx_id'], prep['tx_id'])
        self.assertTrue(verified_preparation(prep['readback'], self.spec))
        self.assertFalse(verified_preparation(result, self.spec))
        self.assertFalse(receipt['physical_criteria_met'])
        self.assertFalse(result['qualified'])
        self.assertFalse(result['inventory']['balance']['within_mass_tolerance'])
        self.assertGreater(result['inventory']['balance']['relative_volume_change']['water'],
                           self.spec['vof']['phase_volume_rel_tol'])
        self.assertFalse(result['progress']['residuals_within_limits'])
        self.assertEqual(result['iterations'], 10)
        self.assertEqual(result['flow_time_s'], 0)
        for phase in ('baseline', 'inventory'):
            for row in result[phase]['report_plus_cff_kg_s'].values():
                self.assertLess(max(map(abs, row.values())), 1.e-10)
        with (folder / 'residuals.csv').open(encoding='ascii') as f:
            rows = list(csv.DictReader(f))
        for i, (row, actual) in enumerate(zip(rows, result['progress']['rows'], strict=True), 1):
            self.assertEqual(actual['iter'], i)
            self.assertEqual(int(row.pop('iteration')), i)
            self.assertEqual({k: float(v) for k, v in row.items()}, actual['values'])
        for key in ('saved', 'reloaded'):
            seed = prep['readback']['turbulence'][key]
            self.assertEqual(seed['at_limit'], 0)
            seed['at_limit'] = 1
            self.assertFalse(verified_preparation(prep['readback'], self.spec))
            seed['at_limit'] = 0
        prep['readback']['cutoff']['samples'][1]['report']['value'] = 1.e-6
        self.assertFalse(verified_preparation(prep['readback'], self.spec))

    def test_cold_reopens_match_original_pairs_without_qualifying_the_solution(self):
        import json

        folder = Path(__file__).resolve().parents[1] / 'demo/multiphase/11-steady-vortex'
        original = json.loads((folder / 'batch_readback.json').read_bytes())
        cold = json.loads((folder / 'sp0_cold_readback.json').read_bytes())
        self.assertFalse(cold['qualified'] or cold['static_pressure_patch_verified'])
        self.assertEqual(cold['live_iterations_requested'], 0)
        for key in ('profile_sha256', 'spec_sha256', 'source_sha256'):
            self.assertEqual(cold[key], original[key])
        for key, iterations in [('preparation', 0), ('batch', 10)]:
            pair = cold['pairs'][key]
            prior = original[key]['readback']
            self.assertEqual(pair['parent_tx_id'], original[key]['tx_id'])
            self.assertEqual(pair['hashes'], {k: prior[k + '_sha256'] for k in ('case', 'data')})
            self.assertEqual(pair['counters'], dict(iterations=iterations, flow_time_s=0.))
            self.assertTrue(pair['counters_unchanged'] and pair['session_exited'])
            self.assertEqual(pair['cleanup'], 'removed')
            self.assertEqual(pair['status'], 'ok')
            self.assertTrue(pair['zone_material_evidence']['named_phase_fields_match'])
            zones = pair['native_fields']
            self.assertEqual(sum(row['cells'] for row in zones.values()), self.spec['source']['cell_count'])
            for row in zones.values():
                check = row['fraction_check']
                self.assertEqual(check['cells'], row['cells'])
                self.assertTrue(check['within_bounds'])
                self.assertLessEqual(check['max_abs_closure_error'], 1.e-7)
            live = pair['existing_reports']
            saved = prior['reloaded']
            changes = pair['max_abs_change_from_original_reloaded']
            self.assertGreater(live['area_m2'], 0.)
            self.assertEqual(changes['area_m2'], abs(live['area_m2'] - saved['area_m2']))
            offsets = [abs(live['position_m'][name] - value) for name, value in saved['position_m'].items()]
            self.assertEqual(changes['position_m'], max(offsets))
            self.assertLess(max(offsets), 1.e-4)
            for field in ('phase_volume_m3', 'mass_flow_kg_s'):
                self.assertEqual(live[field].keys(), saved[field].keys())
                for name, values in saved[field].items():
                    self.assertEqual(live[field][name].keys(), values.keys())
                    for phase, value in values.items():
                        self.assertAlmostEqual(live[field][name][phase], value, delta=1.e-10)
            cff = original['batch']['readback']['baseline' if key == 'preparation' else 'inventory']
            for zone, row in cff['raw_cff_flux_sums'].items():
                for phase, value in row.items():
                    self.assertAlmostEqual(live['mass_flow_kg_s'][zone][phase], -value, delta=1.e-10)
        self.assertFalse(cold['phase_inventory_within_tolerance'])
        self.assertGreater(cold['phase_inventory_change_relative']['water'], cold['phase_volume_rel_tol'])

    def test_phase_shards_and_limiter(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)/'initial.dat.h5'
            seed = dict(k_m2_s2=1., omega_s_inv=2., target_max_ratio=10.)
            with h5py.File(data, 'w') as f:
                for name, value in [('SV_K', 1.), ('SV_O', 2.), ('SV_MU_LAM', .001), ('SV_MU_T', .01)]:
                    f[f'results/1/phase-1/cells/{name}/1'] = np.full(3, value)
                for i in (1, 2):
                    d = f.create_dataset(f'results/1/phase-3/faces/SV_FLUX/{i}', data=[float(i)])
                    d.attrs['minId'] = d.attrs['maxId'] = 3-i
            np.testing.assert_equal(read_cff_face_field_merged(data, phase_group='phase-3')['values'], [2., 1.])
            self.assertEqual(turbulence(data, 3, seed, 1.e5, initial=True)['at_limit'], 0)
            for bad in (100., np.inf, np.nan):
                with h5py.File(data, 'r+') as f:
                    f['results/1/phase-1/cells/SV_MU_T/1'][1] = bad
                with self.assertRaises(ValueError):
                    turbulence(data, 3, seed, 1.e5, initial=True)
