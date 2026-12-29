"""Regression tests for P0-P2 optimization roadmap items."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omp_platform.post.regional_balance import thermal_balance
from omp_platform.viz.renderer import render_exploratory_figure_contract
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.profile import (
    SUPPORTED_FLUENT_PROFILES,
    generate_profile,
    resolve_fluent_profile,
    verify_profile,
)


class OptimizationRoadmapTests(unittest.TestCase):
    def test_pyfluent_backend_connect_isolates_process_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "run-1"
            work_dir.mkdir()
            observed_cwds: list[Path] = []
            original_cwd = Path.cwd().resolve()

            def _fake_launcher(**kwargs):
                observed_cwds.append(Path.cwd().resolve())
                return mock.MagicMock()

            backend = PyFluentBackend(dimension=3, work_dir=work_dir, launcher=_fake_launcher)
            backend.connect()
            self.assertEqual(len(observed_cwds), 1)
            self.assertEqual(observed_cwds[0], (work_dir / "_fluent_cwd").resolve())
            self.assertEqual(Path.cwd().resolve(), original_cwd)

    def test_profile_drift_reports_categories_and_remediation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "expected-tools.json"
            tools.write_text('{"tools": ["a"]}\n', encoding="utf-8")
            gen = generate_profile(root, expected_tools_path=tools, build_id="10192")
            tools.write_text('{"tools": ["a", "b"]}\n', encoding="utf-8")
            res = verify_profile(gen["lock_path"], expected_tools_path=tools)
            self.assertEqual(res["reason"], "profile_hash_drift")
            self.assertEqual(res["drift_categories"], ["tool_surface_contract"])
            self.assertIn("omp-fluent profile generate", res["remediation"])

    def test_exploratory_figure_contract_isolated_from_delivery_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-exp"
            run_dir.mkdir()
            res = render_exploratory_figure_contract(
                run_dir,
                figure_id="explore-velocity",
                template="contour_2d",
                backend="auto",
                preset="thesis-cn",
            )
            self.assertTrue(res["exploratory"])
            self.assertFalse(res["delivery_eligible"])
            self.assertTrue(Path(res["recipe_path"]).is_file())
            self.assertIn("exploratory_figures", res["recipe_path"])
            self.assertFalse((run_dir / "result" / "figures" / "figure_manifest.json").exists())

    def test_multi_version_fluent_profile_registry(self) -> None:
        self.assertIn(("24.2.0", 0), SUPPORTED_FLUENT_PROFILES)
        self.assertNotIn(("25.1.0", 0), SUPPORTED_FLUENT_PROFILES)
        sp0 = resolve_fluent_profile("24.2.0", 0)
        self.assertEqual(sp0.official_support, "unsupported-below-sp05")
        sp5 = resolve_fluent_profile("24.2.0", 5)
        self.assertEqual(sp5.official_support, "supported")
        self.assertEqual(sp5.env_var, "AWP_ROOT242")
        with self.assertRaisesRegex(ValueError, "unsupported_fluent_version"):
            resolve_fluent_profile("23.1.0", 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "expected-tools.json"
            tools.write_text('{"tools": ["a"]}\n', encoding="utf-8")
            gen = generate_profile(root, expected_tools_path=tools, build_id="test", product_version="24.2.0", service_pack=5)
            self.assertEqual(gen["profile"]["profile_id"], "fluent-242-sp05-host")
            self.assertEqual(gen["profile"]["compatibility"]["official_support"], "supported")
            res = verify_profile(gen["lock_path"], expected_tools_path=tools)
            self.assertEqual(res["verdict"], "EVIDENCE-COMPLETE")
            self.assertEqual(res["product_version"], "24.2.0")
            self.assertEqual(res["service_pack"], 5)

    def test_thermal_balance_fluid_continuity_closure(self) -> None:
        contract = {
            "regions": {"r1": {"kind": "fluid"}, "r2": {"kind": "fluid"}},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "region": "r1"},
                "outlet": {"kind": "pressure-outlet", "region": "r2"},
            },
            "bindings": {"inlet": {"zone": "z_in"}, "outlet": {"zone": "z_out"}},
            "interfaces": {"mid": {"kind": "fluid-continuity", "region_a": "r1", "region_b": "r2"}},
            "sources": {},
            "metrics": {},
            "tolerances": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 1e-3},
        }
        sample = {
            "regions": {
                "r1": {"volume_m3": 1.0, "min_k": 340.0, "volume_average_k": 345.0, "max_k": 350.0},
                "r2": {"volume_m3": 1.0, "min_k": 330.0, "volume_average_k": 335.0, "max_k": 340.0},
            },
            "boundaries": {
                "z_in": {"heat_rate_w": 50160.0, "mass_flow_kg_s": 1.0},
                "z_out": {"heat_rate_w": -50160.0, "mass_flow_kg_s": -1.0},
            },
            "interfaces": {
                "mid": {
                    "a": -50160.0,
                    "b": 50160.0,
                    "mass_a_kg_s": -1.0,
                    "mass_b_kg_s": 1.0,
                }
            },
            "metrics": {},
        }
        bal = thermal_balance(contract, sample)
        self.assertEqual(bal["overall_verdict"], "EVIDENCE-COMPLETE")
        self.assertAlmostEqual(bal["interfaces"]["mid"]["mass_imbalance_kg_s"], 0.0, places=9)


if __name__ == "__main__":
    unittest.main()
