"""Unit tests for Phase A (600 DPI journal presets + mesh inset) and Phase B (y+ planner + ASME GCI)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from mesh_gci_toolkit import compute_gci, plan_boundary_layer
from mesh_inset_figure import check_colormap_policy, render_mesh_with_inset

PLOT_RUNNER = ROOT / "packages" / "omp-fluent-mcp" / "src" / "pyfluent_mcp_compat" / "_workers" / "plot_runner.py"


class PublicationPresetAndInsetTest(unittest.TestCase):
    def test_plot_runner_journal_preset_600_dpi(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            png = td_path / "pub.png"
            pdf = td_path / "pub.pdf"
            req = {
                "mode": "series",
                "journal_preset": "elsevier-1.5col",
                "title": "Publication Preset Test",
                "series": [
                    {"kind": "line", "x": [0.0, 1.0, 2.0], "y": [10.0, 12.0, 11.5], "label": "Sim", "source": "synthetic"}
                ],
                "axes": {"x": {"label": "x", "units": "m"}, "y": {"label": "u", "units": "m/s"}},
                "files": {"png": str(png), "pdf": str(pdf)},
            }
            proc = subprocess.run(
                [sys.executable, str(PLOT_RUNNER)],
                input=json.dumps(req),
                text=True,
                capture_output=True,
                check=True,
            )
            marker = "@@OMP_MCP_RESULT@@"
            receipt = json.loads(next(l[len(marker):] for l in proc.stdout.splitlines() if l.startswith(marker)))
            self.assertEqual(receipt["dpi"], 600)
            self.assertEqual(receipt["journal_preset"], "elsevier-1.5col")
            self.assertGreaterEqual(receipt["effective_dpi_x"], 599.0)
            self.assertTrue(png.is_file() and pdf.is_file())

    def test_colormap_policy_and_synthetic_mesh_inset(self):
        self.assertTrue(check_colormap_policy("jet"))
        self.assertTrue(check_colormap_policy("rainbow_r"))
        self.assertEqual(check_colormap_policy("cividis"), [])
        self.assertEqual(check_colormap_policy("coolwarm"), [])

        polys = [
            np.array([[i, j], [i + 1, j], [i + 1, j + 1], [i, j + 1]], dtype=float)
            for i in range(4)
            for j in range(4)
        ]
        with tempfile.TemporaryDirectory() as td:
            rec = render_mesh_with_inset(
                polys, out_dir=Path(td), stem="unit-mesh", title="Unit Mesh Inset", preset="elsevier-1col", dpi=600
            )
            self.assertGreaterEqual(rec["effective_dpi_x"], 599.0)
            self.assertEqual(rec["polygon_count"], 16)
            self.assertTrue((Path(td) / "manifest.json").is_file())
            self.assertTrue((Path(td) / "render-receipt.json").is_file())
            with self.assertRaisesRegex(ValueError, "banned for publication figures"):
                render_mesh_with_inset(
                    polys, out_dir=Path(td), stem="banned-jet", title="Banned", cmap="jet",
                )
            self.assertFalse((Path(td) / "banned-jet.png").exists())


class MeshGciToolkitTest(unittest.TestCase):
    def test_asme_vv20_celik_2008_benchmark(self):
        # Celik et al. (2008) Table 1 canonical 2D benchmark:
        # N1=18000, N2=8000, N3=4500 -> r21=1.5, r32=1.3333; phi=(6.063, 5.972, 5.863)
        res = compute_gci(phi=(6.063, 5.972, 5.863), n_cells=(18000, 8000, 4500), dim=2)
        self.assertEqual(res["convergence_type"], "monotonic_convergence")
        self.assertEqual(res["status"], "PASS")
        self.assertAlmostEqual(res["r21"], 1.5, places=4)
        self.assertAlmostEqual(res["r32"], 4.0 / 3.0, places=4)
        self.assertAlmostEqual(res["observed_order_p"], 1.53, delta=0.05)
        self.assertAlmostEqual(res["gci_fine_21_pct"], 2.17, delta=0.10)

    def test_oscillatory_divergent_and_small_refinement_ratio(self):
        osc = compute_gci(phi=(10.0, 10.2, 9.7), h=(1.0, 1.5, 2.25), dim=3)
        self.assertEqual(osc["convergence_type"], "oscillatory_convergence")
        div = compute_gci(phi=(10.0, 11.0, 11.5), h=(1.0, 1.5, 2.25), dim=3)
        self.assertEqual(div["convergence_type"], "divergent")
        self.assertEqual(div["status"], "FAIL")
        small_r = compute_gci(phi=(10.0, 10.1, 10.3), h=(1.0, 1.1, 1.25), dim=3)
        self.assertTrue(any("< 1.3" in w for w in small_r["warnings"]))

    def test_plan_boundary_layer_stack_parameters(self):
        res = plan_boundary_layer(
            velocity_m_s=14.35,
            density_kg_m3=1.16,
            viscosity_pa_s=1.72e-5,
            length_m=7.8,
            target_yplus=100.0,
            growth_rate=1.2,
            n_layers=10,
            observed_ystar_range=(89.97, 4483.73),
        )
        self.assertGreater(res["reynolds_number"], 1e6)
        self.assertGreater(res["first_cell_height_mm"], 0.1)
        self.assertEqual(res["warnings"], [])
        self.assertIsNotNone(res["observed_ystar_guidance"]["scale_factor_for_max_to_target"])


if __name__ == "__main__":
    unittest.main()
