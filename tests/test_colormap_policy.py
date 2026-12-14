"""Colormap policy: one banned set, one sanitizer that reaches every recipe slot."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from omp_platform.colormap_policy import (  # noqa: E402
    BANNED_CMAPS,
    cmap_base_name,
    is_banned,
    reject_banned_cmap,
    replacement_for,
    sanitize_cmap_fields,
)


class ColormapPolicyTest(unittest.TestCase):
    def test_banned_family_includes_turbo_fluent_and_reversed_forms(self):
        for name in ("jet", "turbo", "fluent", "fluent_rainbow", "rainbow_r", "fluent_rainbow_r", "gist_rainbow[0.1:0.9]"):
            self.assertTrue(is_banned(name), name)
        for name in ("viridis", "cividis", "plasma[0.05:0.84]", "RdBu_r", "coolwarm"):
            self.assertFalse(is_banned(name), name)
        self.assertEqual(cmap_base_name("plasma[0.05:0.84]"), "plasma")
        self.assertEqual(cmap_base_name("fluent_rainbow_r"), "fluent_rainbow")

    def test_reject_raises_for_banned_and_passes_others(self):
        with self.assertRaises(ValueError):
            reject_banned_cmap("turbo")
        reject_banned_cmap("viridis")

    def test_sanitizer_reaches_layer_style_scene_and_colorbar_slots(self):
        """Regression: a sanitizer pinned to panel["cmap"] never fired on real recipes."""
        spec = {
            "style": {"cmap": "rainbow"},
            "panels": [
                {
                    "kind": "visual",
                    "cmap": "jet",
                    "layers": [{"type": "contour", "cmap": "jet"}, {"type": "layers_child", "options": {"cmap": "turbo"}}],
                    "colorbars": [{"cmap": "hsv"}],
                },
                {"kind": "3d", "scenes": [{"scene": {"cmap": "fluent_rainbow"}}]},
            ],
        }
        log: list[str] = []
        sanitize_cmap_fields(spec, log=log)

        self.assertEqual(spec["style"]["cmap"], "viridis")
        self.assertEqual(spec["panels"][0]["cmap"], "viridis")
        self.assertEqual(spec["panels"][0]["layers"][0]["cmap"], "viridis")
        self.assertEqual(spec["panels"][0]["layers"][1]["options"]["cmap"], "viridis")
        self.assertEqual(spec["panels"][0]["colorbars"][0]["cmap"], "viridis")
        self.assertEqual(spec["panels"][1]["scenes"][0]["scene"]["cmap"], "viridis")
        self.assertEqual(len(log), 6)
        joined = " | ".join(log)
        self.assertIn("panels[0].layers[0].cmap", joined)
        self.assertIn("panels[1].scenes[0].scene.cmap", joined)

    def test_zero_centred_layers_get_a_signed_replacement(self):
        spec = {"panels": [{"layers": [{"cmap": "jet", "center_zero": True}]}]}
        sanitize_cmap_fields(spec)
        self.assertEqual(spec["panels"][0]["layers"][0]["cmap"], "RdBu_r")

    def test_all_three_modules_share_one_set(self):
        """The composer, the critic and the offline pipeline must not drift apart."""
        sys.path.insert(0, str(ROOT / "scripts"))
        import _viz_common
        from omp_platform import vision_critic

        self.assertIs(_viz_common.BANNED_CMAPS, BANNED_CMAPS)
        self.assertIs(_viz_common.reject_banned_cmap, reject_banned_cmap)
        self.assertIs(vision_critic.is_banned, is_banned)
        self.assertIs(vision_critic.replacement_for, replacement_for)


if __name__ == "__main__":
    unittest.main()
