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
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from _figkit.annotations import draw_annotation_layer  # noqa: E402
from _figkit.presets import export_captions_md  # noqa: E402
from _figkit.theme import apply_theme_to_recipe, load_theme  # noqa: E402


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
        self.assertEqual(load_theme("thesis-cn")["typography"]["min_font_pt"], 6.5)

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
