"""Phase 4 regressions: QoI criteria with scale/absolute tolerance and preservation guards."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.workflow.health import (  # noqa: E402
    monitor_spec,
    simulation_health,
    validate_criteria,
)


def _rows(values, *, start=10, qoi_key="qoi"):
    rows = []
    for idx, value in enumerate(values):
        rows.append(
            {
                "iteration": start + idx,
                "residuals": {"cont": 1e-5},
                "monitors": {qoi_key: value},
                "mass_in_kg_s": 1.0,
                "mass_out_kg_s": -1.0,
            }
        )
    return rows


def _criteria(monitor, **extra):
    base = {"residuals": {"cont": 1e-3}, "monitors": {"qoi": monitor}, "window": 2, "windows": 2}
    base.update(extra)
    return base


class SimulationHealthQoiTests(unittest.TestCase):
    def test_numeric_legacy_monitor_is_preserved(self) -> None:
        constant = simulation_health(
            criteria=_criteria(1e-3), samples=_rows([5.0] * 4), iteration=13
        )
        self.assertEqual(constant["overall"], "MET")
        self.assertEqual(constant["checks"]["monitors.qoi"]["status"], "MET")
        self.assertEqual(constant["checks"]["monitors.qoi"]["metric_kind"], "relative")

        zero = simulation_health(
            criteria=_criteria(1e-3), samples=_rows([0.0] * 4), iteration=13
        )
        self.assertEqual(zero["checks"]["monitors.qoi"]["status"], "UNKNOWN")
        self.assertIsNone(zero["checks"]["monitors.qoi"]["value"])

    def test_constant_zero_passes_declared_absolute_tolerance(self) -> None:
        criteria = _criteria({"abs_tol": 1e-5, "unit": "Pa"})
        report = simulation_health(criteria=criteria, samples=_rows([0.0] * 4), iteration=13)
        check = report["checks"]["monitors.qoi"]
        self.assertEqual(check["status"], "MET")
        self.assertEqual(check["metric_kind"], "absolute")
        self.assertEqual(check["unit"], "Pa")
        self.assertFalse(report["physical_signoff"])
        self.assertIn("physical", report["signoff_note"])

    def test_near_zero_oscillation_requires_scale_or_abs_tolerance(self) -> None:
        oscillation = _rows([1e-7, -1e-7, 1e-7, -1e-7])
        unknown = simulation_health(
            criteria=_criteria(1e-3), samples=oscillation, iteration=13
        )
        self.assertEqual(unknown["checks"]["monitors.qoi"]["status"], "UNKNOWN")

        absolute = simulation_health(
            criteria=_criteria({"abs_tol": 1e-6}), samples=oscillation, iteration=13
        )
        self.assertEqual(absolute["checks"]["monitors.qoi"]["status"], "MET")

        scaled = simulation_health(
            criteria=_criteria({"rel_tol": 1e-3, "reference_scale": 1.0}),
            samples=oscillation,
            iteration=13,
        )
        check = scaled["checks"]["monitors.qoi"]
        self.assertEqual(check["status"], "MET")
        self.assertEqual(check["metric_kind"], "relative")
        self.assertAlmostEqual(check["value"], 2e-7, delta=1e-9)

    def test_absolute_tolerance_violation_unmet(self) -> None:
        report = simulation_health(
            criteria=_criteria({"abs_tol": 1e-7}),
            samples=_rows([1e-7, -1e-7, 1e-7, -1e-7]),
            iteration=13,
        )
        self.assertEqual(report["checks"]["monitors.qoi"]["status"], "UNMET")
        self.assertEqual(report["overall"], "UNMET")

    def test_gap_stale_and_none_values_are_guarded(self) -> None:
        criteria = _criteria({"abs_tol": 1e-5})
        gap_rows = _rows([0.0] * 4)
        gap_rows[2]["iteration"] = 99
        gap = simulation_health(criteria=criteria, samples=gap_rows, iteration=13)
        self.assertEqual(gap["overall"], "UNKNOWN")
        self.assertEqual(gap["reason"], "stale_or_discontinuous_history")

        stale = simulation_health(criteria=criteria, samples=_rows([0.0] * 4), iteration=14)
        self.assertEqual(stale["overall"], "UNKNOWN")
        self.assertEqual(stale["reason"], "stale_or_discontinuous_history")

        missing_rows = _rows([0.0] * 4)
        missing_rows[3]["monitors"]["qoi"] = None
        missing = simulation_health(criteria=criteria, samples=missing_rows, iteration=13)
        self.assertEqual(missing["checks"]["monitors.qoi"]["status"], "UNKNOWN")

    def test_residual_met_but_conservation_unmet(self) -> None:
        criteria = _criteria({"abs_tol": 1e-5}, mass_relative_error=1e-3)
        rows = _rows([0.0] * 4)
        for row in rows:
            row["mass_out_kg_s"] = -1.05
        report = simulation_health(criteria=criteria, samples=rows, iteration=13)
        self.assertEqual(report["checks"]["residuals.cont"]["status"], "MET")
        self.assertEqual(report["checks"]["monitors.qoi"]["status"], "MET")
        self.assertEqual(report["checks"]["mass"]["status"], "UNMET")
        self.assertEqual(report["overall"], "UNMET")

    def test_validate_criteria_mass_is_optional_and_specs_validated(self) -> None:
        validate_criteria(_criteria(1e-3))
        validate_criteria(_criteria({"rel_tol": 1e-3, "abs_tol": 1e-6}))
        with self.assertRaises(ValueError):
            validate_criteria(_criteria({"unit": "Pa"}))
        with self.assertRaises(ValueError):
            validate_criteria(_criteria({"abs_tol": -1.0}))
        with self.assertRaises(ValueError):
            validate_criteria(_criteria({"rel_tol": 1e-3, "unknown": 1}))
        with self.assertRaises(ValueError):
            validate_criteria(_criteria(1e-3, mass_relative_error=0.0))
        spec = monitor_spec("qoi", {"rel_tol": 1e-3, "reference_scale": 0.1, "unit": "m/s"})
        self.assertEqual(spec["reference_scale"], 0.1)
        self.assertEqual(spec["unit"], "m/s")

    def test_transient_stays_separate_and_not_physical_signoff(self) -> None:
        report = simulation_health(
            criteria=_criteria({"abs_tol": 1e-5}),
            samples=_rows([0.0] * 4),
            iteration=13,
            time_model="transient",
        )
        self.assertEqual(report["overall"], "UNKNOWN")
        self.assertIn("transient", report["reason"])
        self.assertEqual(report["checks"], {})
        self.assertFalse(report["physical_signoff"])
        json.dumps(report, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
