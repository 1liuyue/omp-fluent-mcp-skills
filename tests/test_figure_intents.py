"""End-to-end evidence tests use synthetic files, never other projects' Runs."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import h5py
import numpy as np

from omp_platform.ir.figure_intent import obligations
from omp_platform.ir.schema import FigureSpec
from omp_platform.post.assessment import assess_run
from omp_platform.store import sha256_file
from omp_platform.viz.solve_figures import render_solution
from tests._assessment_run import final_files, solve
from tests.test_journal_figure import case_pair


def intent(key, *, macro=True, backend="auto", station=0.5):
    source = dict(kind="cff", run=".", coord_unit="m", zone="volume",
                  origin_m=[station, 0., 0.], normal=[1., 0., 0.])
    ref = dict(run_id="self", observation_id="cut", field_id="pressure", unit="Pa")
    view = (dict(macro="contour_2d", sources=[ref]) if macro else
            dict(layout={}, panels=[dict(panel_id="pressure", slot={"row": 0, "col": 0},
                              renderer_id="contour_2d", title="Pressure", sources=[ref])]))
    return dict(figure_id=key, backend=backend, job=dict(sources={"self": {"cut": source}},
                vizspec=view, publication=dict(preset="sci-single-col", field_display="cell")))


def controlled_fixture(root, items):
    from tests._demo_fixtures import planar_isothermal

    def fields(store, **kwargs):
        result = final_files(store, **kwargs)
        folder = store.run_dir / "solve/final"
        case_pair(folder, 3)
        case, data = folder / "final.cas.h5", folder / "final.dat.h5"
        (folder / "flow.cas.h5").replace(case)
        (folder / "flow.dat.h5").replace(data)
        with h5py.File(data, "r+") as f:
            del f["settings/Case File"]
            f["settings/Case File"] = [np.bytes_(case.name)]
        path = folder / "reload-receipt.json"
        receipt = json.loads(path.read_bytes())
        receipt.update(pair=dict(dimension=3, cell_count=12),
                       cas_sha256=sha256_file(case), dat_sha256=sha256_file(data))
        path.write_text(json.dumps(receipt), encoding="utf8")
        return result

    # Supply the declaration before CaseGraph freezes it.
    with (patch("tests._assessment_run.final_files", side_effect=fields),
          patch("tests._assessment_run.freeze", wraps=None) as freezer):
        from omp_platform.project import init_project_run
        from omp_platform.store import RunStore
        from tests._demo_fixtures import prepare_synthetic_project

        def freeze(root, **kwargs):
            project = prepare_synthetic_project(Path(root), "01-mixing-elbow")
            raw = planar_isothermal()
            raw["figures"] = items
            (project / "project.json").write_text(json.dumps(raw), encoding="utf8")
            return RunStore(init_project_run(project, decision="offline test", run_id="trial")["run_dir"])

        freezer.side_effect = freeze
        return solve(root, figures=True)


class IntentTests(TestCase):
    def test_reject_untrusted_and_duplicate(self):
        obj = intent("cut")
        obj["job"]["sources"]["self"]["cut"]["run"] = "../other"
        with self.assertRaises(ValueError):
            FigureSpec.model_validate(obj)
        with self.assertRaisesRegex(ValueError, "duplicate_figure_id"):
            obligations({"figures": [intent("cut"), intent("CUT")]})

    def test_controlled_batch(self):
        with TemporaryDirectory() as tmp:
            tasks = [intent("first"), intent("second", station=1.5), intent("custom", macro=False)]
            store = controlled_fixture(tmp, tasks)
            from omp_fluent_mcp.worker import _deliver
            from pyfluent_mcp_compat.server import OmpMcpServer
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[Path(tmp)])
            ctx = dict(run_dir=str(store.run_dir))
            server.call_tool("set_workflow_phase", dict(ctx, layer="deliver"))
            calls = {}

            def call(name, **request):
                result = server.call_tool(name, dict(ctx, **request))
                calls[name] = result
                return result

            terminal = {}
            _deliver(store, terminal, store.verify_spec_snapshot_integrity()["spec"], call)
            self.assertEqual(terminal["delivery"]["status"], "complete", terminal)
            result = calls["figure_render"]
            self.assertEqual(result["rendered_figures"], ["first", "second", "custom"])
            manifest = Path(result["manifest_path"])
            items = json.loads(manifest.read_bytes())["figures"]
            self.assertEqual(len({x["intent_sha256"] for x in items}), 3)
            self.assertEqual(len({x["plan_sha256"] for x in items}), 3)
            from omp_platform.post.delivery import verify_figure_bundle
            receipt = json.loads((store.run_dir / "solve/final/reload-receipt.json").read_bytes())
            verified = verify_figure_bundle(store, result["rendered_figures"], receipt)
            self.assertEqual(len(verified), 3)
            (manifest.parent / "first.csv").write_text("modified", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "manifest_integrity"):
                verify_figure_bundle(store, result["rendered_figures"], receipt)

    def test_revision_parent_and_history(self):
        from tests.test_pub_figures import planar_run
        with TemporaryDirectory() as tmp:
            store = planar_run(Path(tmp))
            before = store.get_kv("spec_snapshot_sha256")
            one = render_solution(store, "contour_2d", None, "sci-single-col")
            edit = dict(parent=one["publication_id"], reason="add a second view",
                        figures=[dict(macro="contour_2d"), dict(figure_id="extra", macro="contour_2d")])
            two = render_solution(store, "extra", None, "sci-single-col", revision=edit)
            self.assertNotEqual(two["publication_id"], edit["parent"])
            self.assertEqual(store.get_kv("spec_snapshot_sha256"), before)
            self.assertEqual(assess_run(store, depth="full", scope="solve")["delivery"]["verified_figures"],
                             ["contour_2d", "extra"])
            with self.assertRaisesRegex(ValueError, "invalid_figure_revision"):
                render_solution(store, "extra", None, None, revision=edit)
            old = Path(one["manifest_path"]).parent / "versions" / edit["parent"][:20]
            self.assertEqual(sha256_file(old / "single/contour_2d.png"), one["image_sha256"])
            from omp_platform.viz.controlled import read_figure_revision
            self.assertEqual(read_figure_revision(store, edit["parent"])["kind"], "figures")
            remove = dict(parent=two["publication_id"], figures=edit["figures"][:1], reason="retire extra")
            with self.assertRaisesRegex(ValueError, "undeclared_figure_revision"):
                render_solution(store, "contour_2d", None, None, revision=remove)
            render_solution(store, "contour_2d", None, "sci-single-col",
                            revision=dict(remove, withdraw=["extra"]))
            self.assertEqual(read_figure_revision(store, two["publication_id"])["previous"], edit["parent"])
            (old / "single/contour_2d.png").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "figure_history_mismatch"):
                read_figure_revision(store, edit["parent"])

    def test_mcp_revision_and_report(self):
        from pyfluent_mcp_compat.server import OmpMcpServer
        from tests.test_pub_figures import planar_run

        with TemporaryDirectory() as tmp:
            store = planar_run(Path(tmp))
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[Path(tmp)])
            args = dict(run_dir=str(store.run_dir))
            server.call_tool("set_workflow_phase", dict(args, layer="deliver"))
            first = server.call_tool("figure_render", dict(args, figure_id="contour_2d", preset="sci-single-col"))
            self.assertIn("publication_id", first, str(first)[:450])
            revision = dict(parent=first["publication_id"], reason="additional field view",
                            figures=[dict(macro="contour_2d"), dict(figure_id="wider", macro="contour_2d")])
            result = server.call_tool("figure_render", dict(args, figure_id="wider", revision=revision))
            self.assertIn("report_path", result, str(result)[:450])
            text = Path(result["report_path"]).read_text(encoding="utf8")
            self.assertIn("figures/wider.caption.md", text)
            self.assertIn("figures/contour_2d.csv", text)
            delivery = assess_run(store, depth="full", scope="solve")["delivery"]
            self.assertTrue(delivery["report"]["synchronized"], delivery)


    def test_study_uses_only_verified_qualified_members(self):
        from omp_platform.studies.study_report import _check_figures
        from omp_platform.store._publication import Publication
        from omp_platform.viz.publication import stage_manifest
        from omp_platform.viz.study import _declared_figures

        with TemporaryDirectory() as tmp:
            store = controlled_fixture(tmp, [intent("near")])
            receipt = json.loads((store.run_dir / "solve/final/reload-receipt.json").read_bytes())
            rows = {"member": dict(state="qualified", run_id=store.run_dir.name,
                                   case_sha256=receipt["cas_sha256"], data_sha256=receipt["dat_sha256"])}
            job = intent("study-cut")
            job["job"]["sources"]["member"] = job["job"]["sources"].pop("self")
            job["job"]["vizspec"]["sources"][0]["run_id"] = "member"
            with Publication(store, "study", "study", grant_id=store.get_active_grant()["grant_id"]) as pub:
                entries = []
                results = _declared_figures(store, pub, entries, rows, [job])
                stage_manifest(store, pub, entries, study=True)
                _check_figures(pub, rows, results)
                rows["member"]["data_sha256"] = "0"*64
                with self.assertRaisesRegex(ValueError, "study_figure_source_mismatch"):
                    _check_figures(pub, rows, results)
                rows["member"]["state"] = "unqualified"
                with self.assertRaisesRegex(ValueError, "VIZ_CONTROLLED_SOURCE"):
                    _declared_figures(store, pub, entries, rows, [job])


class PhysicalTests(TestCase):
    def test_documented_comparisons(self):
        import re
        from omp_platform.ir.figure_intent import controlled_job
        from omp_platform.viz.offline import prepare

        path = Path(__file__).parents[1] / "skills/journal-figure/references/workflows.md"
        docs = re.findall(r"```json\s+(.+?)```", path.read_text(encoding="utf8"), re.S)
        self.assertTrue(docs)
        with TemporaryDirectory() as tmp:
            for folder in ("a", "b", "."):
                root = Path(tmp) / folder
                root.mkdir(exist_ok=True)
                case_pair(root)
            for body in docs:
                task = json.loads(body)
                with self.subTest(title=task["vizspec"]["panels"][0]["title"]):
                    plan, source, style = prepare(task, Path(tmp))
                    self.assertEqual(style["minimum_line_pt"], .5)
                    self.assertEqual(plan.spec.panels[-1].renderer_id, "cell_profile")
                    if len(task["sources"]) == 2:
                        self.assertAlmostEqual(source.records[0]["area_mean"], 301 - 273.15)
                        self.assertAlmostEqual(source.records[0]["area_std"], .5)
                        self.assertEqual(tuple(range(6)), plan.fields[0].data.source_indices)
                    for selector in task["sources"].values():
                        selector["plane"].pop("case")
                        selector["plane"]["run"] = "."
                    controlled_job(task, members=task["sources"])

    def test_raw_area_threshold_and_profile_gaps(self):
        from matplotlib.figure import Figure
        from omp_platform.viz.diagnostics import profile
        from omp_platform.viz.layers import spatial_layers
        from omp_platform.viz.vizspec import Panel, FieldData

        data = FieldData(points_m=[[0,0],[1,0],[1,1],[0,1],[2,0],[4,0],[4,1],[2,1]],
                         faces=[[0,1,2,3],[4,5,6,7]], values=[7., 5.], unit="K", association="cell")
        panel = Panel(panel_id="p", renderer_id="contour_2d", slot=dict(row=0,col=0),
                      sources=[], style=dict(threshold=7.))
        stat = spatial_layers(Figure().subplots(), data, panel, 8)["threshold"]
        self.assertAlmostEqual(stat["area_fraction"], 1/3)
        rows = profile(data, (0, .5, 4, .5))
        self.assertEqual([r["segment_start"] for r in rows], [True, True])
        self.assertEqual([r["x_m"] for r in rows], [.5, 3])
        self.assertIsNone(rows[0]["same_center"])
        with self.assertRaisesRegex(ValueError, "VIZ_EMPTY_CUT"):
            profile(data, (1.1, .5, 1.9, .5))

    def test_print_rules_do_not_rescale_explicit_layouts(self):
        from omp_platform.viz.print_bundle import print_layout
        from omp_platform.viz.vizspec import VizSpec

        spec = VizSpec(layout=dict(width_pt=500, height_pt=570), panels=[])
        with self.assertRaisesRegex(ValueError, "VIZ_HEIGHT_EXCEEDED"):
            print_layout(spec, dict(journal="nature"))
        _, options = print_layout(spec, dict(journal="jfm"))
        self.assertEqual(options["minimum_line_pt"], .5)

    def test_verified_engineering_quantities(self):
        from omp_platform.post.study_metrics import engineering_values
        from omp_platform.studies.study import Study

        def objective(metric, role, ref=None):
            return dict(metric=metric, role=role, reference=ref, weighting="mass",
                        iteration_abs_tol=.1, gci_limit_pct=1)
        definitions = dict(dp=objective("pressure_drop", "supply", "one"),
                           supply=objective("mass_flow", "supply"),
                           one=objective("mass_flow", "one"), two=objective("mass_flow", "two"),
                           hot=objective("temperature", "one"), cold=objective("temperature", "supply"))
        design = Study(schema_version=1, name="comparison", variables={}, objectives=definitions,
                       points=[dict(name="point", values={}, scale=1.)], max_core_seconds=60,
                       engineering=dict(power=dict(metric="hydraulic_power", objectives=["dp", "supply"]),
                                        split=dict(metric="flow_fraction", objectives=["one", "two"]),
                                        resistance=dict(metric="thermal_resistance", objectives=["hot", "cold"],
                                                        heat_role="heater")))
        spec = dict(source=dict(dimension=3), materials=dict(fluid=dict(kind="fluid", properties=dict(
            density_kg_m3=dict(kind="constant", value=1000.)))),
            expanded_boundaries={n: dict(zone=n, kind="wall" if n == "heater" else "port")
                                 for n in ("supply", "one", "two", "heater")})
        def flux(v):
            return dict(net_kg_s=v, incoming_kg_s=max(v,0), outgoing_kg_s=max(-v,0), matches=True)
        proof = dict(ports=dict(supply=flux(4.), one=flux(-1.), two=flux(-3.)),
                     thermal=dict(heater=dict(heat_rate_w=200.)))
        values = {k: dict(value=v, unit=u) for k, v, u in zip(definitions, [500.,4.,-1.,-3.,310.,300.],
                                                               ["Pa","kg/s","kg/s","kg/s","K","K"])}
        derived = engineering_values(design, spec, values, proof)
        self.assertEqual(derived["power"]["value"], 2.)
        self.assertEqual(derived["split"]["value"], .25)
        self.assertAlmostEqual(derived["resistance"]["value"], .05)
        proof["ports"]["one"]["incoming_kg_s"] = .01
        proof["thermal"]["heater"]["heat_rate_w"] = 0
        bad = engineering_values(design, spec, values, proof)
        self.assertTrue(all(r["state"] == "unavailable" and "value" not in r for r in bad.values()))

    def test_backend_order_is_explicit(self):
        from omp_platform.ir.figure_intent import select_backend
        task = dict(intent("cut"), backend_order=["paraview", "matplotlib"])
        FigureSpec.model_validate(task)
        with patch("omp_platform.viz.renderer.detect_render_backends",
                   return_value=dict(paraview="unavailable", matplotlib="available")):
            self.assertIsNone(select_backend(task))
            with self.assertRaisesRegex(ValueError, "VIZ_BACKEND_UNAVAILABLE"):
                select_backend(dict(task, backend_order=["paraview"]))
            with self.assertRaisesRegex(ValueError, "unplanned_template_or_backend"):
                select_backend(task, "pyvista")

    def test_scene_layer_identity(self):
        from omp_platform.viz.offline import prepare
        from omp_platform.viz.execute import execute

        shell = dict(unit="Pa", values=[1.,2.,3.,4.],
                     points_m=[[0,0,0],[1,0,0],[1,1,0],[0,1,0]], faces=[[0,1,2,3]])
        line = dict(unit="Pa", values=[1.,2.,3.], paths=[[0,1,2]],
                    points_m=[[0.,.5,.05],[.5,.6,.3],[1.,.5,.7]])
        references = [dict(run_id="a", observation_id=name, field_id="pressure", unit="Pa")
                      for name in ("shell","line")]
        layers = [dict(renderer_id="locator_3d", opacity=.35), dict(renderer_id="streamline_3d")]
        panels = [dict(panel_id="flow", sources=references, renderer_id="scene_3d",
                       style=dict(layers_3d=layers), slot=dict(row=0, col=0))]
        job = dict(vizspec=dict(layout={}, panels=panels),
                   fields=dict(a=dict(shell=dict(pressure=shell), line=dict(pressure=line))))
        with TemporaryDirectory() as tmp:
            plan, inputs, options = prepare(job, Path(tmp))
            outcome = execute(plan, tmp, inputs=inputs)
            receipt = json.loads(Path(outcome["manifest_path"]).read_bytes())
            self.assertEqual(receipt["views"]["flow"]["layers"][0]["opacity"], .35)
            with self.assertRaisesRegex(ValueError, "VIZ_NATIVE_SCENE_UNSUPPORTED"):
                prepare(job, Path(tmp), backend="paraview")

    def test_full_resolution_ink_matches_independent_medians(self):
        from omp_platform.viz.audit import check_image_content
        rng = np.random.default_rng(8)
        rgb = rng.integers(220, 230, size=(513, 550, 3), dtype=np.uint8)
        rgba = np.dstack((rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)))
        for data in [rgb, rgba]:
            for start in [0, 3]:
                out = check_image_content(data, roi_box=(start, 4, 513, 550))
                values = rgb[start:, 4:].astype(float).reshape(-1, 3)
                ink = np.any(abs(values - np.median(values, axis=0)) > 3, axis=1)
                self.assertEqual(out["non_background_ratio"], round(float(ink.mean()),6))
                self.assertEqual(out["channel_std"], values.std(axis=0).round(4).tolist())
