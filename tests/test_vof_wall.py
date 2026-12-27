"""Layer-resolved VOF diagnostics on known fields and sparse face adjacency."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from omp_platform.post.vof_wall_geometry import components, face_metrics
from omp_platform.post.vof_wall import (
    _flux, _jumps, _stats, compare_depth, layer_snapshot, wall_layers,
)


class WallStatistics(unittest.TestCase):
    def test_native_replay_agrees_with_bound_endpoints_and_distinct_regions(self):
        folder = Path(__file__).resolve().parents[1] / 'demo/multiphase/11-steady-vortex'
        receipt = json.loads((folder / 'wall_diagnostic.json').read_bytes())
        cold = json.loads((folder / 'sp0_cold_readback.json').read_bytes())
        previous = json.loads((folder / 'pressure_balance_diagnostic.json').read_bytes())
        self.assertFalse(receipt['qualified'])
        self.assertEqual(receipt['static_iterations'], 0)
        self.assertEqual(receipt['source_sha256'], cold['source_sha256'])
        self.assertEqual(receipt['rotating_spec_sha256'], cold['spec_sha256'])
        self.assertEqual(receipt['analysis_spec_sha256'], previous['cases']['hydrostatic']['spec_sha256'])
        for name in ('preparation', 'batch'):
            endpoint = receipt['pairs'][name]
            for key in ('hashes', 'counters'):
                self.assertEqual(endpoint[key], cold['pairs'][name][key])
            self.assertFalse(endpoint['live_solve'])
            snapshot = endpoint['guard_baseline_replay']
            self.assertEqual(snapshot['status'], 'ok')
            zone = snapshot['zones'][endpoint['wall_zone']]
            self.assertEqual(sum(r['cells'] for r in zone.values()), endpoint['all_region']['cells'])
            self.assertEqual(endpoint['wall_sum_abs_flux_kg_s'], dict(water=0., air=0., mixture=0.))
            for key, value in zone['first']['peak'].items():
                self.assertAlmostEqual(value, endpoint['wall_peak'][key])
            if name == 'preparation':
                self.assertEqual(sum(r['at_or_above_limit'] for r in zone.values()), 0)
        low, high = previous['rotating_history']['batch']['samples']
        self.assertEqual(snapshot['limit_m_s'], low['threshold_m_s'])
        self.assertEqual(endpoint['threshold_m_s'], high['threshold_m_s'])
        # Each wall partitions its own region. Use one wall per region to avoid double counting.
        total = sum(r['at_or_above_limit'] for wall in ('wall_tank', 'wall_impeller')
                    for r in snapshot['zones'][wall].values())
        self.assertEqual(total, low['fast_cells'])
        self.assertEqual(endpoint['all_region']['fast'], high['fast_cells'])
        self.assertEqual(endpoint['wall']['fast'], high['boundary_adjacency']['wall_tank']['fast'])
        self.assertEqual(endpoint['wall_peak']['cff_cell_id'], high['peak']['cff_cell_id'])
        comparison = endpoint['initial_primary_depth_comparison']
        layers = comparison['by_endpoint_primary']['all']
        self.assertEqual(sum(x['fast'] for x in layers.values()), high['fast_cells'])
        self.assertAlmostEqual(comparison['standardized_rate_ratio'], 22.9682384)
        self.assertEqual(endpoint['fast_components']['wall']['cells'], layers['first']['fast'])
        self.assertEqual(endpoint['fast_components']['first_two']['cells'], layers['first']['fast']+layers['second']['fast'])
        self.assertEqual(endpoint['fast_components']['region']['cells'], high['fast_cells'])
        self.assertAlmostEqual(endpoint['inventory']['all_cells']['net_m3'], high['primary_volume_change_m3'])

    def test_no_crossing_boundaries_or_foreign_region(self):
        region = np.array([True, True, True, True, False, True])
        first = np.array([0, 0])
        a = np.array([0, 0, 2, 3, 2, 4])
        b = np.array([-1, 1, 1, 2, 4, 5])
        layers = wall_layers(region, first, a, b)
        np.testing.assert_equal(layers, [1, 2, 3, 4, 0, 4])
        with self.assertRaisesRegex(ValueError, 'invalid_wall_graph'):
            wall_layers(region, np.array([4]), a, b)

    def test_neighbor_geometry_uses_oriented_area_and_symmetric_volume_ratio(self):
        area = np.array([[1., 0., 0.], [0., 2., 0.], [-2., 0., 0.]])
        displacement = np.array([[2., 0., 0.], [1., 1., 0.], [1., 1., 0.]])
        lo, hi = np.array([3., 3., 5.]), np.array([3., 6., 1.])
        angle, ratio = face_metrics(area, displacement, lo, hi)
        np.testing.assert_allclose(angle, [0., 45., 135.])
        np.testing.assert_allclose(ratio, [1., 2., 5.])
        np.testing.assert_allclose(face_metrics(-area, -displacement, hi, lo), [angle, ratio])
        with self.assertRaisesRegex(ValueError, 'undefined_face_angle'):
            face_metrics(area*0., displacement, lo, hi)

    def test_components_respect_selected_set_and_boundary_faces(self):
        selected = np.array([True, True, True, False, True, True, True])
        a = np.array([0, 0, 1, 2, 3, 4, 2, 5])
        b = np.array([-1, 1, 2, 3, 4, 5, 0, 4])
        self.assertEqual(components(selected, a, b), dict(cells=6, components=3, singletons=1,
                                                           largest_cells=3, top_five=[3, 2, 1]))
        self.assertIsNone(components(selected & False, a, b)['largest_cells'])

    def test_depth_adjustment_and_threshold_tie(self):
        layers = np.array([1, 2, 1, 1, 2, 2, 2, 2, 0])
        primary = np.ones(9)
        depth = np.array([0., .5, 1., 1., 1., 1., 1., 1., 1.])
        speed = np.array([10., 11., 11., 11., 12., 7., 3., 0., 30.])
        weights = np.ones(9)
        weights[0] = 2
        f = compare_depth(layers, depth, primary, primary, weights, speed, 10., [0., 1., 2.])
        self.assertAlmostEqual(f['wall']['fraction'], 2/3)
        self.assertAlmostEqual(f['wall']['fast_volume_fraction'], .5)
        self.assertAlmostEqual(f['off_wall']['fraction'], 2/5)
        self.assertAlmostEqual(f['standardized_off_wall_fraction'], .5)
        self.assertAlmostEqual(f['standardized_rate_ratio'], 4/3)
        self.assertIsNone(f['by_endpoint_primary']['pure_secondary']['first']['fraction'])
        # The safety guard counts equality, unlike the archived descriptive threshold.
        trace = layer_snapshot(layers, speed, -speed, primary, 10.)
        self.assertEqual(trace['first']['at_or_above_limit'], 3)
        self.assertEqual(trace['first']['peak']['cff_cell_id'], 3)
        self.assertIsNone(trace['third']['peak'])
        density = np.arange(1., 10.)
        trace = layer_snapshot(layers, speed, -speed, primary, 10., density=density, pressure_jump=2*density)
        self.assertEqual(trace['first']['peak']['density_kg_m3'], 3.)
        self.assertEqual(trace['first']['peak']['neighbor_pressure_jump_pa'], 6.)
        with self.assertRaisesRegex(ValueError, 'invalid_wall_peak_fields'):
            layer_snapshot(layers, speed, -speed, primary, 10., density=density)

    def test_no_reference_no_ratio_and_invalid_data(self):
        x = np.ones(3)
        wall = compare_depth(x, x, x, x, x, x, .5, [0., 2.])
        self.assertIsNone(wall['standardized_rate_ratio'])
        with self.assertRaisesRegex(ValueError, 'invalid_depth_comparison'):
            compare_depth(x, x, x, x, x, x, 1., [1., 0.])
        with self.assertRaisesRegex(ValueError, 'invalid_wall_statistic'):
            _stats(np.array([np.nan]), np.array([True]))
        with self.assertRaisesRegex(ValueError, 'invalid_wall_step'):
            layer_snapshot(x, x, x, x*2., .5)

    def test_interior_jump_and_conservative_face_signs(self):
        owner, other = np.array([0, 0, 1, 2]), np.array([-1, 1, 2, -1])
        np.testing.assert_equal(_jumps(owner, other, np.array([1., 2., 7.])), [1., 5., 5.])
        with self.assertRaisesRegex(ValueError, 'interior_neighbor'):
            _jumps(owner, other, np.array([1., 2., 7., 9.]))
        with patch('omp_platform.post.vof_wall.read_cff_face_field_merged') as read:
            read.return_value = dict(values=np.array([0., 3., 5., -5.]))
            net, leakage = _flux(None, 'phase-2', owner, other, slice(0, 1), 3)
            self.assertEqual(leakage, 0.)
            np.testing.assert_equal(net, [3., 2., -10.])
            self.assertEqual(net.sum(), -5.)
            read.return_value = dict(values=np.ones(2))
            with self.assertRaisesRegex(ValueError, 'incomplete_wall_flux'):
                _flux(None, 'phase-2', owner, other, slice(0, 1), 3)
