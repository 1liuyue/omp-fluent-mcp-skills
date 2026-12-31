"""Offline physics contracts and native MCP stdio regression tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import anyio
from mcp.client import Client
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PromptReference, ResourceTemplateReference

from omp_platform.physics import evaluate_physics_sanity, operating_scales
from pyfluent_mcp_compat.resources import complete_argument
from pyfluent_mcp_compat.server import OmpMcpServer
from scripts.check_tool_surface import isolated_stdio

POINT = dict(velocity_m_s=2, length_m=1, density_kg_m3=1, viscosity_pa_s=0.002)
THERMAL = dict(area_m2=0.5, specific_heat_j_kg_k=1000, thermal_conductivity_w_m_k=1, heat_load_w=-2000)
POROUS = dict(flow_length_m=3, viscous_resistance_1_m2=1000, inertial_resistance_1_m=3)


class Sanity(unittest.TestCase):
    def setUp(self):
        self.server = OmpMcpServer(backend_mode="fake", allowed_roots=[])

    def check(self, **options):
        result = self.server.call_tool("physics_check", {**POINT, **options})
        self.assertEqual(result["status"], "ok", result)
        return result

    def test_laminar_porous_and_first_law(self):
        result = self.check(**THERMAL, **POROUS, target_yplus=2)
        self.assertNotIn("plausibility", result)
        self.assertEqual(result["scales"], operating_scales(**POINT, target_yplus=2, area_m2=0.5,
                                                           specific_heat_j_kg_k=1000, thermal_conductivity_w_m_k=1))
        env = result["envelope"]
        self.assertIs(env["advisory_only"], True)
        self.assertEqual(env["evidence_role"], "order_of_magnitude_sanity_only")
        self.assertEqual(env["dimensionless"], dict(residence_time_s=1.5, peclet=2000))
        models = env["correlations"]
        pipe = models["internal_pressure_drop"]
        self.assertEqual(pipe["regime"], "laminar")
        self.assertAlmostEqual(pipe["friction_factor"], 0.064)
        self.assertAlmostEqual(pipe["nominal_pa"], 0.384)
        porous = models["porous_pressure_drop"]
        self.assertEqual((porous["viscous_pa"], porous["inertial_pa"], porous["viscous_fraction"]), (12, 18, 0.4))
        self.assertEqual((porous["low_pa"], porous["nominal_pa"], porous["high_pa"]), (9, 30, 90))
        thermal = models["bulk_thermal_balance"]
        self.assertIs(thermal["first_law_exact"], True)
        self.assertEqual(thermal["delta_t_bulk_k"], -2)
        h = models["internal_convection"]
        self.assertEqual((h["nusselt_low"], h["nusselt_nominal"], h["nusselt_high"]), (3.66, 4, 4.36))
        self.assertAlmostEqual(h["low_w_m2_k"], 1.464)
        self.assertAlmostEqual(h["high_w_m2_k"], 13.08)

    def test_turbulent_haaland_gnielinski_and_fallback(self):
        conditions = dict(velocity_m_s=20, roughness_m=0.001, flow_length_m=3)
        models = self.check(**conditions, **THERMAL)["envelope"]["correlations"]
        pipe = models["internal_pressure_drop"]
        self.assertEqual(pipe["regime"], "turbulent")
        self.assertAlmostEqual(pipe["friction_factor"], 0.03217489474)
        self.assertAlmostEqual(pipe["nominal_pa"], 19.304936844)
        h = models["internal_convection"]
        self.assertEqual(h["correlation"], "Gnielinski")
        self.assertAlmostEqual(h["nominal_w_m2_k"], 49.14368551)
        fallback = self.check(**conditions, **dict(THERMAL, thermal_conductivity_w_m_k=10))
        h = fallback["envelope"]["correlations"]["internal_convection"]
        self.assertEqual(h["correlation"], "Dittus-Boelter")
        self.assertTrue(h["correlation_applicability_warning"])

    def test_transition_and_model_warnings(self):
        args = dict(THERMAL, velocity_m_s=5, flow_length_m=3, speed_of_sound_m_s=10, delta_density_kg_m3=-0.2,
                    delta_temperature_k=-0.25, time_step_s=0.3, cell_size_m=0.1)
        result = self.check(**args)
        dims = result["envelope"]["dimensionless"]
        for key, expected in dict(peclet=5000, grashof=490500, rayleigh=981000, eckert=0.1, brinkman=0.2,
                                  boussinesq_ratio=0.2, advective_cfl=15, acoustic_cfl=45, residence_time_s=0.6).items():
            self.assertAlmostEqual(dims[key], expected, msg=key)
        models = result["envelope"]["correlations"]
        pipe = models["internal_pressure_drop"]
        self.assertEqual(pipe["regime"], "transitional")
        self.assertAlmostEqual(pipe["low_pa"], 0.48)
        self.assertAlmostEqual(pipe["high_pa"], 5 * 37.5 * 0.0471284936435)
        h = models["internal_convection"]
        self.assertEqual(h["regime"], "transitional")
        self.assertLessEqual(h["nusselt_low"], 3.66)
        self.assertGreater(h["nusselt_high"], 4.36)
        self.assertEqual({row["code"] for row in result["warnings"]}, {
            "compressible_flow", "boussinesq_invalid", "viscous_heating_significant",
            "high_advective_cfl", "explicit_cfl_exceeded", "transitional_regime"})
        for row in result["warnings"]:
            self.assertIn(row["severity"], ("critical", "warning"))
            self.assertTrue({"metric", "value", "threshold", "message"} <= row.keys())
        self.assertEqual(self.check(roughness_m=0.5)["warnings"][0]["code"], "roughness_exceeds_diameter")
        self.assertEqual(self.check(time_step_s=0.5, cell_size_m=1, delta_density_kg_m3=0.1)["warnings"], [])

    def test_observations_and_precedence(self):
        def audit(**observations):
            return self.check(**THERMAL, **POROUS, **observations)["plausibility"]

        ok = audit(observed_delta_p_pa=30.384, observed_delta_t_k=-1.5, observed_htc_w_m2_k=4)
        self.assertEqual(ok["overall_status"], "plausible")
        self.assertEqual([c["status"] for c in ok["checks"]], ["plausible"] * 3)
        dp = next(c for c in ok["checks"] if c["metric"] == "observed_delta_p_pa")
        self.assertAlmostEqual(dp["low"], 9.192)
        self.assertAlmostEqual(dp["high"], 91.92)
        for value in (-20, 2):
            self.assertEqual(audit(observed_delta_t_k=value, observed_delta_p_pa=-1)["overall_status"],
                             "first_law_violation")
        for value in (-1, 30000, 0.1):
            self.assertEqual(audit(observed_delta_p_pa=value, observed_htc_w_m2_k=20)["overall_status"],
                             "warning_order_of_magnitude")
        for field, value in (("observed_delta_p_pa", 100), ("observed_htc_w_m2_k", 20)):
            self.assertEqual(audit(**{field: value}, observed_delta_t_k=-2)["overall_status"], "borderline")
        self.assertEqual(audit(observed_htc_w_m2_k=0)["overall_status"], "warning_order_of_magnitude")
        missing = self.check(observed_delta_t_k=1, observed_delta_p_pa=1, observed_htc_w_m2_k=1)["plausibility"]
        self.assertEqual(missing["overall_status"], "not_evaluable")
        self.assertEqual([c["status"] for c in missing["checks"]], ["not_evaluable"] * 3)
        zero = self.check(**dict(THERMAL, heat_load_w=0), observed_delta_t_k=0)
        self.assertEqual(zero["plausibility"]["overall_status"], "not_evaluable")

    def test_numeric_rejection_and_overflow(self):
        scales = operating_scales(**POINT)
        self.assertIsNone(evaluate_physics_sanity(scales, **POINT)["plausibility"])
        for key in (*POINT, *THERMAL, *POROUS, "roughness_m", "gravity_m_s2", "delta_density_kg_m3",
                    "speed_of_sound_m_s", "delta_temperature_k", "time_step_s", "cell_size_m",
                    "observed_delta_p_pa", "observed_delta_t_k", "observed_htc_w_m2_k"):
            for bad in (True, float("inf"), float("nan")):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    evaluate_physics_sanity(scales, **{**POINT, key: bad})
        for change in (dict(velocity_m_s=1e300), dict(velocity_m_s=1e-300), dict(area_m2=1e308),
                       dict(flow_length_m=1e308), dict(time_step_s=1e308, cell_size_m=1),
                       dict(roughness_m=-1), dict(heat_load_w=True), dict(observed_htc_w_m2_k=-1)):
            with self.subTest(change=change):
                result = self.server.call_tool("physics_check", dict(POINT, **change))
                self.assertEqual((result["status"], result["error_code"]), ("error", "invalid_arguments"))
                self.assertNotIn("scales", result)

    def test_sanity_cli(self):
        def invoke(*args, stdin=""):
            return subprocess.run([sys.executable, "-m", "omp_fluent_mcp.cli", "sanity-check", *args],
                                  input=stdin, capture_output=True, encoding="utf-8", timeout=30)

        point = dict(POINT, **THERMAL, observed_delta_t_k=2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "point.json"
            path.write_text(json.dumps(point), encoding="utf-8")
            for proc in (invoke("--input", str(path)), invoke(stdin=json.dumps(point))):
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), self.check(**point))
        for bad in ('{"k":1,"k":2}', json.dumps(dict(point, roughness_m=-1))):
            proc = invoke(stdin=bad)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(json.loads(proc.stdout)["error_code"], "invalid_arguments")

    def test_nine_demo_identities(self):
        from tests.test_v5_2_enhancements import DemoIdentity
        DemoIdentity("test_baseline").test_baseline()


RUN = dict(project_slug="alpha", run_id="r1")
PROMPT_CASES = {
    "frame_new_simulation": (dict(input_path="inputs", goal="Check flow"),
                             ["omp://schema/case-graph-v4", "omp://memory/index", "env_probe", "case_discover",
                              "physics_check", "spec_compose", "create_run"]),
    "audit_run_evidence": (RUN, ["omp://project/alpha/run/r1/" + part for part in ("summary", "residuals", "spec")]
                           + ["case_inspect(verify_hashes=true)", "flux_audit", "validation_audit"]),
    "diagnose_solver_failure": (dict(RUN, symptom="Divergence"),
                                ["omp://project/alpha/run/r1/residuals", "solve_monitor", "recovery_diagnose",
                                 'memory_query(mode="pitfalls")']),
    "compare_two_runs": (dict(run_a="runs/a", run_b="runs/b"),
                         ["case_inspect", "compare_run_dir=run_b", "verify_hashes=true", "figure_audit", "return_image=true"]),
    "prepare_journal_figure": (dict(RUN, figure_goal="Compare contours"),
                               ["S7", "4-Pass", "figure_render", "figure_audit", "return_image=true"]),
}


class Wire(unittest.TestCase):
    def test_offline_prompts_and_closed_scope(self):
        self.assertEqual({p["name"] for p in OmpMcpServer.list_prompts()}, set(PROMPT_CASES))
        for name, (args, tokens) in PROMPT_CASES.items():
            body = OmpMcpServer.get_prompt(name, args)["messages"][0]["content"]["text"]
            for token in tokens:
                self.assertIn(token, body)
        for value in ("", "  ", "a" * 501, "text\nmore", "\x00", "a\tb"):
            with self.assertRaises(ValueError):
                OmpMcpServer.get_prompt("compare_two_runs", dict(run_a=value, run_b="b"))
        self.assertEqual(complete_argument([], "ref/prompt", "audit_run_evidence", "project_slug", ""), ([], False))

    def test_prompts_and_manifest(self):
        async def scenario(root):
            async with Client(isolated_stdio(root)) as client:
                prompts = (await client.list_prompts()).prompts
                self.assertCountEqual([p.name for p in prompts], PROMPT_CASES.keys())
                for prompt in prompts:
                    args, tokens = PROMPT_CASES[prompt.name]
                    self.assertEqual({arg.name for arg in prompt.arguments if arg.required}, set(args))
                    response = await client.get_prompt(prompt.name, args)
                    self.assertEqual(response.messages[0].role, "user")
                    for token in tokens:
                        self.assertIn(token, response.messages[0].content.text)
                for key in RUN:
                    for bad in ("../etc", "a\nb", "a\x00b"):
                        with self.assertRaises(MCPError) as caught:
                            await client.get_prompt("audit_run_evidence", {**RUN, key: bad})
                        self.assertEqual(caught.exception.code, INVALID_PARAMS)
                manifest = json.loads((await client.read_resource("omp://server/manifest")).contents[0].text)
                self.assertEqual(manifest["tool_count"], 31)
                caps = manifest["capabilities"]
                self.assertIs(caps["prompts"], True)
                self.assertEqual(caps["prompt_count"], 5)
                self.assertIs(caps["completions"], True)

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(scenario, Path(tmp))

    def test_completions_confined_and_truncated(self):
        async def scenario(root):
            async with Client(isolated_stdio(root)) as client:
                async def complete(ref, name, value="", **context):
                    response = await client.complete(ref, dict(name=name, value=value), context)
                    return response.completion.values, response.completion.has_more

                template = ResourceTemplateReference(uri="omp://project/{slug}/runs")
                prompt = PromptReference(name="audit_run_evidence")
                self.assertEqual(await complete(template, "slug", "al"), (["alpha", "alpine"], False))
                self.assertEqual(await complete(prompt, "project_slug", "alph"), (["alpha"], False))
                self.assertEqual(await complete(template, "run_id", slug="alpha"), ([], False))
                self.assertEqual(await complete(prompt, "run_id"), ([], False))
                self.assertEqual(await complete(prompt, "run_id", project_slug="../outside"), ([], False))
                self.assertEqual(await complete(prompt, "run_id", project_slug="alpha"), (["r1", "r2", "x"], False))
                self.assertEqual(await complete(prompt, "run_id", project_slug="alpine"), (["other"], False))
                for part in ("summary", "residuals", "spec"):
                    ref = ResourceTemplateReference(uri="omp://project/{slug}/run/{run_id}/" + part)
                    self.assertEqual(await complete(ref, "run_id", "r", slug="alpha"), (["r1", "r2"], False))
                values, more = await complete(template, "slug", "batch")
                self.assertEqual(values, [f"batch{i:03d}" for i in range(100)])
                self.assertIs(more, True)

        def link(target, path):
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(target), str(path))
            else:
                path.symlink_to(target, target_is_directory=True)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            projects = root / "projects"
            runs = projects / "alpha/runs"
            outside = Path(tmp) / "outside"
            for path in (runs / "x", runs / "r2", runs / "r1", projects / "alpine/runs/other", outside):
                (path / ".evidence").mkdir(parents=True)
                (path / ".evidence/state.db").touch()
            (runs / "r3").mkdir()
            (runs / "r4").mkdir()
            link(outside / ".evidence", runs / "r4/.evidence")
            link(outside, runs / "r5")
            link(outside, projects / "alias")
            (projects / "al invalid").mkdir()
            for i in reversed(range(101)):
                (projects / f"batch{i:03d}").mkdir()
            anyio.run(scenario, root)

    def test_native_fd_and_python_noise_stay_on_stderr(self):
        script = r'''
import os
from pyfluent_mcp_compat.server import build_mcp_app
app = build_mcp_app()

@app.tool()
def noise_probe() -> str:
    os.write(1, b"RAW C STDOUT NOISE\n")
    print("PYTHON STDOUT NOISE", flush=True)
    return "probe completed"

app.run(transport="stdio")
'''
        async def scenario(root, errlog):
            params = isolated_stdio(root)
            params.args = ["-B", "-c", script]
            errors = []

            async def observe(message):
                if isinstance(message, Exception):
                    errors.append(message)

            async with Client(stdio_client(params, errlog=errlog), message_handler=observe) as client:
                tools = (await client.list_tools()).tools
                self.assertEqual(len(tools), 32)
                probe = await client.call_tool("noise_probe", {})
                self.assertFalse(probe.is_error)
                self.assertEqual(probe.content[0].text, "probe completed")
                response = await client.call_tool("physics_check", dict(POINT, **THERMAL, observed_delta_t_k=-2))
                self.assertFalse(response.is_error)
                self.assertEqual(response.structured_content["scales"]["reynolds"], 1000)
                self.assertEqual(response.structured_content["plausibility"]["overall_status"], "plausible")
            self.assertEqual(errors, [])

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "stderr.txt"
            with log.open("w", encoding="utf-8") as errlog:
                anyio.run(scenario, Path(tmp), errlog)
            lines = log.read_text(encoding="utf-8").splitlines()
            self.assertIn("RAW C STDOUT NOISE", lines)
            self.assertIn("PYTHON STDOUT NOISE", lines)
