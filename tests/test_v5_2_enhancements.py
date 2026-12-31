"""Public wire, evidence and offline numerical contracts for v5.2."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import anyio
from mcp.client import Client
from mcp.shared.exceptions import MCPError
from mcp.types import ImageContent, TextContent
from PIL import Image

from omp_platform.ir import compile_case_graph
from omp_platform.post import compare_runs
from omp_platform.store import RunStore, sha256_file
from tests.test_v5_ir_v4 import graph
from pyfluent_mcp_compat.server import OmpMcpServer, build_mcp_app
from scripts.check_tool_surface import isolated_stdio
from tests.workstation import isolated_workstation


class Resources(unittest.TestCase):
    def test_public_only(self):
        server = OmpMcpServer(backend_mode="fake", allowed_roots=[Path.cwd()])
        with self.assertRaisesRegex(ValueError, "unknown_resource"):
            server.read_resource("omp://memory/private")
        cards = server.read_resource("omp://memory/index")["cards"]
        self.assertTrue(cards)
        for card in cards:
            self.assertEqual(set(card), {"id", "title", "kind", "layer", "stage"})
            self.assertTrue(card["id"].startswith("omp-public/"))

    def test_render(self):
        from tests.test_pub_figures import planar_run

        async def run(root, run_dir):
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
            async with Client(build_mcp_app(server)) as client:
                await client.call_tool("set_workflow_phase", dict(run_dir=str(run_dir), layer="deliver"))
                result = await client.call_tool("figure_render", dict(run_dir=str(run_dir), figure_id="sample",
                                                preset="sci-single-col", return_image=True))
                self.assertEqual(result.structured_content["status"], "rendered", result.content[0])
                self.assertTrue(result.structured_content["image_attached"])
                self.assertIsInstance(result.content[1], ImageContent)
                self.assertNotIn(result.content[1].data, result.content[0].text)

        with tempfile.TemporaryDirectory() as folder, isolated_workstation(Path(folder)):
            anyio.run(run, Path(folder), planar_run(Path(folder)).run_dir)

    def test_stdio(self):
        async def scenario(client, root):
            uris = {"omp://server/manifest", "omp://schema/case-graph-v4",
                    "omp://memory/index", "omp://profile/host-242"}
            self.assertEqual({r.uri for r in (await client.list_resources()).resources
                              if r.uri.startswith("omp://")}, uris)
            with self.assertRaises(MCPError):
                await client.read_resource("omp://memory/private")
            data = {}
            for uri in sorted(uris):
                data[uri] = json.loads((await client.read_resource(uri)).contents[0].text)
            manifest = data["omp://server/manifest"]
            self.assertEqual(manifest["tool_count"], 31)
            self.assertEqual(manifest["tools"], sorted(t.name for t in (await client.list_tools()).tools))
            self.assertTrue(all(manifest["capabilities"].values()))
            for key in ("skills_digest", "tool_surface_sha256"):
                self.assertRegex(manifest[key], "^[0-9a-f]{64}$")
            self.assertIn("observations", data["omp://schema/case-graph-v4"]["properties"])
            self.assertFalse(data["omp://profile/host-242"]["available"])
            self.assertFalse(data["omp://memory/index"]["available"])  # outside isolated workspace
            png = root / "preview.png"
            Image.new("RGBA", (2048, 512), "blue").save(png)
            path = root / "figure_manifest.json"
            entry = dict(figure_id="sample", image_rel_path=png.name,
                         image_sha256=hashlib.sha256(png.read_bytes()).hexdigest())
            path.write_text(json.dumps(dict(figures=[entry])))
            for args in [dict(figure_path=str(png)), dict(manifest_path=str(path))]:
                result = await client.call_tool("figure_audit", dict(args, return_image=True))
                self.assertFalse(result.is_error, result.content[0])
                text, image = result.content
                self.assertIsInstance(text, TextContent)
                self.assertIsInstance(image, ImageContent)
                self.assertEqual(image.mime_type, "image/png")
                self.assertNotIn(image.data, text.text)
                payload = json.loads(text.text)
                self.assertEqual(payload, result.structured_content)
                self.assertTrue(payload["image_attached"])
                raw = base64.b64decode(image.data, validate=True)
                self.assertEqual(payload["preview_bytes"], len(raw))
                with Image.open(io.BytesIO(raw)) as decoded:
                    self.assertEqual((decoded.format, decoded.mode, decoded.size), ("PNG", "RGB", (1024, 256)))
                    self.assertEqual(payload["preview_size"], list(decoded.size))
                    decoded.verify()
            for options in ({}, {"return_image": False}):
                result = await client.call_tool("figure_audit", dict(figure_path=str(png), **options))
                self.assertEqual(len(result.content), 1)
                self.assertNotIn("image_attached", result.structured_content)
            png.write_bytes(b"corrupt")
            for file in (png, root / "missing.png", root.parent / "outside.png"):
                result = await client.call_tool("figure_audit", dict(figure_path=str(file), return_image=True))
                self.assertEqual(len(result.content), 1)
                self.assertFalse(result.structured_content["image_attached"])
                if file.parent != root:
                    self.assertTrue(result.is_error)

        async def run(root):
            async with Client(isolated_stdio(root)) as client:
                await scenario(client, root)

        with tempfile.TemporaryDirectory() as folder, isolated_workstation(Path(folder)):
            anyio.run(run, Path(folder))


class DemoIdentity(unittest.TestCase):
    def test_baseline(self):
        from demo.pyfluent_cases import load_case_spec, AERO_INPUTS, CASE_ORDER, graph_variants, compile_demo_graph
        identities = {}
        for case in sorted(set(CASE_ORDER) | AERO_INPUTS.keys()):
            for filename in AERO_INPUTS.get(case, ["spec.json"]):
                variants = (graph_variants(case) if filename == "spec.json" else
                            [("default", load_case_spec(case, spec_filename=filename))])
                for variant, spec in variants:
                    graph = compile_demo_graph(case, spec)
                    identities[case, filename, variant] = (graph["physical_sha256"], graph["binding_sha256"])
        self.assertEqual(len({key[0] for key in identities}), 9)
        self.assertEqual(len(identities), 13)
        # Sorted pairs compiled at f515f603b7d8bb1361fb8b3d08c769bc23ac1f53.
        self.assertEqual(hashlib.sha256(json.dumps(sorted(identities.items())).encode()).hexdigest(),
                         "0d5452aec3155998fbdf43fd04cf7432fcc11fb5d46b352fba2537612d7dd2e2")


class RunDiff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = self.make_run("a")

    def make_run(self, name, *, cells=10, speed=3., flow=2., commit=True, raw=None, values=None,
                 legacy=False, stage=None):
        from omp_platform.post.conservation import audit_v4_conservation
        from tests._assessment_run import stage_solution

        raw = graph() if raw is None else raw
        raw["source"].update(sha256=hashlib.sha256(str(cells).encode()).hexdigest(), cell_count=cells)
        raw["boundaries"]["supply"]["values"]["velocity"] = speed
        raw.setdefault("observations", dict(flow=dict(target=dict(kind="boundary", role="exit"),
                                                       field=dict(kind="standard", name="mass-flow-rate"),
                                                       reduction="integral")))
        raw["acceptance"].setdefault("conservation_tolerances", dict(mass=.01))
        snapshot = compile_case_graph(raw)
        store = RunStore(self.root / name)
        store.init_run(decision="offline test")
        path = store.run_dir / "input/spec-snapshot.json"
        path.write_text(json.dumps(snapshot))
        store.anchor_spec_snapshot(spec_sha256=snapshot["spec_sha256"], snapshot_file_sha256=sha256_file(path))
        if commit:
            folder = store.run_dir / "solve/final"
            case, data = folder / "final.cas.h5", folder / "final.dat.h5"
            case.write_bytes(b"case")
            data.write_bytes(b"data")
            fluxes = dict(mass=dict(fluxes=dict(supply=flow, exit=-flow)))
            result = dict(final_verified=True, observations=values if values is not None else {"flow": flow}, fluxes=fluxes,
                          conservation=audit_v4_conservation(snapshot, fluxes))
            receipt = dict(result, finite_ok=True, reloaded=True, cas_sha256=sha256_file(case),
                           dat_sha256=sha256_file(data), stages=[stage or dict(last=dict(values=dict(continuity=1e-6)))])
            path = folder / "reload-receipt.json"
            if legacy:
                receipt.pop("conservation")
            path.write_text(json.dumps(receipt))
            if legacy:
                for file, role in ((case, "final_case"), (data, "final_data"), (path, "reload_receipt")):
                    store.register_artifact(path=file, role=role, producer="cfd_transaction")
            tx, _ = store.begin_transaction(grant_id=store.get_active_grant()["grant_id"],
                                            layer="solve", preview_sha256="P", idempotency_key="run",
                                            request={"patch": {"solve_spec": True}})
            if legacy:
                from tests._assessment_run import legacy_solution

                legacy_solution(store, tx["tx_id"], dict(final_verified=True, source_sha256=raw["source"]["sha256"],
                                                         stages_verified=1))
                return store.run_dir
            stage_solution(store, tx["tx_id"])
            store.finalize_transaction(tx_id=tx["tx_id"], status="committed", readback=dict(
                result, source_sha256=raw["source"]["sha256"], stages_verified=1))
        return store.run_dir

    def assert_entries(self, other, expected):
        result = compare_runs(self.a, other, verify_hashes=True)
        self.assertTrue(result["comparability"]["comparable"], result["comparability"])
        self.assertEqual(result["metrics_diff"]["terminal_residuals"]["continuity"]["delta"], 0.)
        server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
        response = server.call_tool("case_inspect", dict(run_dir=str(self.a), compare_run_dir=str(other),
                                                         verify_hashes=True))
        command = [sys.executable, "-m", "omp_fluent_mcp.cli", "diff", str(self.a), str(other), "--verify-hashes"]
        cli = json.loads(subprocess.run(command, capture_output=True, check=True).stdout)
        for entry, report in (("compare_runs", result), ("CLI", cli), ("MCP", response["comparison"])):
            with self.subTest(entry=entry):
                self.assertEqual(report["metrics_diff"]["observations"]["flow"], expected)
                self.assertEqual(report, result)

    def test_flow_vs_pressure_and_legacy(self):
        from omp_platform.post.report import build_offline_report, check_report_sync

        raw = graph()
        raw["observations"] = dict(flow=self.pressure())
        self.assert_entries(self.make_run("pressure", raw=raw, flow=3.), dict(a=2., b=3., delta=None, rel_delta=None))
        old = self.make_run("legacy", raw=dict(graph(), observations={}), legacy=True, flow=3.)
        self.assertEqual(build_offline_report(old)["status"], "ok")
        self.assert_entries(old, dict(a=2., b=3., delta=None, rel_delta=None))
        self.assertEqual(check_report_sync(old)["status"], "ok")

    @staticmethod
    def pressure(role="exit", **options):
        return dict(dict(target=dict(kind="boundary", role=role), field=dict(kind="standard", name="pressure"),
                         reduction="area-average"), **options)

    def check_pair(self, left, right, comparable, *, stages=(None, None)):
        paths = []
        for raw, value, stage in zip((left, right), (2., 3.), stages, strict=True):
            paths.append(self.make_run(tempfile.mkdtemp(dir=self.root), raw=raw, stage=stage,
                                       values=dict.fromkeys(raw["observations"], value)))
        result = compare_runs(*paths, verify_hashes=True)
        self.assertTrue(result["comparability"]["comparable"], result["comparability"])
        expected = {k: dict(a=2., b=3., delta=1. if k in comparable else None,
                            rel_delta=.5 if k in comparable else None) for k in left["observations"]}
        self.assertEqual(result["metrics_diff"]["observations"], expected)

    def test_mixed_definitions_and_transitive_dependencies(self):
        def derived(expression, dependency, unit="Pa"):
            return dict(target=dict(kind="derived"), field=dict(expression=expression, unit=unit),
                        reduction="value", depends_on=[dependency])

        def spec(other):
            ref = dict(kind="boundary", role="supply" if other else "exit")
            return dict(graph(), observations=dict(
                stable=self.pressure(monitor_tol=.02 if other else .01),
                port=self.pressure("supply" if other else "exit"),
                weight=self.pressure(reduction="mass-average" if other else "area-average"),
                quantile=self.pressure(reduction="quantile", quantile=.95 if other else .5),
                reference=self.pressure(reference_target=ref),
                plane=self.pressure(target=dict(kind="plane", origin_m=[float(other), 0., 0.], normal=[1., 0., 0.])),
                phase=self.pressure(field=dict(kind="cff-svar", name="phase-2/SV_P" if other else "phase-1/SV_P")),
                changed=derived("port", "port"), downstream=derived("changed", "changed"),
                expression=derived("stable+1" if other else "stable", "stable"),
                unit=derived("stable", "stable", "kPa" if other else "Pa"),
                unchanged=derived("stable", "stable")))
        self.check_pair(spec(False), spec(True), {"stable", "unchanged"})

    def test_role_bindings_and_groups(self):
        def spec(other):
            raw = graph()
            raw["boundaries"]["exit"]["zone"] = "other" if other else "out"
            raw["topology"]["entity_groups"] = dict(ports=dict(zones=["in" if other else "out"]))
            raw["observations"] = dict(
                stable=self.pressure("supply"), rebound=self.pressure(),
                group=self.pressure(target=dict(kind="entity_group", role="ports")),
                reference=self.pressure("supply", reference_target=dict(kind="boundary", role="exit")))
            return raw
        self.check_pair(spec(False), spec(True), {"stable"})
        a, b = spec(False), spec(False)
        b["topology"]["regions"]["core"]["zone"] = "changed"
        for raw in (a, b):
            raw["observations"] = dict(region=self.pressure(target=dict(kind="region", role="core"),
                                                            reduction="volume-average"))
        self.check_pair(a, b, set())

    def test_planar_scale_and_pressure_reference_are_selective(self):
        def spec(depth, operating=101325.):
            raw = graph()
            raw["source"].update(dimension=2, two_dim_space="planar", planar_depth=depth, reference_depth_m=1.)
            raw["physics"]["flow"]["operating_pressure_pa"] = operating
            raw["observations"] = dict(pressure=self.pressure(), rate=self.pressure(
                field=dict(kind="standard", name="mass-flow-rate"), reduction="integral"))
            return raw
        base = dict(value=1., unit="m")
        self.check_pair(spec(base), spec(dict(value=1000., unit="mm")), {"pressure", "rate"})
        self.check_pair(spec(base), spec(dict(value=2., unit="m")), {"pressure"})
        self.check_pair(spec(base), spec(base, 100000.), {"rate"})

    def test_force_direction_and_moment_reference(self):
        def spec(other):
            raw = graph()
            raw["reference_values"] = dict(density_kg_m3=1., velocity_m_s=2., area_m2=1., length_m=1.)
            raw["observations"] = dict(
                force=self.pressure(reduction="force-coefficient", direction=[-1. if other else 1., 0., 0.]),
                moment=self.pressure(reduction="moment-coefficient", direction=[0., 0., 1.],
                                     moment_center_m=[float(other), 0., 0.]), stable=self.pressure())
            return raw
        self.check_pair(spec(False), spec(True), {"stable"})
        b = spec(False)
        b["reference_values"]["area_m2"] = 2.
        self.check_pair(spec(False), b, {"stable"})

    def test_transient_support(self):
        def spec(**options):
            raw = graph()
            raw["physics"]["flow"]["time_mode"] = "transient"
            raw["execution"] = dict(stages=[dict(iterations=10, time_step_s=.1, steps=10, transient_monitor=options)])
            raw["observations"] = dict(p=self.pressure())
            return raw
        stage = dict(mode="transient", flow_time_start_s=0., flow_time_end_s=1., steps_completed=10, time_step_s=.1)
        self.check_pair(spec(), spec(), set())  # No recorded time support.
        self.check_pair(spec(), spec(), {"p"}, stages=(stage, stage))
        adapter = dict(mode="transient", steps=10, flow_time_s=1.)
        self.check_pair(spec(), spec(mean_rel_tol=.1), {"p"}, stages=(adapter, adapter))
        self.check_pair(spec(), spec(), set(), stages=(adapter, dict(adapter, flow_time_s=2.)))
        self.check_pair(spec(), spec(burn_in_time_s=.5), set(), stages=(stage, stage))
        self.check_pair(spec(), spec(), set(), stages=(stage, dict(stage, flow_time_end_s=2.)))
        self.check_pair(dict(graph(), observations=dict(p=self.pressure())), spec(), set())
        phase = spec()
        phase["observations"]["p"].update(temporal="phase-average", period_s=.2)
        self.check_pair(spec(), phase, set(), stages=(stage, stage))

    def transient_spec(self, *, steps=10, dt=.1, monitored=False):
        raw = graph()
        raw["physics"]["flow"]["time_mode"] = "transient"
        plan = dict(iterations=10, time_step_s=dt, steps=steps)
        if monitored:
            plan["transient_monitor"] = {}
        raw["execution"] = dict(stages=[plan])
        raw["observations"] = dict(p=self.pressure())
        return raw

    def test_transient_receipt_aliases_and_windows(self):
        stage = dict(mode="transient", flow_time_start_s=0., flow_time_end_s=1., steps_completed=10, time_step_s=.1)
        null = dict(stage, stats_window=None)
        both = dict(stage, flow_time_s=1., steps=10)
        measured = dict(stage, stats_window=dict(window_span_s=.3, active_samples=4))
        for label, left, right, monitored, comparable in (
            ("absent", stage, stage, False, True),
            ("null", null, null, False, True),
            ("mixed", stage, null, False, True),
            ("equal_aliases", both, stage, False, True),
            ("different_time", stage, dict(stage, flow_time_start_s=1., flow_time_end_s=2.), False, False),
            ("same_window", measured, measured, True, True),
            ("actual", measured, dict(stage, stats_window=dict(window_span_s=.4, active_samples=5)), True, False),
            ("missing_window", measured, null, True, False),
        ):
            with self.subTest(receipt=label):
                self.check_pair(self.transient_spec(monitored=monitored), self.transient_spec(monitored=monitored),
                                {"p"} if comparable else set(), stages=(left, right))

        for label, invalid in (
            ("contradictory", dict(both, flow_time_end_s=2.)),
            ("different_count", dict(both, steps_completed=4)),
            ("boolean_time", dict(both, flow_time_end_s=True)),
            ("null_time", dict(both, flow_time_end_s=None)),
            ("float_count", dict(both, steps_completed=10.)),
            ("null_count", dict(both, steps_completed=None)),
        ):
            for side, pair in (("a", (invalid, stage)), ("b", (stage, invalid))):
                with self.subTest(receipt=label, side=side):
                    self.check_pair(self.transient_spec(), self.transient_spec(), set(), stages=pair)

        # Identical malformed records cannot establish a shared time window.
        for stats in ([], {}, {"active_samples": 4}, dict(window_span_s=-.3, active_samples=4),
                      dict(window_span_s=.3, active_samples=True)):
            with self.subTest(stats=stats):
                bad = dict(stage, stats_window=stats)
                self.check_pair(self.transient_spec(monitored=True), self.transient_spec(monitored=True),
                                set(), stages=(bad, bad))

    def test_transient_clock_requires_numbers(self):
        def spec():
            return self.transient_spec(steps=2, dt=1.)

        stage = dict(mode="transient", flow_time_start_s=0., flow_time_end_s=2., steps_completed=2, time_step_s=1.)
        integers = dict(stage, flow_time_start_s=0, time_step_s=1)
        self.check_pair(spec(), spec(), {"p"}, stages=(stage, integers))
        for key, value in (("flow_time_start_s", False), ("time_step_s", True),
                           ("flow_time_start_s", None), ("time_step_s", None)):
            invalid = {**stage, key: value}
            for side, pair in (("a", (invalid, stage)), ("b", (stage, invalid)), ("both", (invalid, invalid))):
                with self.subTest(field=key, value=value, side=side):
                    self.check_pair(spec(), spec(), set(), stages=pair)

    def test_pressure_units_on_frozen_scalar_expressions(self):
        def spec(unit, other):
            def expression(label="StaticPressure", **options):
                return self.pressure(field=dict(expression=label, unit=unit), **options)

            named = dict(portPressure=dict(expression="TotalPressure" if other else "StaticPressure", unit="Pa"))
            return dict(graph(), named_expressions=named, observations=dict(
                p=expression(), reverse=self.pressure(field=dict(expression="StaticPressure",
                                                                  unit="Pa" if other else "kPa")),
                named=expression("portPressure"),
                changed=expression("TotalPressure" if other else "StaticPressure"),
                unknown=self.pressure(field=dict(expression="StaticPressure", unit=None)),
                missing=self.pressure(field=dict(expression="StaticPressure", unit=None if other else "Pa")),
                dimension=self.pressure(field=dict(expression="StaticPressure", unit="kg" if other else "Pa")),
                ref=expression(reference_target=dict(kind="boundary", role="exit" if other else "supply")),
                dependent=dict(target=dict(kind="derived"), field=dict(expression="p", unit="Pa"),
                               reduction="value", depends_on=["p"])))

        left, right = spec("Pa", False), spec("kPa", True)
        a = self.make_run("pa", raw=left, values=dict(dict.fromkeys(left["observations"], 2000.), reverse=2.))
        b = self.make_run("kpa", raw=right, values=dict(dict.fromkeys(right["observations"], 3.), reverse=3000.))
        rows = compare_runs(a, b, verify_hashes=True)["metrics_diff"]["observations"]
        for name in left["observations"]:
            with self.subTest(name=name):
                if name == "p":
                    self.assertEqual(rows[name], dict(a=2000., b=3., delta=1000., rel_delta=.5))
                elif name == "reverse":
                    self.assertEqual(rows[name], dict(a=2., b=3000., delta=1., rel_delta=.5))
                else:
                    self.assertEqual(rows[name], dict(a=2000., b=3., delta=None, rel_delta=None))

    def test_parameter_tolerance_and_zero(self):
        raw = graph()
        raw["acceptance"]["observation_tolerances"] = {"flow": .5}
        other = self.make_run("other", raw=raw, speed=5., flow=3.)
        self.assert_entries(other, dict(a=2., b=3., delta=1., rel_delta=.5))
        zero = self.make_run("zero", flow=0.)
        self.assertEqual(compare_runs(zero, other)["metrics_diff"]["observations"]["flow"],
                         dict(a=0., b=3., delta=3., rel_delta=None))
        (other / "solve/final/final.dat.h5").write_bytes(b"xxxx")
        failed = compare_runs(self.a, other, verify_hashes=True)
        self.assertIn("b:hash_verification_failed", failed["comparability"]["reasons"])
        self.assertEqual(failed["metrics_diff"]["observations"]["flow"], dict(a=2., b=3., delta=None, rel_delta=None))

    def test_comparisons(self):
        b = self.make_run("b", cells=20, flow=3.)
        result = compare_runs(self.a, b, verify_hashes=True)
        self.assertEqual(result["comparability"]["basis"], "same_physics_mesh_study", result["comparability"])
        self.assertEqual(result["mesh_diff"]["cell_count"], dict(a=10, b=20))
        self.assertEqual(result["spec_diff"]["changed_sections"], ["source"])
        self.assertEqual(result["spec_diff"]["changes"][0], dict(path="source.cell_count", a=10, b=20))
        self.assertFalse(result["spec_diff"]["binding_sha256_equal"])
        metrics = result["metrics_diff"]
        self.assertEqual(metrics["observations"]["flow"], dict(a=2., b=3., delta=1., rel_delta=.5))
        self.assertEqual(metrics["terminal_residuals"]["continuity"]["b"], 1e-6)
        self.assertEqual(metrics["conservation"]["mass"], dict(a_error=0., b_error=0.,
                         a_verdict="EVIDENCE-COMPLETE", b_verdict="EVIDENCE-COMPLETE"))
        c = self.make_run("c", speed=5.)
        self.assertEqual(compare_runs(self.a, c)["comparability"]["basis"], "same_mesh_parameter_study")
        self.assertEqual(compare_runs(b, c)["comparability"]["basis"], "general_comparison")
        server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
        args = dict(run_dir=str(self.a), verify_hashes=True)
        self.assertNotIn("comparison", server.call_tool("case_inspect", args))
        self.assertEqual(server.call_tool("case_inspect", dict(args, compare_run_dir=str(b)))["comparison"], result)
        self.assertEqual(server.call_tool("case_inspect", dict(args, compare_run_dir=str(self.root.parent)))["status"],
                         "error")
        command = [sys.executable, "-m", "omp_fluent_mcp.cli", "diff", str(self.a), str(b), "--verify-hashes"]
        proc = subprocess.run(command, capture_output=True, check=True)
        self.assertEqual(json.loads(proc.stdout), result)
        (b / "solve/final/final.dat.h5").write_bytes(b"xxxx")
        failed = subprocess.run(command, capture_output=True)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("b:hash_verification_failed", json.loads(failed.stdout)["comparability"]["reasons"])
        for other in (b, self.make_run("empty", commit=False)):
            decision = compare_runs(self.a, other, verify_hashes=True)["comparability"]
            self.assertFalse(decision["comparable"])
            self.assertEqual(decision["basis"], "unverified_or_incomplete")
        (c / "input/spec-snapshot.json").write_text("{}")
        self.assertFalse(compare_runs(self.a, c)["comparability"]["comparable"])


class RecoveryTrajectory(unittest.TestCase):
    def test_diagnose(self):
        from omp_platform.recovery import RecoveryStateMachine

        with tempfile.TemporaryDirectory() as folder:
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[folder])
            empty = server.call_tool("recovery_diagnose", dict(symptom="stagnation"))["trajectory"]
            self.assertEqual(empty, dict(available=False, recovery_attempts=[], solve_transactions=[],
                                         batch_trend=[], excluded_hypotheses=[]))
            store = RunStore(Path(folder) / "diagnostic")
            store.init_run(decision="test")
            sm = RecoveryStateMachine()
            for i, (before, after) in enumerate([(4., 2.), (2., 2.), (2., 3.)]):
                recovery = dict(current_residual=before, proposed_changes={"momentum": .6-i*.1}, symptom="stagnation")
                sm.evaluate(**recovery)
                tx, _ = store.begin_transaction(layer="recover", idempotency_key=f"r{i}", preview_sha256="P",
                                                request=dict(patch=dict(recovery=recovery)))
                store.finalize_transaction(tx_id=tx["tx_id"], status="rolled_back" if i == 2 else "committed",
                                           checkpoint_ref="ref", readback=dict(after_residual=after))
            store.save_recovery_state(sm.to_dict())
            for i in range(2):
                tx, _ = store.begin_transaction(layer="solve", idempotency_key=f"s{i}", preview_sha256="P", request={})
                batches = [dict(last={"iter": 10}, residual_ratio=3., pathology=[]),
                           dict(last={"iter": 20}, residual_ratio=4., pathology=["unstable"])]
                store.finalize_transaction(tx_id=tx["tx_id"], status="rolled_back", checkpoint_ref="ref",
                                           error=dict(detail="rollback", stages=[dict(batches=batches)]))
            for symptom in ("stagnation", "divergence"):
                payload = server.call_tool("recovery_diagnose", dict(run_dir=str(store.run_dir), symptom=symptom))
                self.assertFalse(payload["persisted"])
                trajectory = payload["trajectory"]
                self.assertEqual([row["trend"] for row in trajectory["recovery_attempts"]],
                                 ["improved", "flat", "worsened"])
                self.assertEqual([row["reason"] for row in trajectory["excluded_hypotheses"]], ["flat", "rolled_back"])
                self.assertEqual(len(trajectory["solve_transactions"]), 2)
                self.assertTrue(trajectory["solve_transactions"][-1]["has_valid_checkpoint"])
                self.assertEqual(trajectory["batch_trend"][-1], dict(iteration=20, batch=None, stage=None,
                                                                     max_residual_ratio=4., pathology_count=1))
            self.assertEqual(store.get_recovery_state()["attempts"], 3)


class DerivedObservations(unittest.TestCase):
    def setUp(self):
        from omp_platform.post import PostOp
        from tests.test_v5_postop_dag import fixture, node, SPEC
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cas, dat = Path(temp.name) / "case.h5", Path(temp.name) / "data.h5"
        fixture(cas, dat)
        self.engine = PostOp(cas, dat, spec=SPEC, chunk_size=3)
        self.nodes = dict(t_a=node("temperature", "min"), t_b=node("temperature", "max"))

    @staticmethod
    def derived(expr, *deps):
        return dict(field=dict(expression=expr), target=dict(kind="derived"), depends_on=list(deps), reduction="value")

    def test_compile_and_execute(self):
        nodes = dict(self.nodes, avg=self.derived("(2*t_a + 3*t_b)/5 - 298.15", "t_a", "t_b"),
                     span=self.derived("maximum(t_a,t_b) - minimum(t_a,t_b)", "t_a", "t_b"),
                     total=self.derived("where(True and span >= 1, avg, 0)", "avg", "span"))
        compiled = compile_case_graph(dict(graph(), observations=nodes))
        result = self.engine.execute(compiled["spec"]["observations"])
        self.assertAlmostEqual(result["avg"], 2.95)
        self.assertEqual(result["span"], 1.)
        self.assertEqual(result["total"], result["avg"])
        for deps in (["missing"], ["avg"], ["total"]):
            nodes["avg"]["depends_on"] = deps
            with self.assertRaises(ValueError):
                compile_case_graph(dict(graph(), observations=nodes))

    def test_conditions(self):
        from tests.test_v5_postop_dag import node
        for expr, expected in [
                ("where((x > 0.2) & (x < 0.8), temperature, 0.0)", 150.5),
                ("where(0.2 < x < 0.8, temperature, 0.0)", 150.5),
                ("where((x <= 0.8) | (x >= 1), 1., 0.)", 1.),
                ("where(not (temperature == 300.5 or x > 1.), 1., 0.)", .25),
                ("where(temperature != 301.5, 1., 0.)", .5),
                ("where(temperature > 301, 1., 0.)", .5)]:
            with self.subTest(expr=expr):
                spec = compile_case_graph(dict(graph(), observations=dict(window=node(dict(expression=expr)))))
                self.assertAlmostEqual(self.engine.execute(spec["spec"]["observations"])["window"], expected)

    def test_invalid(self):
        from tests.test_v5_postop_dag import node
        for expr in ["__import__(x)", "t_a.real", "t_a[0]", "t_a > 0", "True", "True+1",
                     "where(t_a>0, True, False)", "sqrt(t_a, out=t_a)", "minimum(t_a,t_a,t_a)",
                     "where(True,t_a)", "1e309", "foo(t_a)", "lambda: 1", "[i for i in t_a]"]:
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                self.engine.execute(dict(self.nodes, bad=self.derived(expr, "t_a")))
        with self.assertRaises(ValueError):
            self.engine.execute(dict(mask=node(dict(expression="temperature > 300"))))
        with self.assertRaisesRegex(ValueError, "undeclared_dependency"):
            self.engine.execute(dict(self.nodes, bad=self.derived("t_a + t_b", "t_a")))
        with self.assertRaisesRegex(ValueError, "scalar_dependency_required"):
            self.engine.execute(dict(sample=node(op="sample"), bad=self.derived("sample + 1", "sample")))
        for invalid in (node(op="value"), self.derived("1"), dict(self.derived("t_a", "t_a"), per_zone=True),
                        dict(self.derived("t_a", "t_a"), reduction="min"),
                        dict(self.derived("t_a", "t_a"), temporal="fft")):
            with self.assertRaises(ValueError):
                compile_case_graph(dict(graph(), observations=dict(self.nodes, bad=invalid)))
