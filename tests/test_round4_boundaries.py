"""Round-4 boundary regression tests for STEP unit detection/atomic clean and viz audit NaN/invalid boxes."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.viz import check_image_content, check_text_bbox_collisions


class TestRound4Boundaries(unittest.TestCase):
    def test_step_multiline_unit_and_atomic_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "multiline.step"
            src.write_text(
                "ISO-10303-21;\n"
                "DATA;\n"
                "#10 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,\n"
                ".METRE.) );\n"
                "#20 = PRODUCT('测试','测试','',(#1));\n"
                "ENDSEC;\n",
                encoding="utf-8",
            )
            audit = audit_step_file(src)
            self.assertEqual(audit["length_unit"], "mm")
            self.assertEqual(audit["verdict"], "FAIL")

            dst = root / "cleaned.step"
            res = clean_step_non_ascii(src, dst)
            self.assertTrue(dst.is_file())
            self.assertGreater(res["replaced_bytes"], 0)
            self.assertEqual(audit_step_file(dst)["verdict"], "EVIDENCE-COMPLETE")
            # No leftover temp files
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_viz_audit_rejects_non_finite_pixels_and_invalid_bboxes(self) -> None:
        img = np.zeros((16, 16, 3), dtype=np.float32)
        img[0, 0, 0] = np.nan
        res_img = check_image_content(img)
        self.assertEqual(res_img["verdict"], "FAIL")
        self.assertEqual(res_img["reason"], "non_finite_pixels")

        res_box = check_text_bbox_collisions(
            [
                {"label": "nan_box", "x0": float("nan"), "y0": 0.0, "x1": 10.0, "y1": 10.0},
                {"label": "inverted", "x0": 20.0, "y0": 5.0, "x1": 10.0, "y1": 15.0},
            ]
        )
        self.assertEqual(res_box["verdict"], "FAIL")
        self.assertEqual(res_box["invalid_count"], 2)


if __name__ == "__main__":
    unittest.main()
