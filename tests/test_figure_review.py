"""Check real rendering and evidence handling across plot types."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np


class DiagnosticEvidence(unittest.TestCase):
    def test_all_rows_preserved_and_missing_values_are_not_zero(self):
        from omp_platform.viz.solve_figures import _diagnostic_rows

        spec = {"execution": {"stages": [{"residual_targets": {"u": 1.e-4}}]}}
        obs = {"stages": [{"last": {"values": {"u": 0.}}}]}
        checks = [dict(metric=f"test-{n}", observed=0., tolerance=.5, verdict="EVIDENCE-COMPLETE")
                  for n in range(8)]
        checks[-1].update(observed=1., verdict="FAIL")
        audit = {"regions": {"solid": {"volume_average_k": 290.}}, "matrix": checks}
        rows = _diagnostic_rows(spec, obs, audit)
        self.assertEqual(rows[0], [("u", 0.)])
        self.assertEqual(rows[1], [("solid", 290.)])
        self.assertEqual(len(rows[2]), 8)
        self.assertEqual(rows[-1][-1], ("test-7", 2.))
        for field, val in (("observed", None), ("tolerance", 0.), ("observed", np.inf),
                           ("tolerance", np.nan), ("observed", False), ("verdict", "UNKNOWN")):
            with self.subTest(field=field, value=val), self.assertRaises(ValueError):
                _diagnostic_rows(spec, obs, dict(audit, matrix=[{**checks[0], field: val}]))
        with self.assertRaises(ValueError):
            _diagnostic_rows(spec, {}, audit)
        with self.assertRaises(ValueError):
            _diagnostic_rows(spec, obs, dict(audit, regions={}))
        del checks[0]["observed"]
        with self.assertRaises(ValueError):
            _diagnostic_rows(spec, obs, audit)


@unittest.skipUnless(importlib.util.find_spec("matplotlib") and importlib.util.find_spec("pyvista"),
                     "requires figures extra")
class PrintReview(unittest.TestCase):
    def test_detail_resamples_only_supported_triangles_without_changing_field(self):
        from matplotlib.figure import Figure
        from omp_platform.viz.field_display import plane_fields

        square = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
        fields, _ = plane_fields([([square, square + [1.1, 0]], [2., 7.])], {}, 'm')
        field = fields[0]
        full = field.samples.copy()
        record = {}
        plot = field.draw(Figure().subplots(), 'viridis', 2, 7,
                          window=(.95, 1.15, .4, .6), detail_record=record)
        values = plot.get_array()
        self.assertTrue(values.mask[:, values.shape[1] // 2].all())
        self.assertEqual(record['display_range'], [2., 7.])
        np.testing.assert_array_equal(full, field.samples)
        with self.assertRaises(ValueError):
            field.draw(Figure().subplots(), 'viridis', 2, 7, window=(2., 1., 0., 1.))

    def test_smooth_wall_silhouette_and_overlapping_side_titles(self):
        import pyvista as pv
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from omp_platform.viz.solve_figures import _outline
        from omp_platform.viz import check_text_bbox_collisions, collect_text_bboxes

        sphere = pv.Sphere().cast_to_unstructured_grid()
        silhouette = _outline(sphere, [0, 0])
        self.assertGreater(np.ptp(silhouette[..., 1]), .95)
        self.assertGreater(np.ptp(silhouette[..., 2]), .95)
        fig = Figure(figsize=(2.5, 2))
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        ax.set_title("First long title", loc="left")
        ax.set_title("Second long title", loc="right")
        boxes, size = collect_text_bboxes(fig)
        qc = check_text_bbox_collisions(boxes, canvas_size=size)
        self.assertTrue(any("title" in pair["a"] and "title" in pair["b"] for pair in qc["collisions"]))

    def test_archived_comparisons_require_visible_pixels_and_correct_version(self):
        from PIL import Image, ImageDraw
        from demo.run_pyfluent_demos import _audit_aero_figures

        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            png = folder / "coupled" / "plot.png"
            png.parent.mkdir()
            image = Image.new("RGBA", (400, 200), "white")
            draw = ImageDraw.Draw(image)
            draw.line((20, 10, 380, 190), fill="black", width=5)
            image.save(png, dpi=(600, 600))
            doc = folder / "README.md"
            doc.write_text("![plot](coupled/plot.png)")
            key = "coupled/plot.png"
            self.assertIn(key, _audit_aero_figures(folder)["assets_verified"])
            image.save(png, dpi=(600, 72))
            with self.assertRaisesRegex(RuntimeError, "print resolution"):
                _audit_aero_figures(folder)
            image.putalpha(0)
            image.save(png, dpi=(600, 600))
            with self.assertRaisesRegex(RuntimeError, "pixel QC"):
                _audit_aero_figures(folder)
            digest = hashlib.sha256(png.read_bytes()).hexdigest()
            (folder / "coupled-verification.json").write_text(
                json.dumps({"solve": {"assets_sha256": {"plot.png": digest}}}))
            image.putalpha(255)
            image.save(png, dpi=(600, 600))
            with self.assertRaisesRegex(RuntimeError, "changed asset"):
                _audit_aero_figures(folder)
            doc.write_text("")
            with self.assertRaisesRegex(RuntimeError, "links differ"):
                _audit_aero_figures(folder)
