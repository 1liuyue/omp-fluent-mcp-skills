from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from review_to_contract import analyze_reviews, render_markdown  # noqa: E402


class ReviewToContractTests(unittest.TestCase):
    def test_empty_reviews_returns_inventory_and_zero_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = analyze_reviews(projects_root=Path(tmp) / "projects")
        self.assertEqual(report["packets_scanned"], 0)
        self.assertEqual(report["left_shift_candidates"], [])
        self.assertGreaterEqual(report["upstream_patch_inventory"]["total_rules"], 8)

    def test_classifies_covered_rules_and_ranks_uncovered_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects"
            for run_id in ("run-a", "run-b"):
                rev_dir = projects / "demo" / "runs" / run_id / "reviews"
                rev_dir.mkdir(parents=True)
                packet = {
                    "findings": [
                        {
                            "id": "F-01",
                            "severity": "major",
                            "claim": "Hit pm/boundaries unbound variable when physics= was passed",
                            "action_required": "Use compute_boundary_flux",
                        },
                        {
                            "id": "F-02",
                            "severity": "blocker",
                            "claim": "Unbounded outlet pressure setting crashed run_code",
                            "action_required": "Add AST guard in solver.settings validation",
                        },
                        {
                            "id": "F-03",
                            "severity": "minor",
                            "claim": "Nit formatting only",
                            "action_required": "Ignore",
                        },
                    ]
                }
                (rev_dir / "01-handoff.json").write_text(json.dumps(packet), encoding="utf-8")
                (rev_dir / "review_summary.json").write_text(json.dumps({"ignored": True}), encoding="utf-8")

            report = analyze_reviews(projects_root=projects)
            self.assertEqual(report["packets_scanned"], 2)
            self.assertEqual(report["findings_scanned"], 6)
            self.assertIn("flux_physics_argument", report["already_covered_by_static_contract"])
            self.assertEqual(len(report["left_shift_candidates"]), 1)
            cand = report["left_shift_candidates"][0]
            self.assertEqual(cand["max_severity"], "blocker")
            self.assertEqual(cand["count"], 2)
            self.assertEqual(cand["priority_score"], 6)
            self.assertEqual(
                cand["suggested_target"],
                "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/contracts.py",
            )

            md = render_markdown(report)
            self.assertIn("Review-to-Contract Left-Shift Report", md)
            self.assertIn("flux_physics_argument", md)


if __name__ == "__main__":
    unittest.main()
