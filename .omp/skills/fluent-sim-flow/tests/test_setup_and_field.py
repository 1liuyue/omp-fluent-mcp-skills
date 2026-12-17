"""Plausibility band, field-comparison contract, and reference cross-check."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.evidence_checks.field_comparison import field_comparison  # noqa: E402
from omp_platform.checks.evidence_checks.reference_crosscheck import crosscheck_references, reproduce_receipt  # noqa: E402
from omp_platform.checks.evidence_checks.setup_plausibility import check_setup_plausibility  # noqa: E402


class SetupPlausibilityTest(unittest.TestCase):
    def test_omega_scaled_by_1000_is_a_major_finding(self):
        report = check_setup_plausibility(
            {"omega": 1.0e6, "velocity": 10.0},
            {"omega": 1.0e3, "velocity": 10.0},
        )
        names = [item["variable"] for item in report["findings"]]
        self.assertEqual(names, ["omega"])
        self.assertEqual(report["findings"][0]["severity"], "major")
        self.assertGreater(report["findings"][0]["decades"], 1.0)

    def test_within_one_decade_is_silent(self):
        report = check_setup_plausibility({"k": 1.5}, {"k": 0.4})
        self.assertEqual(report["findings"], [])

    def test_unit_system_mismatch_is_reported(self):
        report = check_setup_plausibility(
            {"velocity": 10.0, "unit_system": "SI"},
            {"velocity": 10.0, "unit_system": "BTU"},
        )
        self.assertEqual(report["findings"][0]["variable"], "unit_system")


class FieldComparisonTest(unittest.TestCase):
    def test_missing_declaration_raises(self):
        with self.assertRaises(ValueError):
            field_comparison(
                values=[1.0, 2.0],
                reference=[1.0, 2.0],
                units="m/s",
                interpolation="",
                mask="all",
                normalization="l2_over_ref",
                reference_source="analytical Poiseuille",
            )

    def test_same_input_is_identical_and_matches_hand_norm(self):
        kwargs = dict(
            values=[1.0, 2.0, 3.0],
            reference=[1.0, 2.0, 4.0],
            units="m/s",
            interpolation="already-aligned cell centers",
            mask="all",
            normalization="l2_over_ref",
            reference_source="analytical Poiseuille",
        )
        first = field_comparison(**kwargs)
        second = field_comparison(**kwargs)
        self.assertEqual(first, second)
        # ||e|| = 1, ||ref|| = sqrt(1+4+16) = sqrt(21)
        self.assertAlmostEqual(first["relative_l2"], 21 ** -0.5)
        self.assertEqual(first["normalization_definition"], "||e||_2/||ref||_2")


class ReferenceCrosscheckTest(unittest.TestCase):
    def test_velocity_mismatch_and_script_must_reproduce_receipt(self):
        report = crosscheck_references(
            {"U_inf": 51.48, "area": 1.0, "direction": [0.0, 1.0, 0.0]},
            {"velocity_m_s": 10.0, "reference_area": 1.0, "lift_direction": [0.0, 1.0, 0.0]},
        )
        self.assertEqual([item["variable"] for item in report["findings"]], ["velocity"])
        bad = reproduce_receipt(1.0, 1.01, units="kg/s")
        good = reproduce_receipt(1.0, 1.0, units="kg/s")
        self.assertFalse(bad["matched"])
        self.assertEqual(bad["finding"]["severity"], "blocker")
        self.assertTrue(good["matched"])
        self.assertIsNone(good["finding"])


if __name__ == "__main__":
    unittest.main()
