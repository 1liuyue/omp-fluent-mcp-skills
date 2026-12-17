from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.cfd_calc import calc_aero_coeffs, calc_inlet_turbulence, calc_reynolds, calc_yplus  # noqa: E402


class CfdCalcTest(unittest.TestCase):
    def test_reynolds_matches_naca0012_benchmark_order(self):
        res = calc_reynolds(rho=1.225, velocity=51.48, length=1.0, nu=8.58e-6)
        self.assertAlmostEqual(res["outputs"]["Re"], 6.0e6, places=1)
        self.assertEqual(res["outputs"]["regime_hint"], "turbulent-range")

    def test_yplus_flat_plate_and_pipe_return_positive_finite_heights(self):
        fp = calc_yplus(rho=1.225, velocity=51.48, length=1.0, mu=1.789e-5, target_yplus=1.0, layers=20)
        self.assertGreater(fp["outputs"]["first_cell_height_m"], 0.0)
        self.assertAlmostEqual(
            fp["outputs"]["first_cell_height_m"],
            2.0 * fp["outputs"]["first_layer_centroid_m"],
            places=12,
        )
        pipe = calc_yplus(rho=1.0, velocity=10.0, length=0.5, mu=1.8e-5, target_yplus=30.0, correlation="pipe")
        self.assertGreater(pipe["outputs"]["total_bl_thickness_m"], pipe["outputs"]["first_cell_height_m"])

    def test_inlet_turbulence_both_closure_modes(self):
        by_len = calc_inlet_turbulence(velocity=10.0, hydraulic_diameter=0.5, rho=1.2, mu=1.8e-5)
        self.assertGreater(by_len["outputs"]["k_m2_s2"], 0.0)
        self.assertGreater(by_len["outputs"]["epsilon_m2_s3"], 0.0)
        self.assertGreater(by_len["outputs"]["omega_1_s"], 0.0)

        by_ratio = calc_inlet_turbulence(
            velocity=10.0, hydraulic_diameter=0.5, rho=1.2, mu=1.8e-5, intensity_pct=5.0, viscosity_ratio=10.0
        )
        self.assertAlmostEqual(by_ratio["outputs"]["intensity_pct"], 5.0)
        self.assertAlmostEqual(by_ratio["outputs"]["mu_t_ratio"], 10.0)

    def test_aero_coeffs_and_rejects_non_positive_inputs(self):
        coeffs = calc_aero_coeffs(rho=1.2, velocity=10.0, area=2.0, lift=120.0, drag=12.0, p_static=40.0, p_ref=100.0)
        self.assertAlmostEqual(coeffs["outputs"]["dynamic_pressure_pa"], 60.0)
        self.assertAlmostEqual(coeffs["outputs"]["Cl"], 1.0)
        self.assertAlmostEqual(coeffs["outputs"]["Cd"], 0.1)
        self.assertAlmostEqual(coeffs["outputs"]["Cp"], -1.0)

        with self.assertRaises(ValueError):
            calc_reynolds(rho=1.2, velocity=math.nan, length=1.0, mu=1e-5)
        with self.assertRaises(ValueError):
            calc_reynolds(rho=1.2, velocity=-5.0, length=1.0, mu=1e-5)


if __name__ == "__main__":
    unittest.main()
