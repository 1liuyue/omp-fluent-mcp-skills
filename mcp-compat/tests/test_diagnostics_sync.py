"""Synchronous parser tests for MCP diagnostics (safe inside Windows sandbox)."""
from __future__ import annotations

import unittest

from pyfluent_mcp_compat.diagnostics import parse_solver_output


class DiagnosticsParserTest(unittest.TestCase):
    def test_parses_dynamic_2d_sst_and_energy_columns(self):
        text = """
  iter  continuity  x-velocity  y-velocity      energy           k       omega     time/iter
     1  1.0000e+00  4.2000e-02  3.1000e-02  8.5000e-04  2.1000e-01  5.3000e-01  0:00:05   99
     2  2.5000e-01  1.1000e-02  8.2000e-03  1.2000e-04  9.4000e-02  1.4000e-01  0:00:04   98
"""
        diag = parse_solver_output(text)
        self.assertEqual(diag["last_iteration"], 2)
        self.assertEqual(
            diag["residual_fields"],
            ["continuity", "x-velocity", "y-velocity", "energy", "k", "omega"],
        )
        self.assertAlmostEqual(diag["last_residuals"]["omega"], 0.14)
        self.assertEqual(diag["signatures"], [])
        self.assertEqual(diag["headline"], "")

    def test_extracts_multiple_signatures_and_prioritizes_headline(self):
        text = """
reversed flow in 18 faces on pressure-outlet outlet_top.
turbulent viscosity limited to viscosity ratio of 1.000000e+05 in 42 cells
Divergence detected in AMG solver: pressure correction
"""
        diag = parse_solver_output(text)
        codes = {s["code"] for s in diag["signatures"]}
        self.assertEqual(codes, {"reversed_flow", "turbulence_clipping", "divergence_amg"})
        self.assertTrue(diag["headline"].startswith("diag=divergence_amg"))
        rev = next(s for s in diag["signatures"] if s["code"] == "reversed_flow")
        self.assertEqual(rev["max_faces"], 18)
        self.assertIn("pressure-outlet outlet_top", rev["entities"])

    def test_detects_v242_d1_pm_boundaries_and_license_error(self):
        d1_text = "Error: eval: unbound variable\nError Object: pm/boundaries\n"
        diag_d1 = parse_solver_output(d1_text)
        self.assertEqual(diag_d1["signatures"][0]["code"], "v242_d1_pm_boundaries")
        self.assertIn("v242_d1_pm_boundaries", diag_d1["headline"])

        lic_text = "ANSYS LICENSE MANAGER ERROR: Failover feature 'cfd_base' is not available."
        diag_lic = parse_solver_output(lic_text)
        self.assertEqual(diag_lic["signatures"][0]["code"], "license_checkout_failed")
        self.assertIn("license_checkout_failed", diag_lic["headline"])

    def test_parses_fluent_mesh_quality_and_topology_warnings(self):
        mesh_text = """
Checking mesh...
Minimum Orthogonal Quality = 4.2000e-03
Maximum Aspect Ratio = 48.5
Maximum Skewness = 0.97
Warning: left-handed faces detected on wall_rim.
Mesh check failed.
"""
        diag = parse_solver_output(mesh_text)
        self.assertAlmostEqual(diag["mesh_quality_summary"]["orthogonal_quality_min"], 0.0042)
        self.assertAlmostEqual(diag["mesh_quality_summary"]["aspect_ratio_max"], 48.5)
        self.assertAlmostEqual(diag["mesh_quality_summary"]["skewness_max"], 0.97)
        codes = {s["code"] for s in diag["signatures"]}
        self.assertEqual(codes, {"low_orthogonal_quality", "high_skewness", "invalid_mesh_topology"})
        self.assertTrue(diag["headline"].startswith("diag=invalid_mesh_topology"))

    def test_parses_meshing_boi_labels_task_fail_and_stair_stepping(self):
        boi_err = (
            'Error: Failed to update task "Create Local Refinement Regions" '
            'as value(s) for below argument(s) are not provided: Labels\n'
            'Stair-stepping of all boundary layers occurred at 3 locations \n'
        )
        diag_boi = parse_solver_output(boi_err)
        codes_boi = {s["code"] for s in diag_boi["signatures"]}
        self.assertEqual(codes_boi, {"meshing_boi_missing_labels", "boundary_layer_stair_stepping"})
        self.assertEqual(diag_boi["mesh_quality_summary"]["stair_step_locations"], 3.0)
        self.assertTrue(diag_boi["headline"].startswith("diag=meshing_boi_missing_labels"))

        generic_err = 'Error: Failed to update task "Generate the Volume Mesh"\n'
        diag_gen = parse_solver_output(generic_err)
        self.assertEqual([s["code"] for s in diag_gen["signatures"]], ["meshing_task_failed"])
        self.assertEqual(diag_gen["signatures"][0]["entities"], ["Generate the Volume Mesh"])


if __name__ == "__main__":
    unittest.main()
