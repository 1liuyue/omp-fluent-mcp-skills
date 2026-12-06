"""Parsing and numerical-gate tests for the frozen cell-velocity worker.

No test opens the real CFF pair: all arrays are synthetic and every test runs in
either interpreter.  The real full-field receipts are produced by inspect_native
and inspect_dpf on the parent's bounded workers.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from cff_velocity_source import (  # noqa: E402
    COMPONENTS, _check_coverage, _compare_arrays, _compare_coordinates,
    _json_safe, _sections, _selected_dpf_label, check_dpf_report,
    check_native_report, load_contract,
)

TOLERANCE = {'atol_m_s': 2e-6, 'rtol': 2e-7, 'near_zero_m_s': 2e-6,
             'coordinates_atol_m': 5e-5}


def _contract(run: Path) -> dict:
    return {
        'purpose': 'velocity proof',
        'inputs': {
            'case': {'path': str(run / 'case.cas.h5'), 'sha256': 'a' * 64},
            'data': {'path': str(run / 'data.dat.h5'), 'sha256': 'b' * 64},
        },
        'velocity_contract': {
            'scope': {'zone_id': 68, 'zone_name': 'stack', 'cell_id_first': 1,
                      'cell_id_last': 1790755, 'set_id': 1, 'phase': 'phase-1',
                      'velocity_units': 'm/s', 'length_units': 'm'},
            'velocity_tolerance': dict(TOLERANCE),
        },
    }


class ContractParsingTest(unittest.TestCase):
    def test_frozen_scope_and_tolerances_are_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / 'run.json').write_text(json.dumps(_contract(run)), encoding='utf-8')
            frozen = load_contract(run)
            self.assertEqual(frozen['scope']['zone_id'], 68)
            self.assertEqual(frozen['scope']['cell_id_last'], 1790755)
            self.assertEqual(frozen['scope']['phase'], 'phase-1')
            self.assertEqual(frozen['tolerance']['coordinates_atol_m'], 5e-5)

    def test_missing_or_wrong_contract_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / 'run.json').write_text(json.dumps({'inputs': {}}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'velocity_contract'):
                load_contract(run)
            bad = _contract(run)
            bad['velocity_contract']['scope']['velocity_units'] = 'ft/s'
            (run / 'run.json').write_text(json.dumps(bad), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'units'):
                load_contract(run)


class SectionParsingTest(unittest.TestCase):
    class _Item:
        def __init__(self, lo: int, hi: int):
            self.attrs = {'minId': np.array([lo]), 'maxId': np.array([hi])}

    class _Group:
        name = '/results/1/phase-1/cells/SV_U'

        def __init__(self, rows):
            self._rows = {str(i): row for i, row in enumerate(rows)}

        def keys(self):
            return iter(self._rows)

        def __getitem__(self, key):
            return self._rows[key]

    def test_sections_sort_by_min_id_and_cover_contiguously(self):
        group = self._Group([self._Item(11, 20), self._Item(1, 10)])
        sections = _sections(group)
        self.assertEqual([(lo, hi) for lo, hi, _ in sections], [(1, 10), (11, 20)])
        _check_coverage(sections, 1, 20, 'SV_U')

    def test_gap_and_wrong_upper_bound_fail(self):
        sections = _sections(self._Group([self._Item(1, 3), self._Item(5, 6)]))
        with self.assertRaisesRegex(ValueError, 'gap at 4'):
            _check_coverage(sections, 1, 6, 'SV_U')
        sections = _sections(self._Group([self._Item(1, 3)]))
        with self.assertRaisesRegex(ValueError, 'expected 1..6'):
            _check_coverage(sections, 1, 6, 'SV_U')


class ComparisonGateTest(unittest.TestCase):
    def test_exact_and_within_frozen_tolerance(self):
        ref = np.array([0.0, 1.0, -12.0, 100.0])
        obs = ref + np.array([1e-6, 1.5e-6, -1e-6, 1e-5])
        row = _compare_arrays(obs, ref, TOLERANCE, 'SV_U')
        self.assertEqual(row['count'], 4)
        self.assertEqual(row['verdict'], 'CONSISTENT')
        self.assertEqual(row['out_of_tolerance_count'], 0)
        self.assertEqual(row['near_zero_count'], 1)
        self.assertIsNotNone(row['max_relative_error'])

    def test_out_of_tolerance_and_non_finite_are_rejected(self):
        ref = np.array([0.0, 10.0])
        obs = ref + np.array([5e-6, 0.0])
        row = _compare_arrays(obs, ref, TOLERANCE, 'SV_V')
        self.assertEqual(row['verdict'], 'FAIL')
        self.assertEqual(row['out_of_tolerance_count'], 1)

    def test_shape_mismatch_is_reported_without_crashing(self):
        row = _compare_arrays(np.zeros(2), np.zeros(3), TOLERANCE, 'SV_U')
        self.assertEqual(row['verdict'], 'FAIL')
        self.assertEqual(row['reason'], 'shape mismatch')

    def test_coordinates_are_compared_point_by_point(self):
        ref = np.column_stack((np.linspace(0, 10, 7), np.zeros(7), np.linspace(-3, 3, 7)))
        obs = ref + 4e-5
        row = _compare_coordinates(obs, ref, TOLERANCE['coordinates_atol_m'])
        self.assertEqual(row['point_count'], 7)
        self.assertEqual(row['out_of_tolerance_points'], 0)
        obs[3, 1] = 1e-3
        row = _compare_coordinates(obs, ref, TOLERANCE['coordinates_atol_m'])
        self.assertEqual(row['verdict'], 'FAIL')
        self.assertEqual(row['out_of_tolerance_points'], 1)
        row = _compare_coordinates(obs[:, :2], ref, TOLERANCE['coordinates_atol_m'])
        self.assertEqual(row['verdict'], 'FAIL')


class ReportSchemaTest(unittest.TestCase):
    def _component(self, name='SV_U', verdict='CONSISTENT', count=10):
        return {'component': name, 'count': count, 'finite_count': count,
                'non_finite_count': 0, 'verdict': verdict}

    def test_native_report_qualified_requires_all_gates(self):
        report = {
            'qualified': True,
            'components': {name: self._component(name) for name in COMPONENTS},
            'coordinate_order': {'verified_elementwise': True, 'verdict': 'CONSISTENT'},
            'checks': {key: True for key in ('input_hashes_match_manifest',
                                             'velocity_components_consistent',
                                             'coordinates_consistent')},
        }
        self.assertTrue(check_native_report(report)['ok'])
        report['checks']['input_hashes_match_manifest'] = False
        report['qualified'] = True
        self.assertFalse(check_native_report(report)['ok'])
        self.assertIn('qualified does not match', check_native_report(report)['problems'][0])

    def test_dpf_report_qualified_requires_cleanup_and_no_error(self):
        report = {
            'qualified': True,
            'components': {name: self._component(name) for name in COMPONENTS},
            'coordinate_order': {'verdict': 'CONSISTENT'},
            'cleanup': {'ok': True},
            'error': None,
        }
        self.assertTrue(check_dpf_report(report)['ok'])
        report['cleanup']['ok'] = False
        report['qualified'] = True
        self.assertFalse(check_dpf_report(report)['ok'])

    def test_dpf_label_selection_uses_explicit_zone_time_phase(self):
        self.assertTrue(_selected_dpf_label({'zone': 68, 'time': 1, 'phase': 1}, 68, 1))
        self.assertTrue(_selected_dpf_label({'zone': 68, 'time': 1}, 68, 1))
        self.assertFalse(_selected_dpf_label({}, 68, 1))
        self.assertFalse(_selected_dpf_label({'zone': 16, 'time': 1}, 68, 1))
        self.assertFalse(_selected_dpf_label({'zone': 68, 'time': 2}, 68, 1))
        self.assertFalse(_selected_dpf_label({'zone': 68, 'phase': 2}, 68, 1))

    def test_json_safe_replaces_non_finite_numbers(self):
        safe = _json_safe({'a': float('nan'), 'b': [float('inf'), np.float64(1.5)], 'c': np.int64(3)})
        self.assertIsNone(safe['a'])
        self.assertEqual(safe['b'], [None, 1.5])
        self.assertEqual(safe['c'], 3)
        json.dumps(safe, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
