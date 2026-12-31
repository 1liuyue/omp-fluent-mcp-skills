"""Field-level contracts for the v4 compiler, Fluent adapter and RunStore."""
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from demo.pyfluent_cases import CASE_ORDER, AERO_INPUTS, compile_demo_graph, graph_variants
from omp_platform.ir import compile_case_graph
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.spec_identity import canonical_digest
from omp_platform.store import ingest_external_run
from pyfluent_mcp_compat.fluent242.adapter import _Native, tier1_settings
from pyfluent_mcp_compat.fluent242.tier2_apply import _same
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_task_admission import TaskProject
from tests.test_v5_b4_integration import spec


def domain(space="planar"):
    raw = spec(dict(rel_path="inputs/geometry/grid.msh", sha256="a"*64))
    if space:
        raw["source"].update(dimension=2, two_dim_space=space)
        if space == "planar":
            raw["source"].update(planar_depth_m=1., reference_depth_m=1.)
    return raw


class Compiler(unittest.TestCase):
    def test_frozen_identities(self):
        rows = []
        for key in (*CASE_ORDER, *AERO_INPUTS):
            graph = compile_demo_graph(key, next(graph_variants(key))[1])
            rows.append([graph[k + "_sha256"] for k in ("physical", "binding", "spec")])
        self.assertEqual(len(rows), 9)
        # Digest of the ordered primary identities at e5e32cc.
        self.assertEqual(canonical_digest(rows), "d8c314808448406ab51ec9cfdc499c60d604cef709ff559b345d83420a745d11")

    def test_dimension_and_expression_closure(self):
        ref = dict(kind="expression", name="coef")
        for space, field in product(("planar", "axisymmetric", None),
                                    ("viscous_resistance", "inertial_resistance")):
            with self.subTest(space=space, field=field):
                raw = domain(space)
                porous = dict(viscous_resistance_m2=[1., 2., 0.], inertial_resistance_m=[1., 2., 0.])
                raw["topology"]["regions"]["core"]["porous"] = porous
                axis = next(v for k, v in porous.items() if k.startswith(field))
                axis[1] = ref
                with self.assertRaisesRegex(ValueError, "unknown named expression"):
                    compile_case_graph(raw)
                raw["named_expressions"] = dict(coef=dict(expression="2"))
                for z in (0., 1., ref, None):
                    axis[2:] = [] if z is None else [z]
                    if space and z not in (0., None):
                        with self.assertRaisesRegex(ValueError, "nonzero_2d_z_resistance"):
                            compile_case_graph(raw)
                    elif not space and z is None:
                        with self.assertRaises(ValueError):
                            compile_case_graph(raw)
                    else:
                        settings = tier1_settings(compile_case_graph(raw)["spec"])
                        values, = [v for p, v in settings if p[-1] == field]
                        expected = [1., "coef"] + ([] if space else ["coef" if z == ref else z])
                        self.assertEqual(values, [dict(option="value", value=v) for v in expected])

    def test_planar_readback_rejects_spurious_components(self):
        driver = _Native(Mock(), "host")
        driver.spec = compile_case_graph(domain())["spec"]
        path = "cell.porous_zone.viscous_resistance"
        driver.addresses = {path: tuple(path.split("."))}
        node = driver.session.settings.cell.porous_zone.viscous_resistance
        expected = [dict(option="value", value=1.), dict(option="value", value="coef")]
        for z in (0., False, 1e-18, "coef"):
            node.get_state.return_value = expected + [dict(option="value", value=z)]
            self.assertEqual(_same(expected, driver.read(path)), type(z) is float and z == 0.)

    def test_numeric_readback(self):
        self.assertTrue(_same(10/48, .2083333333333333))
        self.assertTrue(_same(1, 1.0))
        for a, b in ((.2083333333, .20833334), (0., 1e-6), (1., 1.000000001), (1, True),
                     (float("nan"), float("nan")), (float("inf"), float("inf")), (10**18, 10**18+1)):
            self.assertFalse(_same(a, b))

    def test_inactive_or_unknown_relaxation(self):
        for name, value in (("mom", .1), ("pressure", 0), ("density", 1.01), ("temperature", .9),
                            ("k", .5), ("turb_viscosity", .7), ("vof", 1.), ("radiation", .1),
                            ("species_x", .5), ("species", .2)):
            raw = domain()
            raw["execution"]["under_relaxation"] = {name: value}
            with self.subTest(name=name), self.assertRaises(ValueError):
                compile_case_graph(raw)
        for suffix in ("implicit", "explicit"):
            raw["physics"]["flow"].update(solver="density-based-" + suffix, compressible=True)
            raw["physics"]["thermal"]["enabled"] = True
            raw["execution"]["under_relaxation"] = {"pressure": .4}
            with self.assertRaisesRegex(ValueError, "under_relaxation_requires_pressure_based"):
                compile_case_graph(raw)

    def test_relaxation_partial_writes(self):
        for model in ("do", "p1"):
            raw = domain()
            raw["physics"].update(thermal=dict(enabled=True), turbulence="sst-k-omega", radiation=model,
                                  species=dict(enabled=True, components=["a", "b"]))
            raw["execution"]["under_relaxation"] = dict(momentum=.5, body_force=.6, turb_viscosity=.7,
                                                         temperature=.9, species_a=.1, radiation=.3, omega=.4)
            frozen = compile_case_graph(raw)["spec"]
            paths = {p: v for p, v in tier1_settings(frozen) if "under_relaxation" in p}
            expected = {"mom": .5, "body-force": .6, "turb-viscosity": .7, "temperature": .9,
                        "a": .1, model: .3, "omega": .4}
            self.assertEqual(paths, {("solution", "controls", "under_relaxation", k): v for k, v in expected.items()})
            driver = _Native(Mock(), "host")
            driver.check = Mock()
            driver.spec = frozen
            driver.addresses = {".".join(p): p for p in paths}
            state = dict.fromkeys(expected, 1.) | {"pressure": .25}
            group = driver.session.settings.solution.controls.under_relaxation
            group.get_state.side_effect = state.copy
            group.set_state.side_effect = state.update
            for path in driver.addresses:
                driver.write(path, paths[driver.addresses[path]])
                self.assertEqual(driver.read(path), expected[path.split(".")[-1]])
            self.assertEqual(state, expected | {"pressure": .25})

    def test_phase_relaxation(self):
        raw = domain()
        raw["materials"]["other"] = raw["materials"]["air"]
        raw["physics"]["multiphase"] = dict(model="vof", phases=["air", "other"])
        raw["execution"]["under_relaxation"] = dict(vof=.4)
        settings = dict(tier1_settings(compile_case_graph(raw)["spec"]))
        self.assertEqual(settings["solution", "controls", "under_relaxation", "mp"], .4)


class Evidence(unittest.TestCase):
    def test_closed_mass_requires_explicit_evidence(self):
        raw = domain()
        marker = dict(fluxes={}, closed_domain=True)

        def verdict(row):
            graph = compile_case_graph(raw)
            return audit_v4_conservation(graph, {"mass": row})["overall_verdict"]
        self.assertEqual(verdict(marker), "UNKNOWN")
        self.assertEqual(verdict(dict(marker, fluxes=dict(supply=1., exit=-1.))), "UNKNOWN")
        self.assertEqual(verdict(dict(fluxes={})), "UNKNOWN")
        raw.update(boundaries=dict(shell=dict(kind="wall", zone="outer")), observations={})
        driver = _Native(None, "host")
        driver.spec = compile_case_graph(raw)["spec"]
        self.assertEqual(driver.boundary_rates(Mock())["mass"], marker)
        self.assertEqual(verdict(marker), "EVIDENCE-COMPLETE")
        for row in ({}, {"fluxes": {}}, dict(marker, closed_domain=1), dict(marker, storage=0.)):
            self.assertEqual(verdict(row), "UNKNOWN")
        raw["acceptance"]["relative_tolerances"] = {"mass": .01}
        self.assertEqual(verdict(marker), "UNKNOWN")
        raw["acceptance"]["relative_tolerances"] = {}
        raw["physics"]["flow"]["time_mode"] = "transient"
        self.assertEqual(verdict(marker), "UNKNOWN")
        raw["physics"]["flow"]["time_mode"] = "steady"
        raw["sources"] = dict(injection=dict(kind="mass", region="core", value=1.))
        self.assertEqual(verdict(marker), "UNKNOWN")

    def test_scalar_source_integrals(self):
        raw = domain()
        raw["physics"].update(thermal=dict(enabled=True), species=dict(enabled=True, components=["a", "b"]))
        raw["named_expressions"] = dict(q=dict(expression="1+x/1[m]"))
        raw["sources"] = {k: dict(kind=k, region="core", value=dict(kind="expression", name="q"))
                          for k in ("energy", "mass", "species")}
        raw["sources"]["species"]["species"] = "a"
        raw["sources"]["uniform"] = dict(region="core", kind="energy", value=3.)
        raw["observations"] = {}
        graph = compile_case_graph(raw)
        driver = _Native(None, "host")
        driver.spec = graph["spec"]
        driver.contacts = {}
        driver.series = {}
        measured = 4.25

        def report(group, kind, zones, control, field=None):
            if group == "volume":
                self.assertEqual(zones, ["volume"])
                if kind == "volume-zonevol":
                    return 2.
                self.assertEqual((kind, field), ("volume-integral", "expr:q"))
                return measured
            return .5

        driver.report = report
        _, balances = driver.sample(graph, Mock())
        self.assertEqual(balances["mass"]["sources"], {"mass": 4.25})
        self.assertEqual(balances["energy"]["sources"], {"energy": 4.25, "uniform": 6.})
        self.assertEqual(balances["species-mass"]["a"]["sources"], {"species": 4.25})
        self.assertNotIn("sources", balances["species-mass"]["b"])
        graph["spec"]["acceptance"]["conservation_tolerances"]["species-mass"] = 10.
        checks = audit_v4_conservation(graph, balances)["checks"]
        self.assertEqual(checks["species-mass"]["residuals"], {"a": 4.75, "b": .5})
        balances["species-mass"]["b"]["sources"] = {"species": 4.25}
        checks = audit_v4_conservation(graph, balances)["checks"]
        self.assertEqual(checks["species-mass"]["verdict"], "UNKNOWN")
        for measured in (None, float("inf"), False):
            with self.assertRaisesRegex(ValueError, "expression_source_integration_unsupported:mass"):
                driver.boundary_rates(Mock())

    def test_refresh_existing_index(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root/"project.json").write_text("{}")
        runs = root/"runs"
        runs.mkdir()
        (runs/"INDEX.md").write_text("stale")
        case = root/"external.cas"
        case.write_bytes(b"external")
        result = ingest_external_run(runs/"newrun", cas_path=case)
        self.assertEqual((result["ok"], result["status"], result["audit"]["issue_count"]), (True, "ok", 0))
        self.assertIn("newrun", (runs/"INDEX.md").read_text(encoding="utf-8"))


class Batches(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.driver = _Native(Mock(), "host")
        self.driver.directory = self.root
        self.control = Mock(tx_id="tx")
        self.stage = dict(iterations=25, batch_iterations=10)
        self.counts = []
        self.mode = ""
        session = self.driver.session.settings

        def start(file_name):
            self.log = Path(file_name)

        def iterate(iter_count):
            first = sum(self.counts)
            self.counts.append(iter_count)
            converged = first and self.mode == "converge"
            count = 2 if converged else iter_count
            rows = ["iter continuity x-velocity time/iter"]
            rows.extend(f"{first+i} 2e-3 1e-4 0:00:00 {iter_count-i}" for i in range(1, count+1))
            if self.mode == "warning":
                rows.append("temperature limited")
            if converged:
                rows.append(f"! {first+count} solution is converged")
            if first and self.mode == "fail":
                rows.append("Cortex received a fatal signal")
            self.log.write_text("\n".join(rows))
        session.file.start_transcript.side_effect = start
        session.solution.run_calculation.iterate.side_effect = iterate

    def test_single_batch_compatibility(self):
        result = self.driver.advance(dict(iterations=5, batch_iterations=5), self.control)
        self.assertEqual(self.counts, [5])
        self.assertNotIn("batches", result)

    def test_warnings_accumulate(self):
        self.mode = "warning"
        result = self.driver.advance(self.stage, self.control)
        self.assertEqual(result["pathology"]["temperature_limited"]["count"], 3)
        self.assertEqual(result["stop"], "iteration_limit")
        self.assertEqual([b["completed"] for b in result["batches"]], [10, 10, 5])

    def test_bounded_default(self):
        result = self.driver.advance(dict(iterations=201), self.control)
        self.assertEqual(self.counts, [100, 100, 1])
        self.assertEqual(result["completed"], 201)

    def test_interrupt(self):
        def check():
            if self.counts:
                raise InterruptedError
        self.control.side_effect = check
        with self.assertRaises(InterruptedError):
            self.driver.advance(self.stage, self.control)
        self.assertEqual(self.counts, [10])

    def test_convergence(self):
        self.mode = "converge"
        result = self.driver.advance(self.stage, self.control)
        self.assertEqual(self.counts, [10, 10])
        self.assertEqual((result["completed"], result["last"]["iter"], result["stop"]), (12, 12, "converged"))

    def test_fatal(self):
        self.mode = "fail"
        with self.assertRaises(ValueError):
            self.driver.advance(self.stage, self.control)
        self.assertEqual(self.counts, [10, 10])


class WorkerProgress(TaskProject, unittest.TestCase):
    def test_real_job_publishes_each_batch(self):
        from omp_fluent_mcp.worker import process_job
        from tests._demo_fixtures import sdk_flow_spec
        from tests.test_b5_production import BoundProduction

        client = OmpMcpServer(allowed_roots=[self.root])
        raw = sdk_flow_spec()
        raw["execution"]["stages"] = [dict(iterations=25, batch_iterations=10)]
        with patch("tests._demo_fixtures.sdk_flow_spec", return_value=raw):
            store, sdk, _ = BoundProduction.live_sdk(self)
        seen = []

        def iterate(*, iter_count):
            first = sum(seen)
            if first:
                result = client.call_tool("solve_monitor", dict(run_dir=str(store.run_dir)))
                self.assertEqual(result["solve_job"]["state"], "running")
                self.assertEqual(result["diagnosis"]["iteration"], first)
                self.assertEqual(result["diagnosis"]["state"], "monitoring")
                self.assertEqual(result["solve_job"]["latest"]["residuals"]["continuity"], .002)
            seen.append(iter_count)
            rows = ["iter continuity x-velocity y-velocity z-velocity time/iter"]
            rows.extend(f"{first+i} 2e-3 3e-4 4e-4 5e-4 0:00:00 {iter_count-i}" for i in range(1, iter_count+1))
            sdk.output.write_text("\n".join(rows))

        sdk.settings.solution.run_calculation.iterate = iterate
        self.cli("solve", "submit", store.run_dir)
        result = process_job(store.run_dir)
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(seen, [10, 10, 5])
        self.assertEqual(store.get_kv("solve_job")["latest"]["iteration"], 25)
