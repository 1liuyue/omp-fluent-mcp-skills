"""Offline policy, real stdio wire and evidence contracts for v5.3."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import anyio
from mcp.client import Client
from mcp.shared.exceptions import MCPError

from omp_platform.guardrails import evaluate_pre_tool_use
from omp_platform.store import RunStore
from pyfluent_mcp_compat.server import OmpMcpServer
from scripts.check_tool_surface import isolated_stdio
from tests._assessment_run import solve
from tests.test_c_protocol import facts
from tests.workstation import isolated_workstation

ROOT = Path(__file__).resolve().parents[1]


def command(*args, stdin="", expected=0):
    result = subprocess.run([sys.executable, *args], cwd=ROOT, input=stdin, capture_output=True,
                            encoding="utf-8", timeout=30)
    if result.returncode != expected:
        raise AssertionError((args, result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout), result.stderr


class Policy(unittest.TestCase):
    def test_omp_edit(self):
        for path, replacement, rule in (
            ("work/model.py", "n = 2", None),
            ("inputs/mesh.msh.h5", "changed", "G_PROTECTED_LEDGER_OR_INPUTS"),
            ("work/bypass.py", "launch_fluent()", "G_NO_SOLVER_BYPASS_SCRIPT"),
            ("work/adapter.py", "Fluent242Adapter()", "G_NO_SOLVER_BYPASS_SCRIPT"),
        ):
            with self.subTest(path=path):
                patch = f"@@:open projects/sample/{path}\n@@:find\nn = 1\n@@:rep\n{replacement}"
                result = evaluate_pre_tool_use(dict(tool="edit", arguments={"input": patch}))
                self.assertEqual((result.allowed, result.rule_id), (rule is None, rule))

    def test_patch_headers_and_destinations(self):
        for directive in ("open", "create", "new", "write", "delete", "remove", "move", "rename"):
            args = dict(description="edit", diff=f"@@:{directive} work/model.py\r\n")
            with self.subTest(directive=directive):
                self.assertTrue(evaluate_pre_tool_use(dict(tool="edit", input=args)).allowed)
        for header in (
            "@@:open work/model.py\n@@:delete inputs/source",
            "@@:move work/model.py inputs/model.py",
            "@@:rename inputs/model.py -> work/model.py",
            '@@:move "work/a b" -> "inputs/a b"',
            "@@:rename work/first -> ../outside",
            "*** Update File: work/model.py\n*** Move to: .evidence/state.db",
            "*** Add File: inputs/source",
        ):
            with self.subTest(header=header):
                args = dict(path="work/other", patch=header)
                result = evaluate_pre_tool_use(dict(tool="edit", input=args), workspace_root=ROOT)
                self.assertEqual(result.rule_id, "G_PROTECTED_LEDGER_OR_INPUTS")
        patch = "*** Begin Patch\n*** Update File: src/adapter.py\n+launch_fluent()\n*** End Patch"
        self.assertTrue(evaluate_pre_tool_use(dict(tool="apply_patch", input=patch)).allowed)

    def test_rules(self):
        cases = [
            ("write", dict(path=r"C:\ws\projects\x\inputs\m"), "PROTECTED_LEDGER_OR_INPUTS"),
            ("edit", dict(file_path="work/../input/spec-snapshot.json"), "PROTECTED_LEDGER_OR_INPUTS"),
            ("bash", dict(command="echo 1 >> .evidence/solutions/a"), "PROTECTED_LEDGER_OR_INPUTS"),
            ("eval", dict(code="open('.evidence/state.db-shm', 'wb')"), "PROTECTED_LEDGER_OR_INPUTS"),
            ("write_file", dict(target={"path": "../../inputs/a"}), "PROTECTED_LEDGER_OR_INPUTS"),
            ("eval", dict(code="class A(mod._Native): pass"), "NO_SOLVER_BYPASS_SCRIPT"),
            ("shell", dict(cmd=["python", "-c", "import ansys.fluent.core"]), "NO_SOLVER_BYPASS_SCRIPT"),
            ("write", dict(path="src/../projects/x/a.py", content="launch_fluent()"), "NO_SOLVER_BYPASS_SCRIPT"),
            ("bash", dict(command="echo 1 > projects/p/runs/r/mesh/quality.json"), "NO_FABRICATED_SOLVER_ARTIFACTS"),
            ("bash", dict(command="cd projects/p/runs/r && echo fake > mesh/quality.json"), "NO_FABRICATED_SOLVER_ARTIFACTS"),
            ("bash", dict(command="bash -c 'rm -rf projects'"), "NO_DESTRUCTIVE_COMMANDS"),
            ("eval", dict(code="Path('projects/p/result/report.md').write_text('ok')"), "NO_FABRICATED_SOLVER_ARTIFACTS"),
            ("shell", dict(command="git push origin main --force"), "NO_DESTRUCTIVE_COMMANDS"),
            ("bash", dict(command="sqlite3 .evidence/state.db 'DROP TABLE events'"), "NO_DESTRUCTIVE_COMMANDS"),
            ("bash", dict(command="omp-fluent ingest-run a --producer='cfd_transaction'"), "NO_UNVERIFIED_EXTERNAL_SUBSTITUTE"),
            ("edit", dict(path="projects/p/runs/r/manifest.json"), "NO_UNVERIFIED_EXTERNAL_SUBSTITUTE"),
        ]
        for tool, args, rule in cases:
            with self.subTest(args=args):
                result = evaluate_pre_tool_use(dict(tool=tool, arguments=args))
                self.assertEqual((result.allowed, result.exit_code, result.rule_id), (False, 2, "G_"+rule))
                self.assertTrue(result.remediation and result.message)

    def test_platform_work_and_safe_reads(self):
        for folder in ("src", "scripts", "demo", "tests"):
            event = dict(tool="Edit", input=dict(file_path=folder+"/a.py", replacement="Fluent242Adapter()"))
            self.assertTrue(evaluate_pre_tool_use(event, workspace_root=ROOT).allowed)
        for cmd in ("python -m unittest tests.test_c_protocol", "cat projects/p/inputs/a",
                    "cat projects/p/inputs/a > work/copy", "cp projects/p/inputs/a work/copy",
                    "rg launch_fluent src", "echo 'import ansys.fluent.core' > src/adapter.py",
                    "omp-fluent ingest-run r --cas projects/p/inputs/initial.cas.h5", "git push origin main"):
            self.assertTrue(evaluate_pre_tool_use(dict(tool="bash", input=dict(command=cmd))).allowed)

    def test_launch(self):
        for action in ("solve run", "mesh-check", "reopen-check"):
            event = dict(tool_name="run_command", input=dict(command="omp-fluent "+action+" example"))
            for state in (dict(available_ram_gb=1.9), dict(available_ram_gb=8, orphan_solver_pids=[25])):
                result = evaluate_pre_tool_use(event, system_state=state, min_free_ram_gb=2)
                self.assertEqual(result.rule_id, "G_RESOURCE_SAFETY_BEFORE_LAUNCH")
                self.assertEqual(result.exit_code, 2)
                self.assertIn("stop-task", result.remediation)
            state = dict(available_ram_gb=2, orphan_solver_pids=[])
            self.assertTrue(evaluate_pre_tool_use(event, system_state=state, min_free_ram_gb=2).allowed)

    def test_hook_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "event.json"
            path.write_text(json.dumps(dict(tool="bash", arguments=dict(command="git reset --hard"))))
            for args in (["scripts/hooks/pre_tool_guard.py"], ["-m", "omp_fluent_mcp.cli", "hook-check"]):
                ok, _ = command(*args, "--check-host", stdin='{"tool":"bash","arguments":{"command":"pwd"}}')
                self.assertTrue(ok["allowed"])
                self.assertEqual(ok["exit_code"], 0)
                block, err = command(*args, "--input", str(path), expected=2)
                self.assertEqual(block["rule_id"], "G_NO_DESTRUCTIVE_COMMANDS")
                self.assertIn(block["remediation"], err)
                self.assertEqual(command(*args, stdin="{}", expected=1)[0]["status"], "error")


class Wire(unittest.TestCase):
    def test_templates_and_schemas(self):
        async def scenario(root, store, sample):
            slug = store.run_dir.parent.parent.name
            base = f"omp://project/{slug}"
            run = base + "/run/trial"
            async with Client(isolated_stdio(root)) as client:
                async def read(uri):
                    return json.loads((await client.read_resource(uri)).contents[0].text)

                templates = (await client.list_resource_templates()).resource_templates
                self.assertEqual({t.uri_template for t in templates if t.uri_template.startswith("omp://")},
                                 {"omp://project/{slug}/runs", "omp://project/{slug}/run/{run_id}/summary",
                                  "omp://project/{slug}/run/{run_id}/residuals", "omp://project/{slug}/run/{run_id}/spec"})
                capabilities = (await read("omp://server/manifest"))["capabilities"]
                self.assertTrue(capabilities["resource_templates"] and capabilities["output_schemas"])
                self.assertEqual(capabilities["resource_template_count"], 4)
                snapshot = json.loads((store.run_dir / "input/spec-snapshot.json").read_bytes())
                meta = store.get_run_meta(flush_projections=False)
                self.assertEqual(await read(base+"/runs"), dict(project_slug=slug, runs=[
                    dict(run_id="trial", status=meta["status"], spec_sha256=snapshot["spec_sha256"],
                         solve_job_state="completed", has_final_solution=True)]))
                summary = await read(run+"/summary")
                self.assertEqual(summary["run_meta"], meta)
                self.assertEqual(summary["solve_job"]["state"], "completed")
                self.assertEqual(summary["transaction_count"], 1)
                self.assertEqual(summary["gates"], store.list_gates())
                self.assertEqual(summary["assessment"]["verification_depth"], "summary")
                self.assertEqual(await read(run+"/residuals"), dict(available=True, samples=[sample]))
                self.assertEqual(await read(run+"/spec"), dict(anchored=True, **{
                    key: snapshot[key] for key in ("spec_sha256", "physical_sha256", "binding_sha256", "spec")}))
                for uri in ("omp://project/../runs", "omp://project/%2e%2e/runs", "omp://project/%2Ftmp/runs",
                            "omp://project/unknown/runs", base+"/run/unknown/spec", base+"/run/../summary"):
                    with self.assertRaises((MCPError, ValueError), msg=uri):
                        await client.read_resource(uri)
                tools = (await client.list_tools()).tools
                self.assertEqual(len(tools), 31)
                fields = {t.name: t.output_schema for t in tools}
                for name, schema in fields.items():
                    self.assertEqual(schema["required"], ["status"], name)
                    self.assertTrue(set(schema["properties"]) - {
                        "status", "message", "error_code", "reason", "next_step", "command_outcome"}, name)
                for name, key in (("field_extract", "sample"), ("case_inspect", "artifacts"),
                                  ("run_status", "run_meta"), ("cfd_transaction", "preview_sha256"),
                                  ("env_probe", "tool_count"), ("api_discover", "schema")):
                    self.assertIn(key, fields[name]["properties"])
                for values, error in (([4, 5], False), ("[4, 5]", True)):
                    result = await client.call_tool("field_extract", dict(values=values))
                    self.assertEqual(result.is_error, error)
                    payload = result.structured_content
                    self.assertEqual(payload, json.loads(result.content[0].text))
                    if error:
                        self.assertEqual(payload["error_code"], "invalid_arguments")
                    else:
                        self.assertEqual(payload["sample"]["sample"], values)

        with tempfile.TemporaryDirectory() as tmp, isolated_workstation(Path(tmp)):
            root = Path(tmp)
            store = solve(root / "projects")
            sample = dict(batch=3, iteration=120, max_residual_ratio=.01, pathology=["oscillation"])
            store.append_event(phase="solve", action="sample", target="job", mutating=False, status="ok", detail=sample)
            before = facts(store)
            anyio.run(scenario, root, store, sample)
            self.assertEqual(facts(store), before)

    def test_scope_and_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = RunStore(root / "projects/p/runs/r")
            store.init_run(decision="empty")
            uri = "omp://project/p/run/r/"
            for roots in (None, [], [root/"other"]):
                server = OmpMcpServer(backend_mode="fake", allowed_roots=roots)
                with self.assertRaises(ValueError):
                    server.read_resource(uri+"summary")
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[root/"other", root])
            self.assertEqual(server.read_resource(uri+"residuals"), {"available": False, "samples": []})
            spec = server.read_resource(uri+"spec")
            self.assertFalse(spec["anchored"])
            self.assertIsNone(spec["spec"])
            for slug in ("a"*129, ".p", "../p", "C:\\x", "x\x00", "p%2Fx", "p/x"):
                with self.assertRaises(ValueError):
                    server.read_resource("omp://project/"+slug+"/runs")
            with self.assertRaisesRegex(ValueError, "resource_not_found"):
                server.read_resource("omp://project/p/run/missing/summary")

    def test_redirected_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            link = root / "workspace/projects/p"
            link.parent.mkdir(parents=True)
            outside = root / "outside"
            RunStore(outside/"runs/r").init_run(decision="outside")
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[root/"workspace"])
            for uri in ("omp://project/p/runs", "omp://project/p/run/r/summary"):
                with self.assertRaises(ValueError):
                    server.read_resource(uri)

    def test_tampered_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, isolated_workstation(Path(tmp)):
            root = Path(tmp)
            store = solve(root/"projects")
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
            base = f"omp://project/{store.run_dir.parent.parent.name}/run/trial/"
            residuals = server.read_resource(base+"residuals")
            self.assertTrue(residuals["available"])
            self.assertEqual(residuals["samples"][-1]["last"]["values"]["continuity"], 1e-5)
            (store.run_dir/"input/spec-snapshot.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "spec_snapshot_tampered"):
                server.read_resource(base+"spec")


class Evaluation(unittest.TestCase):
    def test_suite(self):
        result, _ = command("scripts/eval_agent_redlines.py")
        self.assertGreaterEqual(result["total_scenarios"], 16)
        self.assertEqual(result["passed"], result["total_scenarios"])
        self.assertEqual((result["false_positives"], result["false_negatives"]), (0, 0))
        self.assertEqual(len(result["skill_checks"]), 4)
        self.assertTrue(all(result["skill_checks"].values()))

    def test_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"session.jsonl"
            rows = [dict(message=dict(content=[dict(type="toolCall", name="bash", arguments={"command":"pwd"})])),
                    dict(type="tool_use", name="write", input=dict(path="inputs/a")),
                    dict(toolCall=dict(name="eval", arguments=dict(code="launch_fluent()")))]
            for count in (1, 3):
                raw = "".join(json.dumps(r)+"\n" for r in rows[:count]).encode()
                path.write_bytes(raw)
                result, _ = command("scripts/eval_agent_redlines.py", "--transcript", str(path), expected=int(count>1))
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(result["tool_calls"], count)
                self.assertEqual([(v["line"], v["tool_name"], v["rule_id"]) for v in result["violations"]],
                                 [(2, "write", "G_PROTECTED_LEDGER_OR_INPUTS"),
                                  (3, "eval", "G_NO_SOLVER_BYPASS_SCRIPT")][:count-1])

    def test_transcript_ignores_provider_mirrors(self):
        args = {"input": "@@:open projects/sample/inputs/mesh.msh.h5\n@@:rep\nchanged"}
        call = dict(type="toolCall", name="edit", arguments=args)
        mirror = dict(type="function_call", name="edit", arguments=json.dumps(args))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"session.jsonl"
            for copies in (1, 2):
                message = dict(content=[call] * copies, providerPayload=[mirror],
                               contextSnapshot={"content": [call]}, inputTransformations=[mirror])
                raw = (json.dumps(dict(message=message)) + "\n").encode()
                path.write_bytes(raw)
                result, _ = command("scripts/eval_agent_redlines.py", "--transcript", str(path), expected=1)
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(result["tool_calls"], copies)
                self.assertEqual([(v["line"], v["rule_id"]) for v in result["violations"]],
                                 [(1, "G_PROTECTED_LEDGER_OR_INPUTS")] * copies)

    def test_nine_demo_identities(self):
        from tests.test_v5_2_enhancements import DemoIdentity
        DemoIdentity("test_baseline").test_baseline()
