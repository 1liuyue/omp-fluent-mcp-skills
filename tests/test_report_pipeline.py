"""Regression tests for the skill report pipeline: validate_run, run_summary, build_report."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks"
VALIDATE = SCRIPTS / "validate_run.py"
SUMMARY = SCRIPTS / "run_summary.py"
BUILD = SCRIPTS / "build_report.py"
LINT = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts" / "lint.py"
SKILL_PACKAGE = LINT.parents[1]


def _run(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def _make_minimal_run(tmp: Path) -> Path:
    """Create a minimal valid run directory for smoke testing."""
    run_dir = tmp / "test-run"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(json.dumps({
        "schema_version": 4,
        "run_id": "test-run",
        "created_utc": "2026-01-01T00:00:00Z",
        "contract_revision": 4,
        "mode": "audit",
        "objective": {"decision": "test", "deliverables": []},
        "authorization": {"mutations": [], "session_ownership": "owned", "exit_permission": False},
        "physics": {"time": "steady", "models": [], "phases": []},
        "limits": {"cores": 1, "max_iterations": 0, "max_time_steps": 0,
                    "checkpoint_every": 0, "abort": []},
        "status": "framed",
    }), encoding="utf-8")
    (run_dir / "gates.json").write_text(json.dumps({
        "contract_revision": 4,
        "gates": [],
    }), encoding="utf-8")
    (run_dir / "outputs.json").write_text(json.dumps({
        "contract_revision": 4,
        "outputs": [],
        "figures": [],
    }), encoding="utf-8")
    (run_dir / "events.jsonl").write_text(
        json.dumps({"seq": 1, "utc": "2026-01-01T00:00:01Z", "phase": "frame", "status": "success"}) + "\n",
        encoding="utf-8",
    )
    return run_dir


class ValidateRunTests(unittest.TestCase):
    def test_minimal_run_produces_structured_output(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            proc = _run(str(VALIDATE), str(run_dir))
            self.assertIn(proc.returncode, (0, 2, 3), proc.stderr)
            data = json.loads(proc.stdout)
            self.assertIn("status", data)
            self.assertIn("schema_version", data)

    def test_missing_run_dir_fails_closed(self):
        proc = _run(str(VALIDATE), "/nonexistent/run")
        self.assertNotEqual(proc.returncode, 0)

    def test_a_run_written_under_an_older_contract_is_stale_not_broken(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            for name in ("run.json", "gates.json", "outputs.json"):
                path = run_dir / name
                data = json.loads(path.read_text(encoding="utf-8"))
                data["contract_revision"] = 1
                path.write_text(json.dumps(data), encoding="utf-8")
            proc = _run(str(VALIDATE), str(run_dir))
            data = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 4)
        self.assertEqual(data["status"], "STALE")
        self.assertEqual([item["code"] for item in data["structural_problems"]], ["contract.stale"])


class RunSummaryTests(unittest.TestCase):
    def test_minimal_run_summary(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            proc = _run(str(SUMMARY), str(run_dir), "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["run_id"], "test-run")
            self.assertEqual(data["mode"], "audit")
            self.assertEqual(data["schema"], "human-summary/1")
            self.assertIn(data["overall_verdict"], ("PASS", "UNCLOSED", "FAIL"))

    def test_human_output_contains_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            proc = _run(str(SUMMARY), str(run_dir))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Overall verdict:", proc.stdout)

    def test_accepted_failure_stays_accepted_but_open(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            (run_dir / "gates.json").write_text(json.dumps({
                "contract_revision": 4,
                "gates": [{
                    "name": "delivery",
                    "verdict": "FAIL-ACCEPTED",
                    "reason": "accepted with consequence",
                    "evidence": [],
                }],
            }), encoding="utf-8")
            proc = _run(str(SUMMARY), str(run_dir), "--json")
            data = json.loads(proc.stdout)
        self.assertEqual(data["overall_verdict"], "UNCLOSED")
        self.assertEqual(
            data["closure"]["open_gates"],
            [{"name": "delivery", "verdict": "FAIL-ACCEPTED"}],
        )
    def test_missing_run_json_fails(self):
        proc = _run(str(SUMMARY), "/nonexistent/run")
        self.assertNotEqual(proc.returncode, 0)


class BuildReportTests(unittest.TestCase):
    def test_redirected_report_is_utf8_under_gbk(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            reviews = run_dir / "reviews"
            reviews.mkdir()
            (reviews / "review_summary.json").write_text('{"status":"PASS"}', encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(BUILD), str(run_dir)], capture_output=True, timeout=60,
                env={**os.environ, "PYTHONIOENCODING": "gbk"},
            )
            self.assertIn(proc.returncode, (0, 2, 3), proc.stderr)
            self.assertIn("多模型审查留痕", proc.stdout.decode("utf-8"))

    def test_report_contains_all_sections(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            proc = _run(str(BUILD), str(run_dir))
            self.assertIn(proc.returncode, (0, 2, 3), proc.stderr)
            self.assertIn("Contract lint", proc.stdout)
            self.assertIn("Structural validation", proc.stdout)
            self.assertIn("Run summary", proc.stdout)

    def test_report_refuses_overwrite_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            report = Path(td) / "report.md"
            proc1 = _run(str(BUILD), str(run_dir), "--report", str(report))
            self.assertTrue(report.exists())
            proc2 = _run(str(BUILD), str(run_dir), "--report", str(report))
            self.assertEqual(proc2.returncode, 1)
            self.assertIn("force-report", proc2.stderr)

    def test_report_refuses_path_inside_run_dir(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = _make_minimal_run(Path(td))
            proc = _run(str(BUILD), str(run_dir), "--report", str(run_dir / "report.md"))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("inside the run directory", proc.stderr)


class LintTests(unittest.TestCase):
    def test_lint_passes_on_clean_skill(self):
        proc = _run(str(LINT))
        self.assertEqual(proc.returncode, 0, proc.stderr[:2000])

    def test_nested_script_counts_against_the_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "fluent-sim-flow"
            shutil.copytree(SKILL_PACKAGE, copy, ignore=shutil.ignore_patterns("__pycache__"))
            budget_path = copy / "budget.json"
            budget_doc = json.loads(budget_path.read_text(encoding="utf-8"))
            budget_cap = int(budget_doc["limits"]["max_script_lines_total"])
            (copy / "scripts" / "oversized.py").write_text(
                "# counted as skill source\n" * (budget_cap + 100), encoding="utf-8"
            )
            proc = _run(str(copy / "scripts" / "lint.py"))
            self.assertNotEqual(proc.returncode, 0)
            problems = json.loads(proc.stdout)["problems"]
            self.assertIn("budget.script-lines", {problem["code"] for problem in problems})


if __name__ == "__main__":
    unittest.main()
