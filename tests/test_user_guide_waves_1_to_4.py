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
from omp_platform.journal_modernize import audit_converted_pyfluent_script, build_case_snapshot_gci_plan
from omp_platform.setup_compiler import compile_setup_spec, diff_state_snapshots
from omp_platform.solve_guard import SmartSolveGuardConfig, SmartSolveGuardState, evaluate_live_step
from omp_platform.variable_units import build_safe_expression, convert_quantity_to_si, resolve_canonical_variable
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

    def test_wave3_variable_catalog_quantity_and_expression_builder(self) -> None:
        v = resolve_canonical_variable("SV_T")
        self.assertEqual(v["status"], "ok")
        self.assertEqual(v["catalog_attr"], "TEMPERATURE")

        q = convert_quantity_to_si(15.0, "mm")
        self.assertEqual(q["status"], "ok")
        self.assertAlmostEqual(q["si_value"], 0.015, places=6)

        expr = build_safe_expression("area_ave", "temperature", ["inlet"])
        self.assertEqual(expr["status"], "ok")
        self.assertIn("inlet", expr["expression"])

    def test_wave3_setup_compiler_and_state_diff(self) -> None:
        compiled = compile_setup_spec(
            {
                "exposure_level": "BETA",
                "models": {"energy": {"enabled": True}},
                "boundary_conditions": {"velocity_inlet": {"inlet": {"momentum": {"velocity": {"value": 2.0}}}}},
                "methods": {"p_v_coupling": {"flow_scheme": "Coupled"}},
            }
        )
        self.assertEqual(compiled["status"], "ok")
        self.assertEqual(
            compiled["sections_compiled"],
            ["exposure_level", "models", "boundary_conditions", "methods"],
        )
        self.assertIn(".set_exposure_level('BETA')", compiled["code"])

        diff = diff_state_snapshots(
            {"models": {"energy": {"enabled": False}}, "methods": {"scheme": "SIMPLE"}},
            {"models": {"energy": {"enabled": True}}, "methods": {"scheme": "Coupled"}},
        )
        self.assertEqual(diff["changed_count"], 2)

    def test_wave3_smart_solve_guard(self) -> None:
        st = SmartSolveGuardState()
        cfg = SmartSolveGuardConfig(max_residual_jump_factor=10.0, target_continuity=1e-4, min_iters_before_early_stop=5)
        self.assertIsNone(evaluate_live_step(1, {"continuity": 1e-2}, state=st, config=cfg))
        # Deduplicate same iteration
        self.assertIsNone(evaluate_live_step(1, {"continuity": 999.0}, state=st, config=cfg))
        # Sharp 100x jump triggers interrupt
        reason = evaluate_live_step(2, {"continuity": 2.0}, state=st, config=cfg)
        self.assertIsNotNone(reason)
        self.assertIn("residual_jump", reason)

        st2 = SmartSolveGuardState()
        reason2 = evaluate_live_step(10, {"continuity": 5e-5}, state=st2, config=cfg)
        self.assertIsNotNone(reason2)
        self.assertIn("target_continuity_reached", reason2)

    def test_wave4_journal_modernize_and_auto_gci_plan(self) -> None:
        audit = audit_converted_pyfluent_script(
            'solver.settings.setup.models.energy.enabled = True\n'
            'solver.execute_tui("/define/models/viscous/kw-sst yes")\n'
        )
        self.assertEqual(audit["status"], "ok")
        self.assertEqual(audit["settings_api_calls"], 1)
        self.assertEqual(audit["execute_tui_count"], 1)

        plan = build_case_snapshot_gci_plan(
            base_case="coarse.cas.h5",
            medium_mesh="med.msh.h5",
            fine_mesh="fine.msh.h5",
            target_expression="AreaAve(StaticPressure,['inlet'])",
            target_locations=["inlet"],
        )
        self.assertEqual(plan["status"], "ok")
        self.assertEqual(len(plan["grids"]), 3)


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
