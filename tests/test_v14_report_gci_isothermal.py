"""v14 unit tests: research_report units & _check_structured, GCI signature, isothermal regional audit."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.post.regional_balance import thermal_balance
from omp_platform.post.research_report import _check_structured, observation_dataset
from omp_platform.post.solve_evidence import audit_run_flux
from omp_platform.post.study_validation import _run_observation, three_mesh_gci
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT


class ResearchReportAuditTests(unittest.TestCase):
    def test_check_structured_blocks_100x_error_without_percent(self):
        dataset = {'entries': {'metric.dt': {'value': 5.0, 'unit': 'K', 'source': 'receipt'}}}
        # Without '%', 500 is a 100x error and must fail.
        errors = _check_structured(
            [{'metric': 'metric.dt', 'text': 'Temperature rise is 500 K'}],
            dataset,
            'md',
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]['key'], 'metric.dt')

    def test_check_structured_allows_explicit_percent_and_scientific_notation(self):
        dataset = {
            'entries': {
                'metric.err': {'value': 0.0523, 'unit': '1', 'source': 'receipt'},
                'metric.flux': {'value': 1.2345e-4, 'unit': 'kg/s', 'source': 'receipt'},
            }
        }
        # Explicit '%' allows 100x scaling (including rounded percentage).
        self.assertEqual(
            _check_structured([{'metric': 'metric.err', 'text': 'Relative error is 5.23%'}], dataset, 'md'),
            [],
        )
        # Scientific notation rounded to 2 decimal places in mantissa must pass.
        self.assertEqual(
            _check_structured([{'metric': 'metric.flux', 'text': 'Flux is 1.23e-04 kg/s'}], dataset, 'md'),
            [],
        )
        # Wrong scientific notation must fail.
        bad = _check_structured([{'metric': 'metric.flux', 'text': 'Flux is 1.99e-04 kg/s'}], dataset, 'md')
        self.assertEqual(len(bad), 1)

    def test_observation_dataset_supports_all_v3_region_integral_fields_and_isothermal(self):
        spec = {
            'metrics': {
                'vol': {'field': 'volume_m3'},
                'pwr': {'field': 'source_power_w'},
                'tint': {'field': 'temperature_integral_k_m3'},
                'dp': {'field': 'pressure_pa'},
            }
        }
        check = {
            'verdict': MECHANICAL_MAX_VERDICT.value,
            'balance': {
                'regions': {'fluid': {'volume_m3': 0.02}},  # isothermal: no min_k/max_k
                'source_power_w': {},
                'interfaces': {},
                'observables': {'vol': 0.02, 'pwr': 15.0, 'tint': 6.0, 'dp': 120.0},
                'source': {'receipt_sha256': 'a' * 64},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            fake_store = unittest.mock.MagicMock()
            fake_store.run_dir = Path(tmp)
            fake_store.verify_spec_snapshot_integrity.return_value = {
                'ok': True,
                'spec': spec,
                'spec_sha256': 'b' * 64,
                'snapshot_file_sha256': 'c' * 64,
            }
            fake_store.get_run_meta.return_value = {'run_id': 'run-v14'}
            with patch('omp_platform.post.research_report.RunStore', return_value=fake_store), \
                 patch('omp_platform.post.research_report.evidence_check', return_value=check):
                ds = observation_dataset(Path(tmp))
        self.assertEqual(ds['entries']['metric.vol']['unit'], 'm3')
        self.assertEqual(ds['entries']['metric.pwr']['unit'], 'W')
        self.assertEqual(ds['entries']['metric.tint']['unit'], 'K m3')
        self.assertEqual(ds['entries']['metric.dp']['unit'], 'Pa')
        self.assertIn('region.fluid.volume_m3', ds['entries'])
        self.assertNotIn('region.fluid.min_k', ds['entries'])


class GciSignatureAndRegionFieldTests(unittest.TestCase):
    def _mock_run_obs(self, *, sources, porous=None, cells=100, h_m=0.4, metric_field='pressure_pa',
                      metric=None, batches=None, derived=False, zone='inlet', zone_id=3, value=42.5):
        spec = {
            'physics': {'solver': 'coupled', 'energy': True, 'turbulence': 'laminar'},
            'materials': {'water': {'name': 'water'}},
            'regions': {'fluid': {'kind': 'fluid', 'material': 'water'}},
            'region_bindings': {'fluid': 'fluid_zone'},
            'interfaces': {},
            'interface_bindings': {},
            'boundaries': {},
            'sources': sources,
            'porous': porous,
            'source': {'dimension': 2, 'planar_depth_m': 1.0},
            'metrics': {
                'p_avg': {
                    'scope': 'region',
                    'role': 'fluid',
                    'field': metric_field,
                    'reduction': 'volume_average',
                }
            },
            'solution': {'stages': [{'monitor': {'window': 2}}]},
        }
        if metric is not None:
            spec['metrics']['p_avg'] = metric
        spec['bindings'] = {'feed': {'zone': zone, 'zone_id': zone_id}}
        if derived:
            spec['engineering'] = {'derived': {'delta': {'expression': 'p_avg * 2', 'unit': 'Pa'}}}
        check = {
            'verdict': MECHANICAL_MAX_VERDICT.value,
            'regional': {
                'regions': {'fluid': {'volume_m3': h_m ** 2 * cells, 'min_k': 300.0, 'max_k': 310.0, 'volume_average_k': 305.0}},
                'source_power_w': {'fluid': 10.0},
            'observables': {'p_avg': value, 'delta': 2 * value},
            },
        }
        receipt = {
            'pair': {'cell_count': cells},
            'cas_sha256': '1' * 64,
            'dat_sha256': '2' * 64,
            'stages': [{'batches': batches if batches is not None else [
                {'observables': {'p_avg': value, 'delta': 2 * value}} for _ in range(2)]}],
        }
        source = {'tx_id': 'tx-1', 'receipt_sha256': '3' * 64}
        fake_store = unittest.mock.MagicMock()
        fake_store.verify_spec_snapshot_integrity.return_value = {'ok': True, 'spec': spec}
        fake_store.list_transactions.return_value = [{'tx_id': 'tx-1', 'preview_sha256': '4' * 64}]
        fake_store.get_run_meta.return_value = {'run_id': f'run-{cells}'}
        with tempfile.TemporaryDirectory() as tmp:
            with patch('omp_platform.post.study_validation.RunStore', return_value=fake_store), \
                 patch('omp_platform.post.study_validation.evidence_check', return_value=check), \
                 patch('omp_platform.post.study_validation.verified_solution', return_value=(receipt, source)):
                return _run_observation(Path(tmp), 'delta' if derived else 'p_avg')

    def test_gci_rejects_different_observation_definitions_and_dependencies(self):
        metric = dict(scope='boundary', role='feed', reference_role='exit',
                      field='pressure_pa', reduction='area_average')
        for derived in (False, True):
            def observe(**kwargs):
                return self._mock_run_obs(sources={}, derived=derived, **kwargs)

            coarse = observe(metric=metric)
            fine = observe(metric=metric, cells=1600, h_m=.1, zone_id=13)
            self.assertEqual(coarse['signature'], fine['signature'])
            for change in (dict(role='other'), dict(reference_role='another'), dict(scope='interface'),
                           dict(reduction='mass_weighted_average'), dict(side='b'), dict(zone='renamed')):
                with self.subTest(change=change, derived=derived):
                    zone = change.get('zone', 'inlet')
                    medium = observe(metric=metric if 'zone' in change else metric | change,
                                     cells=400, h_m=.2, zone=zone)
                    with patch('omp_platform.post.study_validation._run_observation', side_effect=[coarse, medium, fine]):
                        with self.assertRaisesRegex(ValueError, 'incompatible_physics_or_metric'):
                            three_mesh_gci(['r0', 'r1', 'r2'], 'delta' if derived else 'p_avg')

    def test_gci_allows_renumbering_with_matching_observations(self):
        rows = [self._mock_run_obs(sources={}, zone_id=zone_id, cells=count, h_m=h, value=value)
                for zone_id, count, h, value in ((3, 100, .4, 12.), (5, 400, .2, 11.), (13, 1600, .1, 10.75))]
        self.assertTrue(all(row['iteration_ok'] for row in rows))
        with patch('omp_platform.post.study_validation._run_observation', side_effect=rows):
            result = three_mesh_gci(['r0', 'r1', 'r2'], 'p_avg')
        self.assertEqual(result['mode'], 'gci_valid')
        self.assertTrue(result['meets_limit'])

    def test_missing_or_invalid_iteration_window_cannot_be_zero_scatter(self):
        valid = dict(observables=dict(p_avg=42.5))
        for batches in ([], [valid], [valid, {}], [valid, dict(valid, window_reset=True)],
                        [valid, dict(observables=dict(p_avg=True))], [valid, dict(observables=dict(p_avg=float('nan')))]):
            row = self._mock_run_obs(sources={}, batches=batches)
            self.assertIsNone(row['iteration_range'])
            self.assertFalse(row['iteration_ok'])
            rows = [dict(row, cells=c, h_m=h, value=v) for c,h,v in (
                (100,.4,12.), (400,.2,11.), (1600,.1,10.75))]
            with patch('omp_platform.post.study_validation._run_observation', side_effect=rows):
                result = three_mesh_gci(['r0', 'r1', 'r2'], 'p_avg')
                self.assertEqual(result['mode'], 'sensitivity_only')
                self.assertIsNone(result['meets_limit'])

    def test_region_non_temperature_metric_does_not_compare_against_temperature(self):
        obs = self._mock_run_obs(sources={'q': {'region': 'fluid', 'power_density_w_m3': 100.0}})
        self.assertAlmostEqual(obs['value'], 42.5)
        self.assertEqual(obs['unit'], 'Pa')
        self.assertIn('sources', obs['signature'])
        self.assertIn('porous', obs['signature'])

    def test_three_mesh_gci_rejects_mismatched_sources_or_porous(self):
        r0 = self._mock_run_obs(sources={'q': {'power_density_w_m3': 100.0}}, cells=100, h_m=0.4)
        r1 = self._mock_run_obs(sources={'q': {'power_density_w_m3': 150.0}}, cells=400, h_m=0.2)
        r2 = self._mock_run_obs(sources={'q': {'power_density_w_m3': 100.0}}, cells=1600, h_m=0.1)
        rows = [r0, r1, r2]
        with patch('omp_platform.post.study_validation._run_observation', side_effect=lambda run, m: rows[int(Path(run).name[1:])]):
            with self.assertRaisesRegex(ValueError, 'incompatible_physics_or_metric_across_grids'):
                three_mesh_gci(['r0', 'r1', 'r2'], 'p_avg')

        p0 = self._mock_run_obs(sources={}, porous={'fluid': {'viscous': [1e6, 1e6]}}, cells=100, h_m=0.4)
        p1 = self._mock_run_obs(sources={}, porous={'fluid': {'viscous': [2e6, 2e6]}}, cells=400, h_m=0.2)
        p2 = self._mock_run_obs(sources={}, porous={'fluid': {'viscous': [1e6, 1e6]}}, cells=1600, h_m=0.1)
        prows = [p0, p1, p2]
        with patch('omp_platform.post.study_validation._run_observation', side_effect=lambda run, m: prows[int(Path(run).name[1:])]):
            with self.assertRaisesRegex(ValueError, 'incompatible_physics_or_metric_across_grids'):
                three_mesh_gci(['r0', 'r1', 'r2'], 'p_avg')


class IsothermalRegionalAuditTests(unittest.TestCase):
    def _isothermal_contract_and_sample(self):
        contract = {
            'regions': {'fluid': {'kind': 'fluid', 'material': 'water'}},
            'region_bindings': {'fluid': 'fluid_zone'},
            'boundaries': {
                'inlet': {'kind': 'mass-flow-inlet', 'region': 'fluid'},
                'outlet': {'kind': 'pressure-outlet', 'region': 'fluid'},
                'wall': {'kind': 'wall', 'region': 'fluid'},
            },
            'bindings': {
                'inlet': {'zone': 'inlet_z'},
                'outlet': {'zone': 'outlet_z'},
                'wall': {'zone': 'wall_z'},
            },
            'interfaces': {},
            'interface_bindings': {},
            'metrics': {'dp': {'scope': 'boundary', 'field': 'pressure_pa', 'reduction': 'area_average'}},
            'sources': {},
            'tolerances': {'mass_balance_rel_tol': 1e-4},
            'dimension': 2,
        }
        sample = {
            'regions': {'fluid': {'volume_m3': 0.01}},
            'boundaries': {
                'inlet_z': {'mass_flow_kg_s': 0.5},
                'outlet_z': {'mass_flow_kg_s': -0.5},
                'wall_z': {},
            },
            'interfaces': {},
            'metrics': {'dp': 125.0},
        }
        return contract, sample

    def test_thermal_balance_isothermal_mode_passes_without_temperature_fields(self):
        contract, sample = self._isothermal_contract_and_sample()
        report = thermal_balance(contract, sample, energy_enabled=False)
        self.assertEqual(report['overall_verdict'], MECHANICAL_MAX_VERDICT.value)
        self.assertEqual(report['basis'], 'isothermal_mass_balance')
        self.assertIsNone(report['global_net_w'])
        self.assertEqual(report['source_power_w'], {})
        self.assertAlmostEqual(report['metrics']['mass_balance_rel_err'], 0.0)

    def test_audit_run_flux_isothermal_regional_does_not_require_sv_t(self):
        contract, sample = self._isothermal_contract_and_sample()
        spec = {
            'execution': 'regional_solve',
            'physics': {'solver': 'coupled', 'energy': False, 'turbulence': 'laminar'},
            'source': {'dimension': 2, 'planar_depth_m': 1.0},
            **contract,
        }
        pair = {'dimension': 2, 'cell_count': 100, 'fields': ['SV_P', 'SV_U', 'SV_V'], 'regions': {'fluid': {'zone': 'fluid_zone', 'count': 100}}}
        receipt = {'schema_version': 3, 'pair': pair, 'fluxes': sample, 'methods': {}}
        source = {'tx_id': 'tx-iso', 'receipt_sha256': '9' * 64}
        with tempfile.TemporaryDirectory() as tmp:
            fake_store = unittest.mock.MagicMock()
            fake_store.run_dir = Path(tmp)
            with patch('omp_platform.post.solve_evidence.verified_solution', return_value=(receipt, source)), \
                 patch('omp_platform.post.cff_pair.validate_pair', return_value=pair):
                res = audit_run_flux(fake_store, spec)
        self.assertEqual(res['overall_verdict'], MECHANICAL_MAX_VERDICT.value)
        self.assertEqual(res['basis'], 'isothermal_mass_balance')
        self.assertEqual(res['interface_temperature_k'], {})
        self.assertEqual(res['cff_heat_w'], {})


if __name__ == '__main__':
    unittest.main()
