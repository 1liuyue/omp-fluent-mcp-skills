"""End-to-end faults in reference binding, independent of rendering success."""
import json
from pathlib import Path
import unittest

from omp_platform.store import sha256_file
from omp_platform.viz.audit import audit_figure_manifest
from tests import test_journal_figure as fixtures


class PanelEvidence(unittest.TestCase):
    def test_rehashed_caption_is_still_wrong(self):
        harness = fixtures.OfflineInput()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        fixtures.case_pair(harness.root)
        job = fixtures.document()
        job["publication"] = {"preset": "sci-double-col"}
        path = Path(harness.invoke(job, False)["manifest_path"])
        manifest = json.loads(path.read_bytes())
        entry = manifest["figures"][0]
        caption = path.parent / "figure.caption.md"
        caption.write_text(caption.read_text(encoding="utf8") + " 99999 K", encoding="utf8")
        entry["supplement_sha256"][caption.name] = sha256_file(caption)
        path.write_text(json.dumps(manifest), encoding="utf8")
        result = audit_figure_manifest(path)
        self.assertEqual(result["mismatch_count"], 1)
        self.assertEqual(result["mismatches"][0]["reason"], "figure_semantic_mismatch")

    def test_regional_support_and_direction(self):
        from omp_platform.viz.vizspec import DifferenceRef, FieldData, FieldRef, _subtract
        from omp_platform.viz.diagnostics import profile
        from omp_platform.viz.distributions import clipped_areas, distribution, parts
        from types import SimpleNamespace

        field = FieldData(unit="K", association="cell", points_m=[[0,0],[2,0],[2,1],[0,1]],
                          source_case="a"*64, regions=(("wall",1),), values=[40], faces=[[0,1,2,3]],
                          phase="phase-1", region_roles=(("plate","solid","metal","a"*64),))
        ref = FieldRef(run_id="left", field_id="temperature", observation_id="cut", unit="K")
        comparison = DifferenceRef(lhs=ref, rhs=ref.model_copy(update={"run_id": "right"}))
        other = field.model_copy(update={"values": (50.,), "source_case": "b"*64})
        self.assertEqual(_subtract(comparison, field, other).values, (-10.,))
        for changes in ({"phase":"phase-2"}, {"time_s":1.}, {"region_roles":()},
                        {"region_roles":(("loop","fluid","water","b"*64),)},
                        {"region_roles":(("plate","solid","metal","b"*64),)}):
            with self.assertRaisesRegex(ValueError, "VIZ_REGION|VIZ_TIME"):
                _subtract(comparison, field, other.model_copy(update=changes))
        polys, surface, *_ = parts(SimpleNamespace(data=field), "wall")
        import shapely
        weights = clipped_areas(polys, surface.intersection(shapely.box(.5,0,4,1)))
        self.assertAlmostEqual(weights[0], 1.5)
        for x, w in (([1,3],[2,1]), ([1,1,3],[1,1,1])):
            stats, _, y = distribution(x, w)
            self.assertAlmostEqual(stats["mean"], 5/3)
            self.assertAlmostEqual(y[0], 2/3)
            self.assertEqual(stats["p95"], 3)
        for line in [(-1,.5,2,.5),(2,.5,-1,.5)]:
            row, = profile(field, line)
            self.assertEqual(row["region"], "wall")
            self.assertEqual(row["original"], 40.)

    def test_adaptive_atomic_split_and_grid_readback(self):
        from tempfile import TemporaryDirectory
        import numpy as np
        from omp_platform.viz.execute import execute
        from omp_platform.viz.vizspec import compile_viz, VizSpec, FieldData
        from omp_platform.viz.print_bundle import print_layout
        from omp_platform.viz.measurements import read_grid
        from omp_platform.viz.diagnostics import raster_statistics
        from matplotlib.figure import Figure

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "array.bin"
            image = Figure().subplots().imshow([[1.,2.,9.],[2.,5.,np.nan]], origin="lower")
            meta = raster_statistics(image, (0,1),(0,1),path)
            self.assertEqual(read_grid(path,meta).max(), 5.)
            meta["maximum"]["value"] = 9.
            with self.assertRaisesRegex(ValueError, "VIZ_EVIDENCE_MISMATCH"):
                read_grid(path,meta)
            ref = dict(run_id="one", field_id="temperature", observation_id="plate", unit="K")
            spec = VizSpec(layout=dict(rows=2),panels=[
                dict(panel_id=pid, title="Thermal field", slot=dict(row=i,col=0),
                     renderer_id="contour_2d",sources=[ref]) for i,pid in enumerate(("before", "after"))])
            config = dict(journal="nature",composition="adaptive",preset="sci-single-col",
                          max_height_mm=70, allow_split=True)
            spec, style = print_layout(spec, config)
            data = FieldData(unit="K",points_m=[[0.,0.],[2.,0.],[2.,1.],[0.,1.]],
                             faces=[[0,1,2],[0,2,3]], values=[300.,301.], association="cell")
            plan = compile_viz(spec, lambda _:data)
            result = execute(plan, tmp, publication=style)
            pdf = Path(tmp)/"figure"/"figure.part-2.pdf"
            self.assertTrue(pdf.is_file())
            qc = result["print_qc"]["sheets"]
            self.assertEqual([s["panel_ids"] for s in qc], [["before"],["after"]])
            self.assertEqual(qc[1]["print_qc"]["font_sizes_pt"], [7,8])
            pdf.unlink()
            self.assertGreater(audit_figure_manifest(result["manifest_path"])["mismatch_count"], 0)

    def test_statistical_supplement_uses_print_context(self):
        harness = fixtures.OfflineInput()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        fixtures.case_pair(harness.root)
        job = fixtures.document()
        job["publication"] = dict(preset="sci-double-col", journal="jfm", distribution_regions=["volume"])
        path = Path(harness.invoke(job, False)["manifest_path"])
        table = path.parent/"figure.distribution-0.json"
        data = json.loads(table.read_bytes())
        self.assertEqual(data["curves"][0]["coverage"], 1)
        self.assertEqual(data["print_qc"]["font_sizes_pt"], [8])
        self.assertTrue(table.with_suffix(".pdf").is_file())
        data["curves"][0]["p95"] += 1.
        table.write_text(json.dumps(data),encoding="utf8")
        manifest = json.loads(path.read_bytes())
        manifest["figures"][0]["supplement_sha256"][table.name] = sha256_file(table)
        path.write_text(json.dumps(manifest),encoding="utf8")
        self.assertEqual(audit_figure_manifest(path)["mismatches"][0]["reason"], "figure_semantic_mismatch")

    def test_failed_semantic_revision_preserves_published_figure(self):
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        from omp_platform.viz.measurements import write_evidence
        from tests.test_pub_figures import planar_run
        from omp_platform.viz.solve_figures import render_solution

        def damage(plan, stage, key, doc, specs):
            write_evidence(plan, stage, key, doc, specs)
            path = stage/f"{key}.caption.md"
            path.write_text("Incorrect full-domain peak 1234.5",encoding="utf8")

        with TemporaryDirectory() as tmp:
            store = planar_run(Path(tmp))
            first = render_solution(store, "contour_2d", None, "sci-single-col")
            original = Path(first["manifest_path"]).read_bytes()
            with patch("omp_platform.viz.measurements.write_evidence", side_effect=damage):
                with self.assertRaisesRegex(ValueError, "figure_semantic_mismatch"):
                    render_solution(store, "contour_2d", None, "sci-single-col")
            self.assertEqual(original, Path(first["manifest_path"]).read_bytes())
            self.assertEqual(store.get_kv("artifact_group:figures")["publication_id"], first["publication_id"])

    def test_nature_body_range_does_not_change_general_default(self):
        from omp_platform.viz.print_bundle import print_layout
        from omp_platform.viz.vizspec import VizSpec

        spec = VizSpec(layout={},panels=[])
        self.assertEqual(print_layout(spec,dict(journal="nature", width_mm=125, font_size_pt=5))[1]["font_size_pt"],5)
        for size in [4.99,7.01]:
            with self.assertRaisesRegex(ValueError,"VIZ_JOURNAL_SIZE"):
                print_layout(spec,dict(journal="nature", font_size_pt=size))
        with self.assertRaises(ValueError):
            print_layout(spec,dict(font_size_pt=5))

    def test_builtin_study_observation_replay(self):
        from omp_platform.studies.study_report import _check_study_panels
        history = [{"values": {"drop": 4.0}}, {"values": {"drop": 4.6}}]
        row = dict(history=history, objectives={"drop": dict(value=4.3, unit="Pa")})
        data = dict(sources={"point": {}}, objectives={"drop": {}}, measurements={"point":history},
                    objective_panels={"drop": {"point":dict(minimum=4.,maximum=4.6,value=4.3,unit="Pa")}})
        _check_study_panels(data, {"point": row}, None)
        data["objective_panels"]["drop"]["point"]["maximum"] = 4.5
        with self.assertRaisesRegex(ValueError,"study_figure_measurement_mismatch"):
            _check_study_panels(data, {"point": row}, None)

    def test_peak_placement_ignores_region_guides_but_respects_curve(self):
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from omp_platform.viz.diagnostics import draw_profile, place_peak_label
        import numpy as np
        fig = Figure(figsize=(3,1.6),dpi=144)
        FigureCanvasAgg(fig)
        ax = fig.add_axes((0,0,1,1))
        rows = [dict(segment_start=i%3==0, start_m=i*.001, end_m=(i+1)*.001,
                     distance_m=(i+.5)*.001, region=str(i//3%2), original=10.+i,
                     same_center=9.9+i, at_midpoint=9.9+i) for i in range(36)]
        draw_profile(ax,rows,"K",8,line=(0,0,.036,0),regions=["0","1"])
        label = next(t for t in ax.texts if t.get_gid()=="profile-extreme")
        place_peak_label(ax,label,rows,fig.canvas.get_renderer())
        bb = label.get_window_extent(fig.canvas.get_renderer())
        self.assertFalse(bb.count_contains(ax.transData.transform(np.array([(i+.5,10.+i) for i in range(36)]))))
