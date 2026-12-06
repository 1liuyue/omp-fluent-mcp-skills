from __future__ import annotations

import csv
import inspect
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_STACK_SCRIPTS = ROOT / "projects" / "stack-legacy" / "scripts"
if not _STACK_SCRIPTS.is_dir():
    raise unittest.SkipTest("local stack-legacy scripts are excluded from portable repo")
sys.path.insert(0, str(_STACK_SCRIPTS))
sys.path.insert(0, str(ROOT / "scripts"))

import local80_acoustic  # noqa: E402
import thesis_post as post  # noqa: E402

# Legacy acoustic_reference80.csv header, transcribed independently of the code
# under test (runs/local-face-02-80pct/post/metrics/lines/acoustic_reference80.csv).
LEGACY_HEADER = [
    'load_pct', 'case', 'method', 'scheme', 'paper_label', 'role', 'definition',
    'requested_points_100', 'actual_points_100', 'requested_points_201', 'actual_points_201',
    'requested_points_401', 'actual_points_401',
    'Q100_m3_s', 'Q201_m3_s', 'Q401_m3_s',
    'integration_diff_201_401_pct', 'integration_diff_100_201_pct',
    'integration_gate', 'Qref_m3_s', 'error_actual_pct', 'Qpaper_m3_s',
    'error_paper_denominator_pct', 'paper_error_pct', 'difference_pp', 'gate_tolerance_pp',
    'gated', 'note', 'status',
]
LEGACY_CSV = ROOT / 'tests' / 'fixtures' / 'acoustic_reference80.csv'
PAPER_COMPARISON = {'MATCH', 'MISMATCH'}


class RowStatusTests(unittest.TestCase):
    def test_axial_gate_diagnostic_is_never_a_paper_comparison(self):
        # Worked example: axial, drift over 0.1 %, error right on the paper target.
        for gate in ('DIAGNOSTIC', 'FAILED', 'UNAVAILABLE'):
            with self.subTest(gate=gate):
                status = post.row_status('axial', gate, 3.21, 0.0)
                self.assertEqual(status, 'INTEGRATION_FAILED')
                self.assertNotIn(status, PAPER_COMPARISON)

    def test_axial_gate_pass_with_small_difference_matches(self):
        self.assertEqual(post.row_status('axial', 'PASS', 3.21, 0.0), 'MATCH')
        self.assertEqual(post.row_status('axial', 'PASS', 3.21, 0.9), 'MATCH')
        self.assertEqual(post.row_status('axial', 'PASS', 3.21, -1.0), 'MATCH')

    def test_axial_gate_pass_beyond_tolerance_mismatches(self):
        self.assertEqual(post.row_status('axial', 'PASS', 3.21, 1.01), 'MISMATCH')
        self.assertEqual(post.row_status('axial', 'PASS', 3.21, -1.5), 'MISMATCH')

    def test_axial_without_qref_is_unavailable_once_the_gate_passes(self):
        self.assertEqual(post.row_status('axial', 'PASS', None, None), 'UNAVAILABLE_QREF')

    def test_projection_rows_stay_diagnostic(self):
        for gate, error, difference in [('PASS', 3.21, 0.0), ('DIAGNOSTIC', 9.0, 5.0),
                                        ('FAILED', 9.0, 5.0), ('UNAVAILABLE', None, None)]:
            with self.subTest(gate=gate):
                status = post.row_status('projection', gate, error, difference)
                self.assertEqual(status, 'DIAGNOSTIC')
                self.assertNotIn(status, PAPER_COMPARISON)

    def test_scheme_row_applies_the_gate_before_the_paper_target(self):
        # Drift between the last two counts is 8.33 % > 0.1 %: the gate fails even though
        # the integrated flow sits exactly on the 0 % paper target.
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {101: 100.0, 201: 110.0, 401: 120.0}, 110.0,
                              count_names=(101, 201, 401))
        self.assertEqual(row['integration_gate'], 'DIAGNOSTIC')
        self.assertEqual(row['status'], 'INTEGRATION_FAILED')
        # Drift 0.045 % < 0.1 %: the gate passes and the zero difference is a MATCH.
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {100: 100.0, 201: 110.0, 401: 110.05}, 110.0)
        self.assertEqual(row['integration_gate'], 'PASS')
        self.assertEqual(row['status'], 'MATCH')

    def test_four_row_merge_reports_integration_failed(self):
        # A merged row whose component gates are DIAGNOSTIC is labelled FAILED and then
        # must be INTEGRATION_FAILED, exactly like the single-channel rows it merges.
        self.assertEqual(post.row_status('axial', 'FAILED', 3.21, 0.0), 'INTEGRATION_FAILED')


class SchemeFieldSchemaTests(unittest.TestCase):
    def test_default_header_is_the_legacy_header(self):
        self.assertEqual(post.scheme_fields(), LEGACY_HEADER)
        self.assertEqual(post.scheme_fields(post.DEFAULT_COUNTS), LEGACY_HEADER)
        self.assertEqual(post.scheme_fields((100, 201, 401)), LEGACY_HEADER)

    @unittest.skipUnless(LEGACY_CSV.exists(), 'legacy reference CSV not present')
    def test_default_header_matches_the_legacy_csv(self):
        with LEGACY_CSV.open(encoding='utf-8-sig') as stream:
            self.assertEqual(next(csv.reader(stream)), post.scheme_fields())

    def test_custom_counts_rename_columns_and_add_generic_aliases(self):
        fields = post.scheme_fields((101, 201, 401))
        self.assertEqual(fields[:7], LEGACY_HEADER[:7])
        self.assertEqual(fields[7:13], ['requested_points_101', 'actual_points_101',
                                        'requested_points_201', 'actual_points_201',
                                        'requested_points_401', 'actual_points_401'])
        self.assertEqual(fields[13:16], ['Q101_m3_s', 'Q201_m3_s', 'Q401_m3_s'])
        self.assertEqual(fields[16:20], ['integration_diff_201_401_pct', 'integration_diff_101_201_pct',
                                         'integration_diff_last_two_pct', 'integration_diff_first_two_pct'])
        self.assertEqual(fields[20:], LEGACY_HEADER[18:])
        self.assertNotIn('Q100_m3_s', fields)

    def test_default_header_has_no_generic_aliases(self):
        self.assertNotIn('integration_diff_last_two_pct', post.scheme_fields())
        self.assertNotIn('integration_diff_first_two_pct', post.scheme_fields())

    def test_two_counts_emit_one_pair_and_both_aliases(self):
        fields = post.scheme_fields((201, 401))
        self.assertEqual(fields[7:11], ['requested_points_201', 'actual_points_201',
                                        'requested_points_401', 'actual_points_401'])
        self.assertEqual(fields[11:15], ['Q201_m3_s', 'Q401_m3_s',
                                         'integration_diff_201_401_pct',
                                         'integration_diff_last_two_pct'])
        self.assertEqual(fields[15:17], ['integration_diff_first_two_pct', 'integration_gate'])

    def test_rows_and_header_agree(self):
        for counts, flows in [((100, 201, 401), {100: 100.0, 201: 110.0, 401: 110.05}),
                              ((101, 201, 401), {101: 100.0, 201: 110.0, 401: 120.0}),
                              ((201, 401), {201: 110.0, 401: 110.02}),
                              ((100, 201, 401, 801), {100: 100.0, 201: 105.0, 401: 110.0, 801: 110.02})]:
            with self.subTest(counts=counts):
                row = post.scheme_row('GJ', 'single0', 'axial', 0.0, flows, 110.0,
                                      count_names=counts)
                self.assertEqual(sorted(row), sorted(post.scheme_fields(counts)))

    def test_default_csv_is_written_in_legacy_order(self):
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {100: 100.0, 201: 110.0, 401: 110.05}, 110.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'acoustic_reference80.csv'
            post.csvwrite(path, [row], post.scheme_fields())
            with path.open(encoding='utf-8-sig') as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(reader.fieldnames, LEGACY_HEADER)
                written = next(reader)
        self.assertEqual(float(written['Q201_m3_s']), 110.0)
        self.assertEqual(written['integration_gate'], 'PASS')
        self.assertEqual(written['status'], 'MATCH')

    def test_local80_ik_column_dependency_survives(self):
        # local80_ik.py reads these columns of acoustic_reference80.csv directly.
        fields = post.scheme_fields()
        for column in ('method', 'scheme', 'definition', 'status',
                       'integration_diff_201_401_pct', 'difference_pp'):
            self.assertIn(column, fields)

    def test_scheme_function_defaults_to_legacy_counts(self):
        default = inspect.signature(post.acoustic_schemes).parameters['counts'].default
        self.assertEqual(default, post.DEFAULT_COUNTS)


class CountSemanticsTests(unittest.TestCase):
    def test_q_is_reported_on_the_middle_count(self):
        # Legacy: Q201.  Custom triple (101, 201, 401): still Q201, not the first count.
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {101: 90.0, 201: 110.0, 401: 130.0}, 110.0,
                              count_names=(101, 201, 401))
        self.assertEqual(row['error_actual_pct'], 0.0)
        self.assertEqual(row['Q201_m3_s'], 110.0)

    def test_four_counts_report_q_on_the_middle_count(self):
        # Sorted (100, 201, 401, 801): middle entry is 401.
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {100: 100.0, 201: 105.0, 401: 110.0, 801: 110.02}, 110.0,
                              count_names=(100, 201, 401, 801))
        self.assertEqual(row['error_actual_pct'], 0.0)
        self.assertEqual(row['Qref_m3_s'], 110.0)

    def test_integration_diff_is_the_drift_between_the_last_two_counts(self):
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {101: 100.0, 201: 110.0, 401: 120.0}, 110.0,
                              count_names=(101, 201, 401))
        self.assertAlmostEqual(row['integration_diff_201_401_pct'], 100 * 10.0 / 120.0, places=9)
        self.assertAlmostEqual(row['integration_diff_101_201_pct'], 100 * 10.0 / 110.0, places=9)
        self.assertEqual(row['integration_diff_last_two_pct'], row['integration_diff_201_401_pct'])
        self.assertEqual(row['integration_diff_first_two_pct'], row['integration_diff_101_201_pct'])
        self.assertEqual(row['integration_gate'], 'DIAGNOSTIC')

    def test_default_gate_ignores_the_coarse_pair(self):
        # The 100 vs 201 drift is 9.09 %, but the gate is the 201 vs 401 drift (0.045 %):
        # legacy behaviour is preserved for the default counts.
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {100: 100.0, 201: 110.0, 401: 110.05}, 110.0)
        self.assertAlmostEqual(row['integration_diff_100_201_pct'], 100 * 10.0 / 110.0, places=9)
        self.assertEqual(row['integration_gate'], 'PASS')

    def test_four_count_diff_columns_and_gate_pair(self):
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0,
                              {100: 100.0, 201: 105.0, 401: 110.0, 801: 110.02}, 110.0,
                              count_names=(100, 201, 401, 801))
        self.assertAlmostEqual(row['integration_diff_401_801_pct'], 100 * 0.02 / 110.02, places=9)
        self.assertAlmostEqual(row['integration_diff_201_401_pct'], 100 * 5.0 / 110.0, places=9)
        self.assertAlmostEqual(row['integration_diff_100_201_pct'], 100 * 5.0 / 105.0, places=9)
        self.assertEqual(row['integration_diff_last_two_pct'], row['integration_diff_401_801_pct'])
        self.assertEqual(row['integration_diff_first_two_pct'], row['integration_diff_100_201_pct'])
        self.assertEqual(row['integration_gate'], 'PASS')

    def test_two_counts_report_q_on_the_upper_middle_count(self):
        # Even count lists use the upper middle entry: (201, 401) -> Q401.
        row = post.scheme_row('GJ', 'single0', 'axial', 0.0, {201: 110.0, 401: 120.0}, 120.0,
                              count_names=(201, 401))
        self.assertEqual(row['error_actual_pct'], 0.0)
        self.assertAlmostEqual(row['integration_diff_201_401_pct'], 100 * 10.0 / 120.0, places=9)
        self.assertEqual(row['integration_gate'], 'DIAGNOSTIC')
        self.assertEqual(row['integration_diff_first_two_pct'],
                         row['integration_diff_last_two_pct'])

    def test_normalize_counts_sorts_and_validates(self):
        self.assertEqual(post.normalize_counts(None), (100, 201, 401))
        self.assertEqual(post.normalize_counts((401, 100, 201)), (100, 201, 401))
        self.assertEqual(post.normalize_counts([101, 201]), (101, 201))
        for bad in [(100,), (100, 100, 201), (0, 100), (-1, 100, 201)]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    post.normalize_counts(bad)


class CliCountsTests(unittest.TestCase):
    def test_cli_defaults_to_legacy_counts(self):
        self.assertEqual(local80_acoustic.build_parser().parse_args([]).counts, [100, 201, 401])

    def test_cli_accepts_custom_counts(self):
        args = local80_acoustic.build_parser().parse_args(['--counts', '101', '201', '401'])
        self.assertEqual(post.normalize_counts(args.counts), (101, 201, 401))


if __name__ == '__main__':
    unittest.main()
