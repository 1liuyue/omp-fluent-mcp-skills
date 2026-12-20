"""Comprehensive unit tests for User Guide Waves 1-4 upgrades."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.case_reader_fast import inspect_case_fast
from omp_platform.evidence import load_evidence_module
from pyfluent_mcp_compat.backend import CompatPyFluentBackend


class TestUserGuideWavesSync(unittest.TestCase):
    def test_wave1_evidence_bridge_and_modular_skill(self) -> None:
        gt = load_evidence_module("gate_table")
        self.assertTrue(hasattr(gt, "load_contract"))
        skill_md = ROOT / ".omp" / "skills" / "fluent-data-offline" / "SKILL.md"
        self.assertTrue(skill_md.is_file())
        self.assertIn("fluent-data-offline", skill_md.read_text(encoding="utf-8"))

    def test_wave2_case_reader_fast_missing_input(self) -> None:
        res = inspect_case_fast(ROOT / "nonexistent_case_file.cas.h5")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "input_missing")
        self.assertTrue(hasattr(CompatPyFluentBackend, "wildcard_baseline"))


class TestUserGuideWavesAsync(unittest.IsolatedAsyncioTestCase):
    async def test_wave2_unc_cwd_rejected(self) -> None:
        b = CompatPyFluentBackend()
        res = await b.connect(cwd=r"\\fileserver\share\cfd")
        self.assertEqual(res.status, "error")
        self.assertEqual(res.error_code, "invalid_fluent_path")

    async def test_wave4_svar_patch_rejects_non_finite(self) -> None:
        b = CompatPyFluentBackend()
        # Mock _require so we test input validation without live solver
        b._require = lambda: object()  # type: ignore[method-assign]
        res = await b.patch_solution_variable(zone_name="fluid-2", variable_name="SV_T", values=[300.0, float("nan")])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "result_not_finite")


if __name__ == "__main__":
    unittest.main()
