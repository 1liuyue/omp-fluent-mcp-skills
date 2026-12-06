"""Unit tests for P0/P1/P2 upgrades distilled from PyFluent Connectivity API & 29 official examples."""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.acoustics_modes import compute_fft_spl, decompose_tyler_sofrin_modes
from omp_platform.autopilot import evaluate_transcript_and_plan
from omp_platform.monitor_audit import audit_monitor_file
from omp_platform.physics_oracle import run_oracle
from omp_platform.pitfalls import load_pitfalls, match_text
from omp_platform.surrogate import load_table
from pyfluent_mcp_compat._upstream_bridge import get_connection_diagnostics, verify_upstream_contracts
from pyfluent_mcp_compat.contracts import contract_warnings
from pyfluent_mcp_compat.tool_flux import boundary_flux_tool


class TestPyFluentDocsUpgrades(unittest.TestCase):
    def test_upstream_bridge_resilient_and_sanitized_diagnostics(self) -> None:
        rep = verify_upstream_contracts()
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["checks"].get("resilient.enable_resilient_mode"))

        fake_solver = SimpleNamespace(
            _fluent_connection=SimpleNamespace(
                _error_state=SimpleNamespace(name="gRPCError", details="simulated disconnect")
            ),
            connection_properties=SimpleNamespace(
                cortex_pid=12345,
                fluent_host_pid=12346,
                cortex_pwd="/tmp/run",
                inside_container=False,
                password="SUPER_SECRET_PASSWORD",
            ),
        )
        diag = get_connection_diagnostics(fake_solver)
        self.assertEqual(diag["error_state"]["name"], "gRPCError")
        self.assertEqual(diag["connection_properties"]["cortex_pid"], 12345)
        self.assertNotIn("password", diag["connection_properties"])

    def test_contracts_advisory_warnings(self) -> None:
        w1 = contract_warnings('study.export_design_table(filepath="design_table.csv")')
        self.assertTrue(any("parametric_relative_export_path" in w for w in w1))

        w2 = contract_warnings('session.workflow.InitializeWorkflow(WorkflowType="Watertight Geometry")')
        self.assertTrue(any("workflow_initialize_reentry" in w for w in w2))

        w3 = contract_warnings('val = eval(solver.scheme.exec("(ti-menu-load-string ...)"))')
        self.assertTrue(any("scheme_eval_unsafe" in w for w in w3))

        w4 = contract_warnings("mat.tliquidus = 1687.0")
        self.assertTrue(any("solidification_tliquidus_typo" in w for w in w4))

    def test_pitfalls_expanded_catalog(self) -> None:
        items = load_pitfalls()
        self.assertGreaterEqual(len(items), 22)
        hits = match_text("mat.tliquidus = 1687", mode="code")
        self.assertTrue(any(h["id"] == "PF-SOLIDIFICATION-TYPO-DELH" for h in hits))

    def test_monitor_audit_skips_flow_time_and_supports_transient(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "thermal.out"
            lines = ['(title "Thermal")', '("time-step" "flow-time" "max-temp")']
            for i in range(1, 25):
                lines.append(f"{i} {i * 0.5:.3f} {300.0 + i * 2.0:.3f}")
            out_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = audit_monitor_file(out_file, mode="transient")
            self.assertEqual(res["status"], "EVIDENCE-COMPLETE")
            names = [m["name"] for m in res["monitors"]]
            self.assertEqual(names, ["max-temp"])

    def test_autopilot_density_based_recommends_courant(self) -> None:
        res = evaluate_transcript_and_plan(
            residuals={"continuity": [1e-4, 2e-4, 5e-4, 1e-3, 3e-3, 8e-3, 2e-2, 5e-2]},
            solver_type="density-based",
            probe_host_commit=False,
        )
        plan_text = "\n".join(res["next_pyfluent_plan"])
        self.assertIn("courant_number", plan_text)

    def test_physics_oracle_multiphysics_and_non_flow(self) -> None:
        res = run_oracle(
            {
                "flow_solved": False,
                "heat_in_w": 200.0,
                "heat_out_w": -200.5,
                "emissivity": 0.85,
                "species_mass_fractions": [0.23, 0.77],
                "cell_voltage_v": 1.73,
                "open_circuit_v": 1.23,
                "rotor_blades": 22,
                "stator_vanes": 50,
            }
        )
        self.assertEqual(res["status"], "EVIDENCE-COMPLETE")
        names = {c["name"] for c in res["checks"]}
        self.assertIn("energy_balance", names)
        self.assertIn("tyler_sofrin_modes", names)
        self.assertIn("radiation_emissivity_bounds", names)
        self.assertIn("species_mass_fraction_sum", names)
        self.assertIn("electrochem_voltage_sanity", names)
        self.assertNotIn("reynolds_regime", names)

    def test_surrogate_loads_fluent_two_row_design_table(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            csv_file = Path(td) / "dp_table.csv"
            csv_file.write_text(
                "Name,inlet_v,dp_pa\n"
                ",[m s^-1],[Pa]\n"
                "DP0,1.0,12.5\n"
                "DP1,2.0,48.0\n"
                "DP2,3.0,105.0\n"
                "DP3,4.0,185.0\n",
                encoding="utf-8",
            )
            X, y = load_table(csv_file, ["inlet_v"], "dp_pa")
            self.assertEqual(X.shape, (4, 1))
            self.assertAlmostEqual(float(y[0]), 12.5)

    def test_acoustics_fft_and_tyler_sofrin_modes(self) -> None:
        dt = 1.0 / 1000.0
        t = np.arange(1000) * dt
        sig = 2.0 * np.sin(2.0 * math.pi * 100.0 * t)
        fft_res = compute_fft_spl(sig, dt, window="none")
        self.assertAlmostEqual(fft_res["top_peaks"][0]["freq_hz"], 100.0, places=2)
        self.assertAlmostEqual(fft_res["top_peaks"][0]["amplitude_pa"], 2.0, places=2)

        theta = np.linspace(0.0, 2.0 * math.pi, 72, endpoint=False)
        pc = 5.0 * np.exp(1j * 4 * theta)
        ts_res = decompose_tyler_sofrin_modes(theta, pc, m_min=-10, m_max=10)
        self.assertEqual(ts_res["dominant_modes"][0]["m"], 4)
        self.assertAlmostEqual(ts_res["dominant_modes"][0]["magnitude_pa"], 5.0, places=1)


class TestFluxTypeAsync(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_flux_type_rejected(self) -> None:
        res = await boundary_flux_tool(None, zones=["inlet"], flux_type="bogus_flux")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "invalid_arguments")


if __name__ == "__main__":
    unittest.main()
