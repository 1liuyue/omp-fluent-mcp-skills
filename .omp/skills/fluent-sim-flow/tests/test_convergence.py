"""Fixture transcripts for the mechanical convergence check."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.evidence_checks.convergence import (  # noqa: E402
    check_convergence,
    criteria_from_documents,
)


def _table(columns: list[str], rows: list[list[str]]) -> str:
    lines = ["iter " + " ".join(columns) + " time/iter"]
    for index, values in enumerate(rows, start=1):
        lines.append(str(index) + " " + " ".join(values) + " 0:00:01")
    return "\n".join(lines) + "\n"


def _criteria(columns: list[str], window: int = 2) -> list[dict]:
    criteria = []
    for column in columns:
        threshold = 1e-4 if column == "continuity" else 1e-3
        criteria.append({
            "id": column,
            "kind": "residual",
            "metric_id": column,
            "operator": "<",
            "threshold": threshold,
            "window": window,
        })
    return criteria


def _low(columns: list[str], n: int = 2) -> str:
    row = ["1e-6" if column == "continuity" else "1e-5" for column in columns]
    return _table(columns, [row] * n)


class ConvergenceCheckTest(unittest.TestCase):
    def test_k_epsilon_header_converges_on_its_own_columns(self):
        columns = ["continuity", "x-velocity", "y-velocity", "z-velocity", "k", "epsilon"]
        report = check_convergence(_low(columns), _criteria(columns))
        self.assertEqual(report["columns"], columns)
        self.assertEqual(report["solve_outcome"], "converged")

    def test_k_omega_sst_uses_omega_column(self):
        columns = ["continuity", "x-velocity", "y-velocity", "z-velocity", "k", "omega"]
        report = check_convergence(_low(columns), _criteria(columns))
        self.assertIn("omega", report["columns"])
        self.assertNotIn("epsilon", report["columns"])
        self.assertEqual(report["solve_outcome"], "converged")

    def test_spalart_allmaras_uses_nut_column(self):
        columns = ["continuity", "x-velocity", "y-velocity", "z-velocity", "nut"]
        report = check_convergence(_low(columns), _criteria(columns))
        self.assertEqual(report["columns"], columns)
        self.assertEqual(report["solve_outcome"], "converged")

    def test_energy_equation_is_a_real_column(self):
        columns = ["continuity", "x-velocity", "y-velocity", "z-velocity", "energy", "k", "epsilon"]
        report = check_convergence(_low(columns), _criteria(columns))
        self.assertIn("energy", report["columns"])
        self.assertEqual(report["solve_outcome"], "converged")

    def test_resume_ignores_converged_phrase_before_offset(self):
        columns = ["continuity", "x-velocity", "y-velocity", "z-velocity", "k", "epsilon"]
        old = "solution is converged\n" + _low(columns)
        new = _table(columns, [
            ["1e-1", "1e-1", "1e-1", "1e-1", "1e-1", "1e-1"],
            ["5e-2", "5e-2", "5e-2", "5e-2", "5e-2", "5e-2"],
        ])
        text = old + new
        report = check_convergence(text, _criteria(columns), byte_offset=len(old.encode("utf-8")))
        self.assertFalse(report["solver_declared_in_segment"])
        self.assertEqual(report["solve_outcome"], "unconverged")
        self.assertEqual(report["evidence_span"]["start_byte"], len(old.encode("utf-8")))

    def test_nan_in_segment_is_diverged(self):
        columns = ["continuity", "x-velocity", "y-velocity", "z-velocity", "k", "epsilon"]
        text = _table(columns, [["nan", "1e-5", "1e-5", "1e-5", "1e-5", "1e-5"]])
        report = check_convergence(text, _criteria(columns, window=1))
        self.assertEqual(report["solve_outcome"], "diverged")
        self.assertTrue(report["non_finite"])

    def test_phrase_alone_does_not_count_as_converged(self):
        columns = ["continuity", "x-velocity"]
        text = "solution is converged\n" + _table(columns, [["1e-1", "1e-1"], ["1e-1", "1e-1"]])
        report = check_convergence(text, _criteria(columns))
        self.assertTrue(report["solver_declared_in_segment"])
        self.assertEqual(report["solve_outcome"], "stalled")

    def test_monitor_must_be_stable_when_declared(self):
        columns = ["continuity", "x-velocity"]
        criteria = _criteria(columns) + [{
            "id": "outlet",
            "kind": "monitor",
            "metric_id": "outlet-flow",
            "operator": "rel<=",
            "threshold": 0.01,
            "window": 3,
        }]
        moving = check_convergence(_low(columns), criteria, monitors={"outlet-flow": [1.0, 1.2, 1.5]})
        stable = check_convergence(_low(columns), criteria, monitors={"outlet-flow": [1.0, 1.001, 1.002]})
        missing = check_convergence(_low(columns), criteria, monitors={})
        self.assertEqual(moving["solve_outcome"], "unconverged")
        self.assertEqual(stable["solve_outcome"], "converged")
        self.assertEqual(missing["solve_outcome"], "unconverged")
        self.assertFalse(missing["monitors"][0]["met"])

    def test_flat_residual_above_criterion_is_stalled(self):
        columns = ["continuity"]
        text = _table(columns, [["1e-2"], ["1e-2"], ["1e-2"]])
        report = check_convergence(text, _criteria(columns, window=3))
        self.assertEqual(report["solve_outcome"], "stalled")

    def test_strict_rise_is_diverged_before_criteria(self):
        columns = ["continuity"]
        text = _table(columns, [["1e-4"], ["2e-4"], ["3e-4"], ["4e-4"], ["5e-4"]])
        report = check_convergence(text, _criteria(columns, window=5))
        self.assertEqual(report["solve_outcome"], "diverged")
        self.assertTrue(report["rising"]["detected"])

    def test_run_json_criteria_override_residual_settings(self):
        doc = {"criteria": [{
            "id": "continuity",
            "kind": "residual",
            "metric_id": "continuity",
            "operator": "<",
            "threshold": 1e-8,
            "window": 4,
        }]}
        settings = {"equations": {"continuity": {"absolute_criteria": 1e-3}}}
        chosen = criteria_from_documents(doc, settings)
        self.assertEqual(chosen, doc["criteria"])

    def test_settings_absolute_criteria_used_when_run_json_has_none(self):
        chosen = criteria_from_documents(
            {"criteria": [{"id": "flow", "metric_id": "outlet", "operator": "<=", "threshold": 0.01}]},
            {"equations": {"continuity": {"absolute_criteria": 1e-4}, "k": {"absolute_criteria": 1e-3}}},
        )
        self.assertEqual([item["metric_id"] for item in chosen], ["continuity", "k"])
        self.assertEqual(chosen[0]["threshold"], 1e-4)
        self.assertEqual(chosen[0]["operator"], "<")


if __name__ == "__main__":
    unittest.main()
