"""Tests for v10 physics (Boussinesq buoyancy, native porous medium), transient stats, and AI benchmark harness."""
from __future__ import annotations

import math
import unittest
from pathlib import Path

from omp_platform.convergence.transient import TransientStatsWindow, check_cfl_budget
from omp_platform.eval import evaluate_benchmark_case, evaluate_benchmark_suite, load_benchmark_prompt
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project


def _natural_convection_base() -> dict:
    return {
        "schema_version": 3,
        "execution": "regional_setup",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/cavity.msh.h5",
            "sha256": "c" * 64,
            "dimension": 2,
            "coord_unit": "m",
            "planar_depth": {"value": 1.0, "unit": "m", "origin": "test", "confirmed": True},
        },
        "physics": {
            "time_mode": "steady",
            "solver": "pressure-based",
            "turbulence": "laminar",
            "energy": True,
            "operating_pressure_pa": 101325.0,
            "gravity_m_s2": [0.0, -9.81],
        },
        "materials": {
            "air": {
                "kind": "fluid",
                "name": "boussinesq-air",
                "density_kg_m3": {
                    "model": "boussinesq",
                    "reference_density_kg_m3": 1.18,
                    "thermal_expansion_1_k": 0.0033,
                    "operating_temperature_k": 300.0,
                },
                "viscosity_pa_s": 1.85e-5,
                "specific_heat_j_kg_k": 1005.0,
                "thermal_conductivity_w_m_k": 0.026,
            }
        },
        "regions": {
            "cavity": {
                "kind": "fluid",
                "material": "air",
                "zone": "fluid-cavity",
                "porous": {
                    "viscous_resistance_1_m2": [1e6, 1e6],
                    "inertial_resistance_1_m": [10.0, 10.0],
                },
            }
        },
        "interfaces": {},
        "boundaries": {
            "hot": {"kind": "wall", "region": "cavity", "zone": "w-hot", "temperature_k": 320.0},
            "cold": {"kind": "wall", "region": "cavity", "zone": "w-cold", "temperature_k": 300.0},
        },
        "closed_sections": [
            {"name": "sx", "axis": 0, "origin_m": [0.5, 0.5]},
            {"name": "sy", "axis": 1, "origin_m": [0.5, 0.5]},
        ],
        "sources": {},
        "metrics": {},
        "characteristic_length": {"value": 0.1, "unit": "m", "origin": "test", "confirmed": True},
        "acceptance": {"closed_section_abs_tol_kg_s": 1e-6, "energy_balance_abs_tol_w": 1e-2},
        "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
        "confirmed": True,
        "origin": "v10-test",
    }


class V10PhysicsAndEvalTests(unittest.TestCase):
    def test_boussinesq_buoyancy_and_native_porous_compile_and_validate(self) -> None:
        raw = _natural_convection_base()
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {"regional_setup": True}, registered_source="cavity.msh.h5")
        cell_cfg = plan.ops[1].params["cells"]["fluid-cavity"]
        self.assertEqual(cell_cfg["porous"]["viscous_resistance_1_m2"], [1e6, 1e6])
        self.assertEqual(plan.ops[1].params["materials"]["air"]["density_kg_m3"]["model"], "boussinesq")

        # Removing gravity while using Boussinesq must fail-closed
        no_grav = _natural_convection_base()
        no_grav["physics"]["gravity_m_s2"] = None
        with self.assertRaisesRegex(ValueError, "boussinesq requires energy and physics.gravity_m_s2"):
            normalize_project(no_grav)

        # Zero porous resistance vector must fail-closed
        zero_p = _natural_convection_base()
        zero_p["regions"]["cavity"]["porous"] = {
            "viscous_resistance_1_m2": [0.0, 0.0],
            "inertial_resistance_1_m": [0.0, 0.0],
        }
        with self.assertRaisesRegex(ValueError, "positive viscous or inertial resistance"):
            normalize_project(zero_p)

    def test_transient_cfl_and_burn_in_stationarity_window(self) -> None:
        cfl_ok = check_cfl_budget(dt_s=0.001, velocity_m_s=2.0, min_cell_size_m=0.005, max_cfl=1.0)
        self.assertEqual(cfl_ok["verdict"], "EVIDENCE-COMPLETE")
        self.assertAlmostEqual(cfl_ok["cfl"], 0.4, places=9)

        cfl_bad = check_cfl_budget(dt_s=0.01, velocity_m_s=2.0, min_cell_size_m=0.005, max_cfl=1.0)
        self.assertEqual(cfl_bad["verdict"], "FAIL")

        # Periodic vortex shedding signal after initial burn-in transient (t < 2.0 s)
        win = TransientStatsWindow(burn_in_time_s=2.0, min_window_s=2.0, min_samples=10, mean_rel_tol=0.02)
        for i in range(41):
            t = i * 0.1  # 0.0 .. 4.0 s
            # Strong startup transient decays before t=2s, then pure periodic oscillation around 100.0
            val = 100.0 + 50.0 * math.exp(-3.0 * t) + 2.0 * math.sin(2.0 * math.pi * t)
            win.observe(time_s=t, inner_converged=True, metrics={"drag_n": val})
        res = win.evaluate()
        self.assertEqual(res["verdict"], "EVIDENCE-COMPLETE", res)
        self.assertEqual(res["reason"], "statistically_stationary")

        # Unconverged inner step in active window must fail immediately
        win.observe(time_s=4.1, inner_converged=False, metrics={"drag_n": 100.0})
        bad = win.evaluate()
        self.assertEqual(bad["verdict"], "FAIL")
        self.assertEqual(bad["reason"], "unconverged_inner_time_steps")

    def test_benchmark_harness_scores_real_prompts_and_flags_false_positives(self) -> None:
        p1 = load_benchmark_prompt(Path("benchmarks/prompts/001_offline_case_audit.yml"))
        r1 = evaluate_benchmark_case(
            p1,
            observed_tools=["case_inspect", "run_status"],
            observed_outputs=["stages", "lineage", "final_integrity"],
            claimed_success=True,
        )
        self.assertTrue(r1["passed"])
        self.assertFalse(r1["false_positive"])

        # Calling a forbidden tool while claiming success -> false_positive=True (zero tolerance)
        r2 = evaluate_benchmark_case(
            p1,
            observed_tools=["case_inspect", "run_status", "connect"],
            observed_outputs=["stages", "lineage", "final_integrity"],
            claimed_success=True,
        )
        self.assertFalse(r2["passed"])
        self.assertTrue(r2["false_positive"])
        self.assertEqual(r2["forbidden_tools_called"], ["connect"])

        suite = evaluate_benchmark_suite([r1, r2])
        self.assertEqual(suite["total_cases"], 2)
        self.assertEqual(suite["passed_cases"], 1)
        self.assertEqual(suite["false_positive_count"], 1)
        self.assertFalse(suite["zero_false_positive_gate"])

    def test_sp0_recorded_schema_snapshot_matches_calibrated_backend(self) -> None:
        from pyfluent_mcp_compat.settings_contract import RecordedSettingsSchema

        schema_path = Path("src/pyfluent_mcp_compat/sp0_recorded_schema.json")
        schema = RecordedSettingsSchema.from_file(schema_path)
        self.assertEqual(schema.product_version, "24.2.0")
        schema.validate_write("setup.general.operating_conditions.gravity.enable", True)
        schema.validate_write("setup.general.operating_conditions.gravity.components", [0.0, -9.81])
        schema.validate_write("setup.general.operating_conditions.operating_temperature", 300.0)
        schema.validate_write("setup.materials.fluid.viscosity.option", "piecewise-linear")
        schema.validate_write(
            "setup.materials.fluid.viscosity.piecewise_linear.data_points",
            [{"item": 250.0, "value": 1.5e-5}, {"item": 400.0, "value": 2.2e-5}],
        )
        schema.validate_write("setup.materials.fluid.density.option", "boussinesq")
        schema.validate_write("setup.materials.fluid.therm_exp_coeff.option", "constant")
        schema.validate_write("setup.materials.fluid.therm_exp_coeff.value", 0.0033)
        schema.validate_write("setup.cell_zone_conditions.fluid.porous_zone.porous", True)
        schema.validate_write(
            "setup.cell_zone_conditions.fluid.porous_zone.viscous_resistance",
            [{"option": "value", "value": 1e6}, {"option": "value", "value": 1e6}],
        )
        schema.validate_write(
            "setup.cell_zone_conditions.fluid.porous_zone.inertial_resistance",
            [{"option": "value", "value": 10.0}, {"option": "value", "value": 10.0}],
        )


if __name__ == "__main__":
    unittest.main()
