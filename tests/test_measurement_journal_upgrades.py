"""Regression tests for Measurement-benchmarked journal-figure P0/P1/P2 upgrades."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.render import figure_composer as fc  # noqa: E402
from omp_platform.render import journal_figure_audit as jfa  # noqa: E402


def _make_circular_npz(path: Path, radius: float = 3.0) -> Path:
    """Create a synthetic circular cross-section .npz with velocity_magnitude."""
    n_r, n_t = 12, 36
    pts = [[0.0, 0.0, 0.0]]
    for ir in range(1, n_r + 1):
        r = radius * ir / n_r
        for it in range(n_t):
            ang = 2.0 * np.pi * it / n_t
            pts.append([r * np.cos(ang), r * np.sin(ang), 0.0])
    pts_arr = np.asarray(pts, dtype=float)
    faces: list[int] = []
    # Center fan
    for it in range(n_t):
        a = 1 + it
        b = 1 + ((it + 1) % n_t)
        faces.extend([3, 0, a, b])
    # Annular quads
    for ir in range(1, n_r):
        ring0 = 1 + (ir - 1) * n_t
        ring1 = 1 + ir * n_t
        for it in range(n_t):
            it_next = (it + 1) % n_t
            faces.extend([4, ring0 + it, ring1 + it, ring1 + it_next, ring0 + it_next])
    r_vals = np.hypot(pts_arr[:, 0], pts_arr[:, 1])
    vmag = 12.0 + 6.0 * (1.0 - (r_vals / radius) ** 2) + 1.5 * (pts_arr[:, 0] / radius)
    np.savez_compressed(
        path,
        vertices=pts_arr,
        connectivity=np.asarray(faces, dtype=np.int64),
        velocity_magnitude=vmag,
    )
    return path


class MeasurementJournalUpgradesTest(unittest.TestCase):
    def test_scheme_matrix_discrete_bottom_cbar_annotations_and_highlight_box(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            npz = _make_circular_npz(td / "sec.npz")
            recipe = {
                "archetype": "scheme_matrix",
                "journal_preset": "elsevier-2col",
                "print_inches": [7.48, 3.20],
                "formats": ["pdf", "eps", "png"],
                "output": "scheme_demo.pdf",
                "captions_out": "captions.md",
                "caption": "Pitot scheme comparison on circular duct cross-section.",
                "layout": {"rows": 1, "cols": 2},
                "style": {
                    "cmap": "viridis",
                    "discrete_levels": 10,
                    "colorbar_location": "bottom",
                    "axis_mode": "framed_minimal",
                    "rasterize_contours": True,
                },
                "callout_connectors": [
                    {"from_panel": 0, "to_panel": 1, "from_xy": [0.95, 0.5], "to_xy": [0.05, 0.5], "ls": "--"}
                ],
                "highlight_boxes": [
                    {"panels": [1], "color": "#D55E00", "ls": "--", "lw": 1.2, "label": "Recommended"}
                ],
                "panels": [
                    {
                        "kind": "visual",
                        "time": "steady",
                        "region": "s1",
                        "title": "Single Path",
                        "title_pos": "bottom",
                        "layers": [
                            {"type": "contour", "data": npz.name, "field": "velocity_magnitude", "unit": "m/s", "bar_label": "Velocity Magnitude (m/s)"},
                            {"type": "isoline", "data": npz.name, "field": "velocity_magnitude", "levels": [14.0, 16.0, 18.0], "clabel": True, "clabel_fmt": "%.0f"},
                            {"type": "annotation", "concentric_rings": {"center": [0.0, 0.0], "radius": 3.0, "n_rings": 3}},
                            {"type": "annotation", "points_numbered": [[-2.0, 0.0], [0.0, 0.0], [2.0, 0.0]], "connect": True},
                        ],
                    },
                    {
                        "kind": "visual",
                        "time": "steady",
                        "region": "s2",
                        "title": "Cross Path",
                        "title_pos": "bottom",
                        "layers": [
                            {"type": "contour", "data": npz.name, "field": "velocity_magnitude", "unit": "m/s", "bar_label": "Velocity Magnitude (m/s)"},
                            {"type": "annotation", "chord": {"center": [0.0, 0.0], "radius": 3.0, "angle_deg": 45.0, "offset_d": 0.5}, "color": "#111111"},
                            {"type": "annotation", "triad": {"origin_axes": [0.08, 0.10], "labels": ["x", "z"]}},
                        ],
                    },
                ],
            }
            rp = td / "recipe.json"
            rp.write_text(json.dumps(recipe), encoding="utf-8")
            out = fc.render(rp)
            self.assertTrue(out.is_file())
            self.assertTrue((td / "scheme_demo.eps").is_file())
            self.assertTrue((td / "captions.md").is_file())
            receipt = json.loads((td / "render-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["receipts"][0]["archetype"], "scheme_matrix")
            self.assertEqual(receipt["receipts"][0]["category"], "C")

            audit = jfa.audit_figure(out, publisher="elsevier", column="2col")
            self.assertEqual(audit["status"], "EVIDENCE-COMPLETE", audit)

    def test_elsevier_audit_catches_angle_zero_typo_max_height_cmyk_and_ga(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            # 1. PDF with Angle (0) typo and height > 240 mm (10 in = 254 mm)
            bad_pdf = td / "bad_height_typo.pdf"
            fig, ax = plt.subplots(figsize=(3.54, 10.0), dpi=300)
            ax.plot([0, 1], [0, 1], lw=1.2)
            ax.set_xlabel("Flow Deviation Angle (0)", fontsize=8)
            ax.set_ylabel("Height (40m)", fontsize=8)
            fig.savefig(bad_pdf)
            plt.close(fig)
            rep = jfa.audit_figure(bad_pdf, publisher="elsevier", column="1col", min_ink_fraction=0.01)
            self.assertEqual(rep["status"], "FAIL")
            self.assertIn("unit_glyph_typo_detected", rep["issues"])
            self.assertIn("pdf_height_exceeds_publisher_max", rep["issues"])
            self.assertIn("si_unit_missing_space", rep["warnings"])

            # 2. CMYK TIFF rejected
            cmyk_tif = td / "bad_cmyk.tiff"
            Image.new("CMYK", (600, 400), (10, 20, 30, 0)).save(cmyk_tif, format="TIFF", compression="tiff_lzw", dpi=(600, 600))
            rep_cmyk = jfa.audit_figure(cmyk_tif, publisher="elsevier", artwork_type="halftone", min_ink_fraction=0.0)
            self.assertIn("raster_cmyk_not_allowed_use_rgb", rep_cmyk["issues"])

            # 3. Graphical Abstract check + TOC preview
            ga_png = td / "ga_ok.png"
            arr = np.full((600, 1500, 3), 255, dtype=np.uint8)
            arr[80:520, 100:750] = (30, 80, 130)
            arr[80:520, 750:1400] = (170, 200, 220)
            Image.fromarray(arr, mode="RGB").save(ga_png, dpi=(300, 300))
            toc_out = td / "ga_toc.png"
            rep_ga = jfa.audit_figure(ga_png, publisher="elsevier", graphical_abstract=True, toc_preview_out=toc_out)
            self.assertEqual(rep_ga["status"], "EVIDENCE-COMPLETE", rep_ga)
            self.assertTrue(toc_out.is_file())
            with Image.open(toc_out) as im_toc:
                self.assertLessEqual(im_toc.width, 500)
                self.assertLessEqual(im_toc.height, 200)

            # 4. Rainbow colormap detector
            rb_png = td / "rainbow.png"
            x = np.linspace(0, 1, 300)
            cmap = plt.get_cmap("jet")
            rb_rgb = (cmap(np.tile(x, (100, 1)))[..., :3] * 255).astype(np.uint8)
            Image.fromarray(rb_rgb, mode="RGB").save(rb_png, dpi=(600, 600))
            rep_rb = jfa.audit_figure(rb_png, dpi_floor=300)
            self.assertIn("rainbow_colormap_suspected", rep_rb["warnings"])

    def test_batch_audit_detects_cross_figure_label_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            for name, lbl, unit_lbl in [("f1.pdf", "(a)", "Velocity (m/s)"), ("f2.pdf", "a)", "Velocity [m/s]")]:
                fig, ax = plt.subplots(figsize=(3.54, 2.50), dpi=300, layout="constrained")
                ax.fill_between([0, 1], [0, 0.2], [0.8, 1.0], color="#0072B2")
                ax.set_xlabel(unit_lbl, fontsize=8)
                ax.text(0.05, 0.9, lbl, transform=ax.transAxes, fontsize=9, weight="bold")
                fig.savefig(td / name)
                plt.close(fig)
            batch_rep = jfa.audit_batch(td, publisher="elsevier", min_ink_fraction=0.05)
            self.assertEqual(batch_rep["figure_count"], 2)
            self.assertIn("batch_panel_label_style_drift", batch_rep["batch_warnings"])
            self.assertIn("batch_unit_bracket_drift", batch_rep["batch_warnings"])


if __name__ == "__main__":
    unittest.main()
