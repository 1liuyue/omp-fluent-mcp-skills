"""Geometry, numerical claims and publication are tested independently."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from omp_platform.viz.vizspec import FieldData


def cells(edges, values, role="body", **changes):
    info = dict(
        unit="degC",
        association="cell",
        points_m=[(float(x), y) for x in edges for y in (0.0, 1.0)],
        faces=[(i, i + 2, i + 3, i + 1) for i in range(0, len(values) * 2, 2)],
        values=values,
        phase="phase-1",
        regions=[("wall", len(values))],
        region_roles=[(role, "solid", "steel", "b" * 64)],
    )
    return FieldData(**dict(info, **changes))


def task():
    return dict(
        kind="hotspot_comparison",
        field_id="temperature",
        region_role="body",
        baseline=dict(run_id="a", observation_id="cut", label="Base"),
        candidate=dict(run_id="b", observation_id="cut", label="Variant"),
    )


class NumericalTests(TestCase):
    def test_overlap(self):
        from omp_platform.viz.comparison import compare

        a = cells([0, 1, 3], [50.0, 20.0])
        b = cells([0.5, 2, 4], [30.0, 20.0])
        r = compare(a, b, "body").stats
        self.assertEqual(r["area_m2"], 2.5)
        self.assertEqual(r["fractions"], dict(warmer=0.4, cooler=0.2, equal=0.4))
        self.assertEqual(r["mean_delta"], 0.0)
        self.assertEqual(r["p95_difference"], -20.0)
        self.assertEqual(r["delta_p95"], 10.0)
        self.assertEqual(r["native"][0]["peaks"][0]["fraction"], 0.5)
        s = compare(b, a, "body").stats
        self.assertEqual(s["fractions"]["warmer"], 0.2)
        self.assertEqual(s["p95_difference"], 20.0)

    def test_guard(self):
        from omp_platform.viz.comparison import compare

        a = cells([0, 1], [1.0])
        for b in (
            cells([0, 1], [2.0], phase="phase-2"),
            cells([0, 1], [2.0], role="other"),
            cells([1, 2], [2.0]),
            cells([0, 1], [2.0], region_roles=[]),
        ):
            with self.assertRaises(ValueError):
                compare(a, b, "body")

    def test_order_units_and_signed_extrema(self):
        from omp_platform.viz.comparison import compare
        from omp_platform.viz.analysis import profile_findings

        a = cells([0, 1, 3], [0.0, 20.0])
        b = cells([0, 0.5, 1, 3], [273.15, 273.15, 293.15], unit="K")
        self.assertAlmostEqual(compare(a, b, "body").stats["mean_delta"], 0.0)
        rows = [
            dict(
                original=v,
                same_center=u,
                start_m=i,
                end_m=i + 1,
                distance_m=i + 0.5,
                raw_slope=1 if i == 1 else None,
                display_slope=-1 if i == 1 else None,
            )
            for i, (v, u) in enumerate([(1.0, 2.0), (2.0, 1.0), (2.0, 4.0)])
        ]
        result = profile_findings(rows, [0, 0, 3, 0])
        self.assertIsNone(result["peak_shift_m"])
        self.assertEqual(result["max_abs_indices"], [2])
        self.assertEqual(result["reversals"], [[0, 1]])


def embedded():
    return dict(
        analysis=task(),
        fields={
            k: {"cut": {"temperature": d.model_dump(mode="json")}}
            for k, d in zip("ab", [cells([0, 1, 3], [50.0, 20.0]), cells([0.5, 2, 4], [30.0, 20.0])])
        },
        publication=dict(journal="jfm", font_en="Arial"),
    )


class ProductTests(TestCase):
    def test_short_page_and_required_continuation(self):
        from omp_platform.viz.offline import prepare
        from omp_platform.viz.execute import execute
        from omp_platform.viz.audit import audit_figure_manifest

        with TemporaryDirectory() as tmp:
            job = embedded()
            job["analysis"]["products"] = ["main", "direction"]
            job["publication"].update(max_height_mm=100.0)
            with self.assertRaisesRegex(ValueError, "VIZ_NO_FEASIBLE_LAYOUT"):
                prepare(job, tmp)
            job["publication"]["allow_split"] = True
            plan, inputs, style = prepare(job, tmp)
            self.assertEqual(inputs.product_pages, {"main": 2, "direction": 1})
            result = execute(plan, tmp, publication=style, inputs=inputs, document=job)
            manifest = Path(result["manifest_path"])
            (manifest.parent / "figure.part-2.pdf").unlink()
            self.assertEqual(audit_figure_manifest(manifest)["verdict"], "FAIL")

    def test_portable_v2(self):
        from omp_platform.viz.offline import prepare
        from omp_platform.viz.execute import execute
        from omp_platform.viz.audit import audit_figure_manifest
        from omp_platform.store import sha256_file

        with TemporaryDirectory() as tmp:
            doc = embedded()
            plan, inputs, style = prepare(doc, tmp)
            with self.assertRaisesRegex(ValueError, "VIZ_ANALYSIS_REQUIRES_MATPLOTLIB"):
                execute(plan, tmp, backend="paraview", publication=style, inputs=inputs, document=doc)
            result = execute(plan, tmp, backend="matplotlib", publication=style, inputs=inputs, document=doc)
            self.assertEqual(result["analysis_resources"]["candidate_pairs"], 3)
            path = Path(result["manifest_path"])
            self.assertFalse(result["delivery_eligible"])
            self.assertEqual(audit_figure_manifest(path)["semantic_verified"], ["figure"])
            doc = json.loads(path.read_bytes())
            recipe = path.parent / "figure.recipe.json"
            original = recipe.read_bytes()
            altered = json.loads(original)
            question = altered["request"]["analysis"]
            left, right = question["baseline"], question["candidate"]
            left["label"], right["label"] = right["label"], left["label"]
            recipe.write_text(json.dumps(altered), encoding="utf8")
            doc["figures"][0]["recipe_sha256"] = sha256_file(recipe)
            path.write_text(json.dumps(doc), encoding="utf8")
            self.assertIn("observation identity", audit_figure_manifest(path)["mismatches"][0]["detail"])
            recipe.write_bytes(original)
            doc["figures"][0]["recipe_sha256"] = sha256_file(recipe)
            for name in (
                "figure.distribution.caption.md",
                "figure.pairs.csv",
                "figure.comparison.json",
                "figure.distribution.pdf",
            ):
                item = path.parent / name
                original = item.read_bytes()
                if name.endswith("pdf"):
                    import pymupdf

                    with pymupdf.open(stream=original, filetype="pdf") as altered:
                        altered[0].insert_text((30, 28), "Altered")
                        item.write_bytes(altered.tobytes())
                elif name.endswith("csv"):
                    import csv

                    with item.open(encoding="utf-8-sig") as file:
                        rows = list(csv.reader(file))
                    rows[1][4], rows[2][4] = rows[2][4], rows[1][4]
                    with item.open("w", encoding="utf-8-sig", newline="") as file:
                        csv.writer(file).writerows(rows)
                else:
                    item.write_text("altered", encoding="utf8")
                doc["figures"][0]["supplement_sha256"][name] = sha256_file(item)
                path.write_text(json.dumps(doc), encoding="utf8")
                self.assertEqual(
                    audit_figure_manifest(path)["mismatches"][0]["reason"], "figure_semantic_mismatch"
                )
                item.write_bytes(original)
                doc["figures"][0]["supplement_sha256"][name] = sha256_file(item)
            doc["figures"][0].pop("measurement_version")
            path.write_text(json.dumps(doc), encoding="utf8")
            self.assertEqual(
                audit_figure_manifest(path)["mismatches"][0]["reason"], "figure_semantic_mismatch"
            )


class LimitsTests(TestCase):
    def test_geometric_holes_and_partition(self):
        from omp_platform.viz.comparison import compare

        # Four non-overlapping rectangles surrounding a 1 by 1 hole.
        def rectangles(boxes):
            points, faces = [], []
            for a, b, c, d in boxes:
                n = len(points)
                points.extend([(a, c), (b, c), (b, d), (a, d)])
                faces.append([n, n + 1, n + 2, n + 3])
            return cells([0, 1], [2.0] * len(boxes), points_m=points, faces=faces)

        frame = rectangles([(0, 3, 0, 1), (0, 3, 2, 3), (0, 1, 1, 2), (2, 3, 1, 2)])
        whole = rectangles([(0, 3, 0, 3)])
        stats = compare(frame, whole, "body").stats
        self.assertEqual(stats["area_m2"], 8.0)
        self.assertAlmostEqual(stats["common"][1]["coverage"], 8 / 9)
        self.assertEqual(stats["fractions"]["equal"], 1)
        with self.assertRaisesRegex(ValueError, "OVERLAP"):
            compare(rectangles([(0, 1, 0, 1), (0.5, 2, 0, 1)]), whole, "body")
        thin = rectangles([(0, 1e-11, 0, 1)])
        self.assertEqual(compare(whole, thin, "body").stats["area_m2"], 1e-11)

    def test_oblique_coplanar_and_reindex(self):
        from omp_platform.viz.comparison import compare

        def projected(d, offset=0.0):
            return d.model_copy(
                update=dict(
                    points_m=tuple((x, y, y + offset) for x, y in d.points_m), normal=(0.0, -1.0, 1.0)
                )
            )

        a = projected(cells([0, 1, 2], [3.0, 5.0]))
        b = projected(cells([0, 1, 2], [5.0, 3.0]))
        b = b.model_copy(update=dict(faces=b.faces[::-1]))
        stats = compare(a, b, "body").stats
        self.assertAlmostEqual(stats["area_m2"], 2.0**1.5)
        self.assertEqual(stats["fractions"]["equal"], 1)
        with self.assertRaisesRegex(ValueError, "PLANE"):
            compare(a, projected(cells([0, 2], [3.0]), 0.1), "body")

    def test_conditions_thresholds_and_contract(self):
        from omp_platform.viz.analysis import resolve_job, conditions
        from omp_platform.ir.figure_intent import controlled_job, obligations
        from omp_platform.viz.offline import prepare

        doc = embedded()
        with self.assertRaisesRegex(ValueError, "VIZ_CONTROLLED_JOB"):
            controlled_job(doc)
        with self.assertRaisesRegex(ValueError, "duplicate_product"):
            obligations({"figures": [dict(figure_id="item", job=doc), dict(figure_id="ITEM.distribution")]})
        doc["analysis"]["fixed_conditions"] = ["physics.model"]
        q, _ = resolve_job(doc)
        with self.assertRaisesRegex(ValueError, "CONDITION_MISMATCH"):
            conditions(q, {"a": {"physics": {"model": "one"}}, "b": {"physics": {"model": "two"}}})
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "CONDITION_UNVERIFIED"):
                prepare(doc, tmp)
            doc["analysis"].pop("fixed_conditions")
            doc["analysis"].update(tolerance_k=10.0, limit_degC=25.0)
            with self.assertRaisesRegex(ValueError, "THRESHOLD_SOURCE"):
                prepare(doc, tmp)
            doc["analysis"]["threshold_source"] = "fixture"
            _, inputs, _ = prepare(doc, tmp)
            stats = inputs.analysis["stats"]
            self.assertEqual(stats["above_limit_m2"], [0.5, 1.5])
            self.assertEqual(stats["tolerance_fractions"]["equal"], 0.8)

    def test_native_only_and_ambiguous_jobs(self):
        from omp_platform.viz.offline import prepare

        with TemporaryDirectory() as tmp:
            doc = embedded()
            for source in doc["fields"].values():
                source["cut"]["temperature"].pop("region_roles")
            with self.assertRaisesRegex(ValueError, "REGION_IDENTITY"):
                prepare(doc, tmp)
            doc["analysis"].update(scopes=["native"], region_role="wall")
            _, inputs, _ = prepare(doc, tmp)
            self.assertNotIn("fractions", inputs.analysis["stats"])
            self.assertEqual(inputs.analysis["stats"]["comparison"], "native_only")
            with self.assertRaisesRegex(ValueError, "AMBIGUOUS_SOURCE"):
                prepare(dict(doc, vizspec={}), tmp)

    def test_stable_support_across_publication_options(self):
        from omp_platform.viz.offline import prepare

        with TemporaryDirectory() as tmp:
            job = embedded()
            _, a, _ = prepare(job, tmp)
            perf = a.analysis["resources"]
            self.assertEqual(perf["candidate_pairs"], 3)
            self.assertGreaterEqual(perf["analysis_elapsed_s"], 0)
            self.assertNotIn("analysis_elapsed_s", a.analysis["stats"])
            if perf["process_peak_rss_bytes"] is not None:
                self.assertGreater(perf["process_peak_rss_bytes"], 0)
            job["publication"] = dict(journal="nature", preset="sci-single-col")
            _, b, _ = prepare(job, tmp)
            self.assertEqual(a.analysis["stats"]["analysis_sha256"], b.analysis["stats"]["analysis_sha256"])


class ControlledProductTests(TestCase):
    def test_study_commit_and_rejection(self):
        from unittest.mock import patch
        import h5py
        import numpy as np
        from omp_platform.project import init_project_run
        from omp_platform.store import RunStore, sha256_file
        from omp_platform.studies.study_report import _check_figures
        from omp_platform.store._publication import Publication
        from omp_platform.viz.publication import stage_manifest
        from omp_platform.viz.study import _declared_figures
        from tests._assessment_run import final_files, solve_in
        from tests._demo_fixtures import planar_isothermal, prepare_synthetic_project
        from tests.test_journal_figure import case_pair

        def fields(store, **kwargs):
            result = final_files(store, **kwargs)
            folder = store.run_dir / "solve/final"
            case_pair(folder)
            case, dat = folder / "final.cas.h5", folder / "final.dat.h5"
            (folder / "flow.cas.h5").replace(case)
            (folder / "flow.dat.h5").replace(dat)
            if store.run_dir.name == "second":
                with h5py.File(case, "r+") as h:
                    pts = h["meshes/1/nodes/coords/1"]
                    pts[:, 0] = pts[:, 0] + 0.25
            with h5py.File(dat, "r+") as h:
                del h["settings/Case File"]
                h["settings/Case File"] = [np.bytes_(case.name)]
            path = folder / "reload-receipt.json"
            receipt = json.loads(path.read_bytes())
            receipt.update(
                pair=dict(dimension=2, cell_count=6),
                cas_sha256=sha256_file(case),
                dat_sha256=sha256_file(dat),
            )
            path.write_text(json.dumps(receipt), encoding="utf8")
            return result

        with TemporaryDirectory() as tmp, patch("tests._assessment_run.final_files", side_effect=fields):
            project = prepare_synthetic_project(Path(tmp), "01-mixing-elbow")
            raw = planar_isothermal()
            role = next(iter(raw["topology"]["regions"]))
            raw["topology"]["regions"][role]["zone"] = "volume"
            (project / "project.json").write_text(json.dumps(raw), encoding="utf8")
            rows = {}
            for name, uid in zip("ab", ["first", "second"]):
                root = init_project_run(project, decision="offline test", run_id=uid)["run_dir"]
                store = solve_in(RunStore(root))
                meta = json.loads((store.run_dir / "solve/final/reload-receipt.json").read_bytes())
                rows[name] = dict(
                    state="qualified",
                    run_id=uid,
                    case_sha256=meta["cas_sha256"],
                    data_sha256=meta["dat_sha256"],
                )
            sources = {k: dict(cut=dict(kind="cff", run=".", coord_unit="m", zone="volume")) for k in rows}
            item = dict(
                figure_id="thermal",
                job=dict(
                    analysis=dict(task(), region_role=role), sources=sources, publication=dict(journal="jfm")
                ),
            )

            def publish(damage=False):
                with Publication(
                    store, "study", "study", grant_id=store.get_active_grant()["grant_id"]
                ) as pub:
                    entries = []
                    results = _declared_figures(store, pub, entries, rows, [item])
                    stage_manifest(store, pub, entries, study=True)
                    if damage:
                        (pub.stage / "result/figures/thermal.pairs.csv").write_text(
                            "corrupt", encoding="utf8"
                        )
                    _check_figures(pub, rows, results)
                    pub.commit()

            publish()
            prior = store.get_kv("artifact_group:study")
            self.assertTrue(prior["publication_id"])
            with self.assertRaisesRegex(ValueError, "study_figure_manifest_mismatch"):
                publish(True)
            self.assertEqual(prior, store.get_kv("artifact_group:study"))

    def test_reconstruction_revision(self):
        from omp_fluent_mcp.worker import _deliver
        from pyfluent_mcp_compat.server import OmpMcpServer
        from tests.test_figure_intents import controlled_fixture, intent
        from omp_platform.viz.solve_figures import render_solution
        from omp_platform.post.delivery import verify_figure_bundle

        with TemporaryDirectory() as tmp:
            item = intent("method")
            job = item["job"]
            job.pop("vizspec")
            job.update(
                analysis=dict(
                    kind="reconstruction_effect",
                    field_id="speed",
                    source=dict(run_id="self", observation_id="cut", label="Test"),
                    profile_m=[0.0, 0.25, 2.0, 0.25],
                ),
                publication=dict(journal="nature"),
            )
            store = controlled_fixture(tmp, [item])
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[Path(tmp)])
            context = dict(run_dir=str(store.run_dir))
            server.call_tool("set_workflow_phase", dict(context, layer="deliver"))
            calls = {}

            def call(name, **request):
                calls[name] = server.call_tool(name, dict(context, **request))
                return calls[name]

            terminal = {}
            _deliver(store, terminal, store.verify_spec_snapshot_integrity()["spec"], call)
            self.assertEqual(terminal["delivery"]["status"], "complete", terminal)
            one = calls["figure_render"]
            receipt = json.loads((store.run_dir / "solve/final/reload-receipt.json").read_bytes())
            self.assertTrue(verify_figure_bundle(store, ["method"], receipt))
            job["analysis"]["source"]["label"] = "Changed"
            revision = dict(parent=one["publication_id"], figures=[item], replace=["method"], reason="label")
            two = render_solution(store, "method", None, None, revision=revision)
            self.assertNotEqual(one["publication_id"], two["publication_id"])
            with self.assertRaisesRegex(ValueError, "invalid_figure_revision"):
                render_solution(store, "method", None, None, revision=revision)

    def test_documented_job_shapes(self):
        import re
        from omp_platform.ir.figure_intent import controlled_job
        from omp_platform.viz.analysis import resolve_job

        source = Path(__file__).resolve().parents[1] / "skills/journal-figure/references/analysis.md"
        example, run, study = [
            json.loads(block)
            for block in re.findall(r"```json\s*([\s\S]+?)```", source.read_text(encoding="utf8"))
        ]
        resolve_job(example)
        controlled_job(run["job"])
        controlled_job(study["job"], members=["a", "b"])
        with self.assertRaisesRegex(ValueError, "VIZ_CONTROLLED_SOURCE"):
            controlled_job(study["job"])
