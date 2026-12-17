"""Unit tests for Figure Suite v2.0 refactoring: theme inheritance, idempotent captions, triad_3d, polar_edge_arrow."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.render._figkit.annotations import draw_annotation_layer  # noqa: E402
from omp_platform.render._figkit.pitot import PITOT_SCHEMES, sample_points_for_scheme  # noqa: E402
from omp_platform.render._figkit.presets import export_captions_md  # noqa: E402
from omp_platform.render._figkit.theme import apply_theme_to_recipe, load_theme  # noqa: E402


class TestFigkitV2Refactor(unittest.TestCase):
    def test_idempotent_captions_md_deduplicates_and_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cap_md = Path(tmp) / "captions.md"
            export_captions_md(cap_md, stem="fig01_mesh", caption="First draft.", panels=[], journal_preset="elsevier-1.5col")
            export_captions_md(cap_md, stem="fig02_flow", caption="Flow field.", panels=[], journal_preset="elsevier-2col")
            export_captions_md(cap_md, stem="fig01_mesh", caption="Updated draft.", panels=[], journal_preset="elsevier-1.5col")
            text = cap_md.read_text(encoding="utf-8")
            self.assertEqual(text.count("- **fig01_mesh**"), 1)
            self.assertEqual(text.count("- **fig02_flow**"), 1)
            self.assertIn("Updated draft.", text)
            self.assertNotIn("First draft.", text)

    def test_theme_inheritance_and_override(self) -> None:
        base_recipe = {
            "theme": "measurement-elsevier",
            "column_hint": "2col",
            "style": {"discrete_levels": 12},
            "panels": [],
        }
        resolved = apply_theme_to_recipe(base_recipe)
        self.assertEqual(resolved["journal_preset"], "elsevier-2col")
        self.assertEqual(resolved["style"]["colorbar_extend"], "neither")
        self.assertEqual(resolved["style"]["cmap"], "viridis")
        self.assertEqual(resolved["style"]["discrete_levels"], 12)

        cn = apply_theme_to_recipe({"column_hint": "2col", "style": {}}, theme_spec="thesis-cn")
        self.assertEqual(cn["journal_preset"], "thesis-cn")
        self.assertEqual(cn["formats"], ["pdf", "png"])
        cn_theme = load_theme("thesis-cn")
        self.assertEqual(cn_theme["style"]["colorbar_label_fontsize"], 8.5)
        self.assertEqual(cn_theme["colors"]["isoline"], "#1F2937")

    def test_pitot_schemes_share_one_table_and_sampling_rule(self) -> None:
        self.assertEqual(
            [key for _, key, _, _ in PITOT_SCHEMES],
            ["r0", "r90", "r180", "r270", "p0", "p90", "c8", "c16"],
        )
        counts = {
            key: len(sample_points_for_scheme(0.0, 0.0, 1.0, spec))
            for _, key, spec, _ in PITOT_SCHEMES
        }
        self.assertEqual(counts, {"r0": 4, "r90": 4, "r180": 4, "r270": 4, "p0": 8, "p90": 8, "c8": 8, "c16": 16})
        # The primary 8-point scheme is one full diameter: 4 equal-area radii, mirrored.
        primary = sample_points_for_scheme(0.0, 0.0, 1.0, PITOT_SCHEMES[4][2])
        self.assertEqual(len(primary), 8)
        self.assertTrue(all(p[1] == 0.0 for p in primary))
        self.assertEqual(len({round(abs(p[0]), 4) for p in primary}), 4)
        xs = sorted(round(p[0], 4) for p in primary)
        self.assertEqual(xs, [-x for x in reversed(xs)])

    def test_triad_3d_aspect_compensation_and_polar_edge_arrow(self) -> None:
        fig, ax = plt.subplots(figsize=(2.0, 5.0))  # tall 1:2.5 portrait axes
        ax.set_xlim(-4.0, 4.0)
        ax.set_ylim(-4.0, 4.0)
        draw_annotation_layer(
            ax,
            {"triad_3d": {"azimuth_deg": 62.0, "elevation_deg": 14.0, "origin_axes": [0.25, 0.35], "arm_inches": 0.22, "labels": ["X", "Y", "Z"]}},
            check_linewidth=lambda raw, default: float(raw or default),
        )
        draw_annotation_layer(
            ax,
            {"polar_edge_arrow": {"center": [0.0, 0.0], "radius": 3.0, "angle_deg": 0.0, "label": "Inlet"}},
            check_linewidth=lambda raw, default: float(raw or default),
        )
        texts = [t.get_text() for t in ax.texts]
        for expected in ("X", "Y", "Z", "Inlet"):
            self.assertIn(expected, texts)
        plt.close(fig)


if __name__ == "__main__":
    unittest.main()
