"""Regression tests for P0-P2 optimization roadmap items."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omp_fluent_mcp.config import load_config, merge_update_config
from omp_platform.post.regional_balance import audit_interior_continuity_flux, thermal_balance
from omp_platform.security import OobAuthError, verify_oob_approval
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

    def test_strict_oob_env_and_config_booleans(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"OMP_FLUENT_APPROVAL_SECRET": "", "OMP_FLUENT_REQUIRE_TTY": "", "OMP_FLUENT_STRICT_OOB": "1"},
            clear=False,
        ):
            with self.assertRaises(OobAuthError) as ctx:
                verify_oob_approval(action="grant_approve", target_id="n-1", actor="alice", stdin_isatty=False)
            self.assertEqual(ctx.exception.code, "interactive_tty_required")

        with mock.patch.dict(
            os.environ,
            {"OMP_FLUENT_APPROVAL_SECRET": "top-secret", "OMP_FLUENT_REQUIRE_HMAC_TTL": "", "OMP_FLUENT_STRICT_OOB": "1"},
            clear=False,
        ):
            with self.assertRaises(OobAuthError) as ctx:
                verify_oob_approval(action="grant_approve", target_id="n-1", actor="alice", approval_token="deadbeef")
            self.assertEqual(ctx.exception.code, "approval_timestamp_required")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            merge_update_config(config_path=cfg_path, updates={"require_tty": True, "require_hmac_ttl": True})
            cfg = load_config(cfg_path)
            self.assertIs(cfg.require_tty, True)
            self.assertIs(cfg.require_hmac_ttl, True)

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
        self.assertIn(("25.1.0", 0), SUPPORTED_FLUENT_PROFILES)
        sp0 = resolve_fluent_profile("24.2.0", 0)
        self.assertEqual(sp0.official_support, "unsupported-below-sp05")
        v251 = resolve_fluent_profile("25.1.0", 0)
        self.assertEqual(v251.official_support, "supported")
        self.assertEqual(v251.env_var, "AWP_ROOT251")
        with self.assertRaisesRegex(ValueError, "unsupported_fluent_version"):
            resolve_fluent_profile("23.1.0", 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "expected-tools.json"
            tools.write_text('{"tools": ["a"]}\n', encoding="utf-8")
            gen = generate_profile(root, expected_tools_path=tools, build_id="20251", product_version="25.1.0", service_pack=0)
            self.assertEqual(gen["profile"]["profile_id"], "fluent-251-sp0-host")
            self.assertEqual(gen["profile"]["compatibility"]["official_support"], "supported")
            res = verify_profile(gen["lock_path"], expected_tools_path=tools)
            self.assertEqual(res["verdict"], "EVIDENCE-COMPLETE")
            self.assertEqual(res["product_version"], "25.1.0")
            self.assertEqual(res["service_pack"], 0)

    def test_interior_continuity_advective_and_diffusive_flux_audit(self) -> None:
        # 2 faces, mdot = 0.5 kg/s each (A->B), Ta=350K, Tb=330K, cp=1000, k=2.0, A=0.1m^2, dx=0.05m
        res = audit_interior_continuity_flux(
            mass_flux_a_to_b_kg_s=[0.5, 0.5],
            temp_a_k=[350.0, 350.0],
            temp_b_k=[330.0, 330.0],
            area_m2=[0.1, 0.1],
            center_distance_m=[0.05, 0.05],
            specific_heat_j_kg_k={"model": "piecewise-linear", "data": [[300.0, 1000.0], [400.0, 1000.0]]},
            thermal_conductivity_w_m_k=2.0,
            reference_temp_k=300.0,
        )
        # Q_adv = 1.0 * 1000 * (350 - 300) = 50000 W
        # Q_diff = 2 * (-2.0 * (330 - 350) / 0.05 * 0.1) = 160 W
        self.assertAlmostEqual(res["mass_flow_a_to_b_kg_s"], 1.0, places=9)
        self.assertAlmostEqual(res["advective_heat_a_to_b_w"], 50000.0, places=9)
        self.assertAlmostEqual(res["diffusive_heat_a_to_b_w"], 160.0, places=9)
        self.assertAlmostEqual(res["into_a_w"] + res["into_b_w"], 0.0, places=9)

        # Out-of-range temperature on piecewise-linear property must fail-closed
        with self.assertRaisesRegex(ValueError, "temperature_out_of_property_range"):
            audit_interior_continuity_flux(
                mass_flux_a_to_b_kg_s=[0.5],
                temp_a_k=[450.0],
                temp_b_k=[330.0],
                area_m2=[0.1],
                center_distance_m=[0.05],
                specific_heat_j_kg_k={"model": "piecewise-linear", "data": [[300.0, 1000.0], [400.0, 1200.0]]},
                thermal_conductivity_w_m_k=2.0,
            )

        # Verify thermal_balance enforces both mass and energy closure across fluid-continuity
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
                    "a": res["into_a_w"],
                    "b": res["into_b_w"],
                    "mass_a_kg_s": res["mass_into_a_kg_s"],
                    "mass_b_kg_s": res["mass_into_b_kg_s"],
                }
            },
            "metrics": {},
        }
        bal = thermal_balance(contract, sample)
        self.assertEqual(bal["overall_verdict"], "EVIDENCE-COMPLETE")
        self.assertAlmostEqual(bal["interfaces"]["mid"]["mass_imbalance_kg_s"], 0.0, places=9)


if __name__ == "__main__":
    unittest.main()
