"""Vision critic owns autofix policy; the pipeline only applies its declarative plan."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (str(SRC), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from PIL import Image, ImageDraw  # noqa: E402

from omp_platform import figure_pipeline as fp  # noqa: E402
from omp_platform import vision_critic  # noqa: E402


class VisionAutofixPlanTests(unittest.TestCase):
    def test_critic_emits_dpi_layout_and_pdf_patch_ops(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            png = Path(directory) / "low_dpi.png"
            image = Image.new("RGB", (120, 80), "white")
            ImageDraw.Draw(image).rectangle((10, 10, 69, 15), fill="black")
            image.save(png, dpi=(72, 72))
            report = vision_critic.critique_figure(
                image_path=png,
                pdf_size_bytes=vision_critic.PDF_SIZE_LIMIT_BYTES + 1,
            )
            ops = {(op["path"], op["value"]) for op in report["patch_ops"]}
            self.assertEqual(report["verdict"], "revise")
            self.assertIn(("dpi", vision_critic.AUTOFIX_DPI), ops)
            self.assertIn(("layout.wspace", vision_critic.SPARSE_LAYOUT_VALUE), ops)
            self.assertIn(("layout.hspace", vision_critic.SPARSE_LAYOUT_VALUE), ops)
            self.assertIn(("style.rasterize_contours", True), ops)

            spec = {"dpi": 300, "panels": []}
            changed = fp._vision_autofix(spec, report, round_index=0, log=[])
            self.assertTrue(changed)
            self.assertEqual(spec["dpi"], 600)
            self.assertEqual(spec["layout"]["wspace"], 0.02)
            self.assertEqual(spec["layout"]["hspace"], 0.02)
            self.assertIs(spec["style"]["rasterize_contours"], True)

    def test_pipeline_does_not_branch_on_finding_codes_without_patch_ops(self) -> None:
        spec = {"dpi": 300}
        vision = {
            "verdict": "revise",
            "findings": [{"code": "image.low-dpi", "severity": "major"}],
            "patch_ops": [],
        }
        self.assertFalse(fp._vision_autofix(spec, vision, round_index=0, log=[]))
        self.assertEqual(spec, {"dpi": 300})

    def test_critic_never_downgrades_high_dpi_or_loosens_tight_layout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            png = Path(directory) / "small_high_dpi.png"
            image = Image.new("RGB", (120, 80), "white")
            ImageDraw.Draw(image).rectangle((10, 10, 69, 15), fill="black")
            image.save(png, dpi=(72, 72))
            recipe = {"dpi": 900, "layout": {"wspace": 0.01, "hspace": 0.01}}
            report = vision_critic.critique_figure(image_path=png, recipe=recipe)
            ops = {op["path"]: op["value"] for op in report["patch_ops"]}
            self.assertNotIn("dpi", ops)
            self.assertNotIn("layout.wspace", ops)
            self.assertNotIn("layout.hspace", ops)

    def test_critic_checks_pdf_size_without_png(self) -> None:
        report = vision_critic.critique_figure(
            image_path=None,
            pdf_size_bytes=vision_critic.PDF_SIZE_LIMIT_BYTES + 1024,
        )
        self.assertEqual(report["verdict"], "revise")
        self.assertIn(
            {"path": "style.rasterize_contours", "value": True},
            report["patch_ops"],
        )


if __name__ == "__main__":
    unittest.main()
