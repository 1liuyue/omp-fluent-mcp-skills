"""Unit tests for M2 Fluent Error Locator decision tree."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PKG_SRC = Path(__file__).resolve().parents[1] / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.fluent_error_locator import locate_errors


class FluentErrorLocatorTest(unittest.TestCase):
    def _write_trn(self, tmp: Path, content: str) -> Path:
        p = tmp / "sample.trn"
        p.write_text(content, encoding="utf-8")
        return p

    def test_continuity_oscillation_triggers_rollback_and_urf_step_down(self):
        lines = ["  iter  continuity  x-velocity"]
        seq = [2.0e-3, 4.5e-3, 1.8e-3, 5.1e-3, 2.2e-3, 6.0e-3, 2.5e-3, 5.8e-3]
        for idx, val in enumerate(seq, 1):
            lines.append(f"  {idx}  {val:.4e}  1.0000e-04")
        with tempfile.TemporaryDirectory() as td:
            res = locate_errors(self._write_trn(Path(td), "\n".join(lines)), current_urf_p=0.30)
        self.assertEqual(res["verdict"], "rollback-and-tune")
        self.assertTrue(res["allow_numeric_tuning"])
        self.assertEqual(res["findings"][0]["category"], "continuity_oscillation")
        rec = res["recommendations"][0]
        self.assertEqual(rec["before"], 0.30)
        self.assertEqual(rec["after"], 0.20)
        self.assertEqual(rec["linear_solver_rel_tol_schedule"]["explore"], "1e-2")
        self.assertEqual(rec["linear_solver_rel_tol_schedule"]["converge"], "1e-4")

    def test_negative_cell_volume_escalates_and_forbids_numeric_tuning(self):
        with tempfile.TemporaryDirectory() as td:
            trn = self._write_trn(Path(td), "Error: Negative cell volume detected in zone 68.\nDivergence detected in AMG solver: pressure\n")
            res = locate_errors(trn, current_dt_s=0.02)
        self.assertEqual(res["verdict"], "escalate")
        self.assertFalse(res["allow_numeric_tuning"])
        cats = {f["category"] for f in res["findings"]}
        self.assertIn("negative_cell_volume", cats)
        self.assertEqual(res["recommendations"], [])

    def test_sp0_pm_boundaries_and_wall_ystar_escalation(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            trn = self._write_trn(td_path, "Error: pm/boundaries failed\nreversed flow in 12 faces on outlet.\n")
            wjson = td_path / "wall.json"
            wjson.write_text(json.dumps({"min": 89.97, "max": 4483.73}), encoding="utf-8")
            res = locate_errors(trn, wall_json=wjson)
        self.assertEqual(res["verdict"], "escalate")
        cats = {f["category"] for f in res["findings"]}
        self.assertIn("sp0_pm_boundaries_defect", cats)
        self.assertIn("outlet_reversed_flow", cats)
        self.assertIn("wall_ystar_out_of_range", cats)

    def test_real_historical_transcript_decodes_cleanly(self):
        real_trn = Path(__file__).resolve().parents[1] / "projects" / "stack-legacy" / "runs" / "lineage-probe-20261114" / "fluent-20261114-210305-26012.trn"
        if real_trn.is_file():
            res = locate_errors(real_trn)
            self.assertEqual(res["tool"], "fluent_error_locator.py")
            self.assertIn(res["verdict"], ("proceed", "revise", "rollback-and-tune", "escalate"))


if __name__ == "__main__":
    unittest.main()
