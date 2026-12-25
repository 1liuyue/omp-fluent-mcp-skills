"""Exercise final-sized publication exports without a Fluent process or a license."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from omp_platform.store import RunStore
from omp_platform.viz import audit_figure_manifest, check_colorbar_ticks, nice_colorbar_bounds
from omp_platform.viz.renderer import prepare_figure_recipe


class TestPrintContracts(unittest.TestCase):
    def test_constant_and_microscale_fields_keep_real_labels(self):
        for bounds in [(0, 0), (300, 300), (-2e-14, 3e-14), (-0.3, .6)]:
            with self.subTest(bounds=bounds):
                lo, hi, ticks, labels = nice_colorbar_bounds(*bounds)
                self.assertLess(lo, hi)
                self.assertEqual(len(labels), len(set(labels)))
                self.assertEqual(check_colorbar_ticks(ticks, labels, true_range=bounds)['verdict'],
                                 'EVIDENCE-COMPLETE')
        self.assertEqual(check_colorbar_ticks([1, 2, 3], ['1', '1', '3'])['verdict'], 'FAIL')

    def test_incomplete_data_does_not_produce_an_apparently_valid_range(self):
        for bad in ([], [1, float('nan')], [float('inf')]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prepare_figure_recipe(figure_id='coverage', panel_data=[[1., 2.], bad])


@unittest.skipUnless(all(importlib.util.find_spec(n) for n in ('matplotlib', 'pyvista')), 'requires figures extra')
class TestFieldDisplay(unittest.TestCase):
    @staticmethod
    def square(x, y):
        return np.array([[x, y], [x+1, y], [x+1, y+1], [x, y+1]], dtype=float)

    def test_interpolates_scalars_without_moving_the_raw_range_or_reweighting_diagonals(self):
        from omp_platform.viz.field_display import plane_fields

        left, right = self.square(0, 0), self.square(1, 0)
        values = np.array([-1., 3.])
        original = values.copy()
        split = [left[[0, 1, 2]], left[[0, 2, 3]], right]
        fields, receipt = plane_fields([([left, right], values), (split, [-1., -1., 3.])], {}, 'm')
        self.assertTrue(receipt['display_only'])
        self.assertEqual(receipt['panels'][0]['raw_range'], [-1., 3.])
        sigmas = [p['gaussian_sigma'] for p in receipt['panels']]
        self.assertGreater(sigmas[0], 0)
        self.assertEqual(sigmas[0], sigmas[1])
        np.testing.assert_array_equal(values, original)
        np.testing.assert_allclose(fields[0].samples, fields[1].samples, atol=1e-12)
        profile = fields[0].samples[len(fields[0].samples)//2]
        self.assertGreater(len(np.unique(profile)), 256)
        self.assertLess(np.max(np.abs(np.diff(profile))), .02)
        self.assertGreaterEqual(profile.min(), -1)
        self.assertLessEqual(profile.max(), 3)
        raw, raw_receipt = plane_fields([([left, right], values)], {'field_display': 'cell'}, 'm')
        self.assertIsNone(raw[0].samples)
        self.assertEqual(raw_receipt['panels'][0]['method'], 'cell_constant')
        np.testing.assert_array_equal(raw[0].values, values)

    def test_preserves_holes_and_separate_passages_and_disables_filter_for_the_group(self):
        from omp_platform.viz.field_display import plane_fields

        ring = [self.square(x, y) for x in range(3) for y in range(3) if (x, y) != (1, 1)]
        ducts = [self.square(0, 0), self.square(2, 0)]
        fields, receipt = plane_fields([(ring, np.ones(8)), (ducts, [0, 1]), ([ducts[0]], [.4])], {}, 'mm')
        self.assertTrue(all(p['gaussian_sigma'] == 0 for p in receipt['panels']))
        ring, ducts, uniform = (f.samples for f in fields)
        self.assertTrue(ring.mask[ring.shape[0]//2, ring.shape[1]//2])
        np.testing.assert_allclose(ring.compressed(), 1)
        self.assertTrue(ducts.mask[:, ducts.shape[1]//2].all())
        np.testing.assert_allclose(ducts[:, 0], 0)
        np.testing.assert_allclose(ducts[:, -1], 1)
        np.testing.assert_allclose(uniform, .4)

    def test_rejects_invalid_values_and_point_only_contacts(self):
        from omp_platform.viz.field_display import plane_fields

        for bad in (np.nan, np.inf, -np.inf):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                plane_fields([([self.square(0, 0)], [bad])], {}, 'm')
        with self.assertRaisesRegex(ValueError, 'point contact'):
            plane_fields([([self.square(0, 0), self.square(1, 1)], [0, 1])], {}, 'm')


@unittest.skipUnless(all(importlib.util.find_spec(n) for n in ('matplotlib', 'pymupdf', 'pyvista')),
                     'requires figures extra')
class TestPrintOutput(unittest.TestCase):
    def test_verified_planar_export_and_svg_tamper(self):
        import matplotlib as mpl
        import pymupdf
        from omp_platform.viz.mpl_helpers import print_style
        from omp_platform.viz.solve_figures import _draw_solution

        points = np.array([[0., 0.], [1., 0.], [2., 0.], [2., .1], [1., .1], [0., .1]])
        faces = points[[[0, 1, 4, 5], [1, 2, 3, 4]]]
        values = np.array([1., 3.])
        with TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / 'print')
            store.init_run(decision='offline export test')
            recipe, _ = prepare_figure_recipe(figure_id='field', preset='sci-double-col', width_mm=90,
                                              font_en='DejaVu Sans', font_size_pt=7, panel_data=[values],
                                              source_field='speed', unit='m/s')
            recipe.update(case_sha256='a'*64, solution_sha256='b'*64)
            old = list(mpl.rcParams['font.family'])
            with print_style(recipe['preset'], recipe['preset_spec']) as style:
                recipe['preset_spec'] = style
                result = _draw_solution(store, recipe, points, [(faces, values, '')], [], [], None)
            self.assertEqual(mpl.rcParams['font.family'], old)
            self.assertTrue(result['image_rendered'])
            self.assertEqual(result['verdict'], 'EVIDENCE-COMPLETE')
            self.assertEqual(result['print_qc']['width_mm'], 90)
            self.assertEqual(result['print_qc']['font_sizes_pt'], [7])
            self.assertAlmostEqual(result['print_qc']['png_pixels'][0], 90 / 25.4 * 600, delta=1)
            self.assertTrue(all('DejaVuSans' in font for font in result['print_qc']['pdf_fonts']))
            with pymupdf.open(result['pdf_path']) as doc:
                self.assertIn('Speed (m/s)', doc[0].get_text())
            self.assertEqual(recipe['detail_x_ranges_m'], [[0., .2], [1.8, 2.]])
            self.assertEqual(len(recipe['field_ink_fraction']), 3)
            self.assertGreater(min(recipe['field_ink_fraction']), .9)
            entry = json.loads(Path(result['manifest_path']).read_bytes())['figures'][0]
            self.assertEqual(entry['template'], 'contour_2d')
            self.assertEqual(entry['data_sha256'], recipe['data_sha256'])
            self.assertEqual(entry['shared_colorbar_range'], [1., 3.])
            self.assertEqual(result['field_display'], entry['field_display'])
            self.assertEqual(entry['field_display']['panels'][0]['method'], 'angle_weighted_linear')
            self.assertEqual(entry['field_display']['panels'][0]['raw_range'], [1., 3.])
            self.assertEqual(entry['solution_sha256'], recipe['solution_sha256'])
            self.assertIn('figure_svg', {a['role'] for a in store.list_artifacts()})
            svg = Path(result['svg_path'])
            self.assertIn('<text', svg.read_text(encoding='utf-8'))
            svg.write_bytes(b'changed')
            self.assertEqual(audit_figure_manifest(result['manifest_path'])['verdict'], 'FAIL')

    def test_overlapping_ticks_are_detected_before_export(self):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from omp_platform.viz import check_text_bbox_collisions, collect_text_bboxes

        fig = Figure(figsize=(3, 2))
        FigureCanvasAgg(fig)
        axis = fig.subplots()
        axis.set_xticks([.5, .501], labels=['one', 'two'])
        boxes, size = collect_text_bboxes(fig)
        qc = check_text_bbox_collisions(boxes, canvas_size=size)
        self.assertTrue(any('tick' in c['a'] and 'tick' in c['b'] for c in qc['collisions']))

    def test_study_plots_preserve_common_scale_and_iteration_history(self):
        from omp_platform.viz.study import render

        with TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / 'study')
            store.init_run(decision='offline plot test')
            objective = dict(metric='uniformity', role='outlet', species='o2')
            rows, panels = {}, {}
            faces = [np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])]
            for i, name in enumerate(('first', 'second')):
                rows[name] = dict(run_id=name, state='qualified', scale=1, warm_from='first' if i else None,
                                  case_sha256='a'*64, data_sha256=str(i)*64,
                                  objectives={'mix': dict(value=.7+i*.1, unit='1')},
                                  history=[dict(values={'mix': .7+i*.1})])
                panels[name] = {'mix': (faces, np.array([.25 + i*.5]))}
            figures = render(store, dict(study={'objectives': {'mix': objective}}, points=rows), panels)
            self.assertEqual(len(figures), 2)
            faces, points = [json.loads(Path(f['recipe']).read_bytes()) for f in figures]
            self.assertEqual(faces['print_qc']['dpi'], 600)
            self.assertEqual(faces['panel_ranges'], [[.25, .25], [.75, .75]])
            self.assertEqual(faces['shared_colorbar_range'], [0., 1.])
            self.assertEqual(len(faces['field_display']['panels']), 2)
            for panel in faces['field_display']['panels']:
                np.testing.assert_allclose(panel['raw_range'], panel['display_range'])
                self.assertEqual(panel['coordinate_unit'], 'm')
            self.assertEqual(points['measurements']['second'], rows['second']['history'])
            self.assertEqual(points['print_qc']['width_mm'], 180)

    def test_negative_detail_ranges_use_unicode_minus(self):
        import pymupdf
        from omp_platform.viz.mpl_helpers import print_style
        from omp_platform.viz.solve_figures import _draw_solution

        points = np.array([[-2., 0.], [-1., 0.], [0., 0.], [0., .1], [-1., .1], [-2., .1]])
        faces = points[[[0, 1, 4, 5], [1, 2, 3, 4]]]
        values = np.array([1., 3.])
        with TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / 'neg')
            store.init_run(decision='unicode minus test')
            recipe, _ = prepare_figure_recipe(figure_id='neg', preset='sci-single-col',
                                              panel_data=[values], source_field='speed', unit='m/s')
            recipe.update(case_sha256='a'*64, solution_sha256='b'*64)
            with print_style(recipe['preset'], recipe['preset_spec']) as style:
                recipe['preset_spec'] = style
                result = _draw_solution(store, recipe, points, [(faces, values, '')], [], [], None)
            with pymupdf.open(result['pdf_path']) as doc:
                text = doc[0].get_text()
            self.assertIn('−2 to −1.8 m', text)
            self.assertNotIn('-2 to -1.8 m', text)
