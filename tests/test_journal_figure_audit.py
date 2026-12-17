from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))
from omp_platform.render import figure_composer  # noqa: E402
from omp_platform.render import journal_figure_audit  # noqa: E402


class JournalFigureAuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_audit_passes_valid_elsevier_pdf_and_rgb_lzw_tiff(self):
        csv_path = self.base / "prof.csv"
        csv_path.write_text("x,y1,y2\n0,1.0,2.0\n1,2.5,1.5\n2,3.0,2.2\n", encoding="utf-8")
        recipe = self.base / "demo.json"
        recipe.write_text(json.dumps({
            "output_model": "drawn",
            "category": "B",
            "journal_preset": "elsevier-2col",
            "print_inches": [7.48, 3.2],
            "dpi": 600,
            "formats": ["pdf", "tiff"],
            "panels": [{
                "kind": "curve",
                "region": "line1",
                "time": 0,
                "redundant_encoding": True,
                "xlabel": "x [m]",
                "ylabel": "Velocity [m/s]",
                "series": [
                    {"type": "xy", "data": csv_path.name, "x_col": "x", "y_col": "y1", "label": "Case A"},
                    {"type": "xy", "data": csv_path.name, "x_col": "x", "y_col": "y2", "label": "Case B"},
                ],
            }],
            "output": "demo.pdf",
        }), encoding="utf-8")

        out_dir = self.base / "out"
        figure_composer.render(recipe, out_dir=out_dir)

        preview_png = out_dir / "acc_preview.png"
        crops_dir = out_dir / "crops"
        pdf_rep = journal_figure_audit.audit_figure(
            out_dir / "demo.pdf",
            publisher="elsevier",
            column="2col",
            min_ink_fraction=0.04,
            preview_out=preview_png,
            crops_dir=crops_dir,
            crop_grid=(1, 2),
        )
        self.assertEqual(pdf_rep["status"], "EVIDENCE-COMPLETE", pdf_rep)
        self.assertEqual(pdf_rep["pdf_audit"]["type3_fonts"], [])
        self.assertGreaterEqual(pdf_rep["pdf_audit"]["min_font_pt"], 6.0)
        self.assertLessEqual(pdf_rep["pdf_audit"]["file_size_mb"], 5.0)
        self.assertGreaterEqual(pdf_rep["pdf_audit"]["min_linewidth_pt"], 0.5)
        self.assertEqual(pdf_rep["pdf_audit"]["text_overlaps"], [])
        self.assertGreater(pdf_rep["accessibility_audit"]["grayscale_dynamic_range"], 0.15)
        self.assertTrue(preview_png.is_file())
        self.assertEqual(len(pdf_rep["detail_crops"]), 2)
        for crop_path in pdf_rep["detail_crops"]:
            self.assertTrue(Path(crop_path).is_file())
        with Image.open(preview_png) as prev:
            self.assertGreater(prev.width, prev.height * 2)

        tiff_rep = journal_figure_audit.audit_figure(
            out_dir / "demo.tiff",
            print_inches=(7.48, 3.2),
            dpi_floor=600.0,
            min_ink_fraction=0.04,
        )
        self.assertEqual(tiff_rep["status"], "EVIDENCE-COMPLETE", tiff_rep)
        self.assertEqual(tiff_rep["raster_audit"]["mode"], "RGB")
        self.assertEqual(tiff_rep["raster_audit"]["compression"], "tiff_lzw")

    def test_audit_rejects_rgba_tiff_and_low_dpi_png(self):
        rgba_tiff = self.base / "alpha.tiff"
        Image.new("RGBA", (600, 300), (20, 60, 120, 255)).save(
            rgba_tiff, format="TIFF", compression="tiff_lzw", dpi=(600, 600)
        )
        rep_tiff = journal_figure_audit.audit_figure(rgba_tiff, print_inches=(1.0, 0.5), dpi_floor=600.0)
        self.assertEqual(rep_tiff["status"], "FAIL")
        self.assertIn("tiff_has_alpha_channel", rep_tiff["issues"])

        low_png = self.base / "low.png"
        Image.new("RGB", (300, 150), (30, 80, 140)).save(low_png, format="PNG")
        rep_png = journal_figure_audit.audit_figure(low_png, print_inches=(2.0, 1.0), dpi_floor=600.0)
        self.assertEqual(rep_png["status"], "FAIL")
        self.assertIn("raster_dpi_below_floor", rep_png["issues"])

        # Neutral white/gray background must remain neutral under CVD simulation
        white_patch = np.full((8, 8, 3), 255, dtype=np.uint8)
        for mode in ("deuteranopia", "protanopia"):
            sim = journal_figure_audit.simulate_cvd(white_patch, mode)
            self.assertTrue(np.all(sim >= 253), f"{mode} shifted white background to {sim[0, 0]}")

    def test_audit_flags_hairline_below_0_5pt(self):
        import matplotlib.pyplot as plt

        thin_pdf = self.base / "hairline.pdf"
        fig, ax = plt.subplots(figsize=(3.5, 2.5))
        ax.plot([0, 1], [0, 1], linewidth=0.25)
        ax.set_xlabel("x")
        ax.set_ylabel("y")
        fig.savefig(thin_pdf, format="pdf")
        plt.close(fig)

        rep = journal_figure_audit.audit_figure(thin_pdf, publisher="elsevier", column="1col")
        self.assertIn("pdf_hairline_below_0_5pt", rep["issues"])
        self.assertEqual(rep["status"], "FAIL")
        self.assertGreater(rep["pdf_audit"]["hairline_count"], 0)

    def test_audit_flags_sparse_excessive_whitespace_canvas(self):
        sparse_png = self.base / "sparse.png"
        arr = np.full((300, 300, 3), 255, dtype=np.uint8)
        arr[110:190, 110:190] = (10, 60, 140)  # ~7.1% ink < default 10% floor
        Image.fromarray(arr, mode="RGB").save(sparse_png, format="PNG")
        rep = journal_figure_audit.audit_figure(sparse_png, print_inches=(1.0, 1.0), dpi_floor=300.0)
        self.assertIn("excessive_whitespace_sparse_canvas", rep["issues"])
        self.assertEqual(rep["status"], "FAIL")
        self.assertLess(rep["accessibility_audit"]["non_white_fraction"], 0.10)


if __name__ == "__main__":
    unittest.main()
