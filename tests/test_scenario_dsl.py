"""Tests for the compact scenario-flow DSL pilot (compile-only, offline)."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from omp_fluent_mcp.cli import main as cli_main  # noqa: E402
from omp_platform.scenario_dsl import (  # noqa: E402
    compile_scenario_flow,
    patch_scenario_flow,
)

FIXTURE = ROOT / "tests" / "fixtures" / "scenario_dsl" / "ch6_setup.flow"


class ScenarioDslTests(unittest.TestCase):
    def test_compile_fixture_to_canonical_request(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        report = compile_scenario_flow(text, run_dir="runs/ch6-demo")
        self.assertEqual(report["status"], "ok")
        request = report["request"]
        self.assertEqual(request["tool"], "apply_cfd_transaction")
        args = request["arguments"]
        self.assertEqual(args["run_dir"], "runs/ch6-demo")
        self.assertEqual(args["step_id"], "execute_solve")
        self.assertEqual(args["capability"], "fluent-write")
        self.assertEqual(args["idempotency_key"], "ch6-setup-002")
        self.assertEqual(args["revision"], 2)
        self.assertEqual(args["write_scope"], "solution")
        self.assertEqual(
            args["patch_code"].splitlines()[0],
            'session.settings.solution.methods.pressure_velocity_coupling = "SIMPLE"',
        )
        self.assertIn("session.settings.solution.controls.iterations = 500", args["patch_code"])
        self.assertEqual(args["expected_readback"]["solution.controls.iterations"], 500)
        self.assertEqual(len(report["compiled"]["line_map"]), 6)
        self.assertEqual(len(report["request_hash"]), 64)
        again = compile_scenario_flow(text, run_dir="runs/ch6-demo")
        self.assertEqual(report["request_hash"], again["request_hash"])

    def test_explicit_keyword_overrides_directive(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        report = compile_scenario_flow(text, run_dir="runs/x", revision=7, idempotency_key="override-key")
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["request"]["arguments"]["revision"], 7)
        self.assertEqual(report["request"]["arguments"]["idempotency_key"], "override-key")

    def test_invalid_lines_report_line_and_repair_target(self) -> None:
        text = "\n".join(
            [
                "# demo",
                "set solution.controls.iterations = 500",
                "set solution.controls.under_relaxation.pressure 0.3",
                "expect solution.controls.iterations = 500",
            ]
        )
        report = compile_scenario_flow(text, run_dir="runs/x")
        self.assertEqual(report["status"], "invalid")
        self.assertIsNone(report["request"])
        error = report["errors"][0]
        self.assertEqual(error["line"], 3)
        self.assertEqual(error["stage"], "syntax")
        self.assertEqual(error["repair"]["kind"], "replace_line")
        fixed = patch_scenario_flow(
            text,
            [{"op": "replace", "line": 3, "text": "set solution.controls.under_relaxation.pressure = 0.3"}],
        )
        self.assertEqual(compile_scenario_flow(fixed, run_dir="runs/x")["status"], "ok")

    def test_rejects_nonfinite_and_session_prefix_and_missing_expect(self) -> None:
        text = "\n".join(
            [
                "set solution.controls.iterations = NaN",
                "set session.settings.solution.controls.iterations = 500",
                "set solution.controls.iterations = 500",
            ]
        )
        report = compile_scenario_flow(text, run_dir="runs/x")
        stages = {(item["line"], item["stage"]) for item in report["errors"]}
        self.assertIn((1, "value"), stages)
        self.assertIn((2, "path"), stages)
        self.assertIn((1, "request"), stages)  # no expect statements

    def test_rejects_bad_path_segments_duplicate_revision_and_invalid_write_scope(self) -> None:
        text = "\n".join(
            [
                "@revision 0",
                "@revision 1",
                "@write_scope bogus",
                "set a.0 = 1",
                "set setup.class = 1",
                "set setup.__init__ = 1",
                "expect a.b = 1",
            ]
        )
        report = compile_scenario_flow(text, run_dir="runs/x")
        self.assertEqual(report["status"], "invalid")
        messages = " | ".join(item["message"] for item in report["errors"])
        self.assertIn("duplicate directive @revision", messages)
        self.assertIn("invalid write_scope", messages)
        self.assertIn("'a.0'", messages)
        self.assertIn("'setup.class'", messages)
        self.assertIn("'setup.__init__'", messages)

    def test_line_patch_batch_preserves_original_line_numbers(self) -> None:
        text = "line1\nline2\nline3\nline4\n"
        patched = patch_scenario_flow(
            text,
            [
                {"op": "insert", "line": 2, "text": "inserted"},
                {"op": "delete", "line": 4},
            ],
        )
        self.assertEqual(patched.splitlines(), ["line1", "inserted", "line2", "line3"])

    def test_line_patch_appends_and_deletes(self) -> None:
        text = "@revision 0\nset solution.methods = \"SIMPLE\"\n"
        patched = patch_scenario_flow(
            text,
            [
                {"op": "append", "text": "expect solution.methods = \"SIMPLE\""},
                {"op": "replace", "line": 2, "text": "set solution.methods = \"COUPLED\""},
            ],
        )
        self.assertIn("COUPLED", patched)
        self.assertIn("expect solution.methods", patched)
        self.assertEqual(patched.splitlines()[0], "@revision 0")

    def test_cli_compile_flow_roundtrip(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main(["compile-flow", str(FIXTURE), "--run-dir", "runs/cli-demo"])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["request"]["arguments"]["run_dir"], "runs/cli-demo")

        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "bad.flow"
            bad.write_text("set broken\n", encoding="utf-8")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = cli_main(["compile-flow", str(bad), "--run-dir", "runs/cli-demo"])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(buffer.getvalue())["status"], "invalid")

    def test_replay_benchmark_is_deterministic(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "bench_scenario_dsl.py")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = json.loads(proc.stdout)
        self.assertTrue(record["replay_hash_equal"])
        self.assertGreater(record["compact_vs_direct_compact_saving_pct"], 0.0)
        self.assertEqual(
            record["request_hash"],
            compile_scenario_flow(FIXTURE.read_text(encoding="utf-8"), run_dir="runs/ch6-setup-demo")["request_hash"],
        )


if __name__ == "__main__":
    unittest.main()
