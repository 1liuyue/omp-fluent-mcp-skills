from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "scripts" / "audit_stack_paths.py"

README_LINES = [
    "# Workspace",
    "",
    "| path | role |",
    "|---|---|",
    "| `runs/` | legacy evidence, retained |",
    "",
    "```powershell",
    ".venv\\Scripts\\python.exe scripts\\verify_workspace.py --report runs\\workspace-verification.json",
    "```",
]
AGENTS_LINES = ["新运行使用 `runs/<unique>/`。"]
NOTE_LINES = ["证据见 `runs/run-1/report.json`。"]
LEGACY_SCRIPT_LINES = [
    "from pathlib import Path",
    "",
    'DEFAULT_RUN = Path("runs/run-1")',
    'OUT_TASK = "E:/case/omp-case/runs/x"',
]
MANIFEST_LINES = [
    "{",
    '  "inputs": [{"path": "../../stack_fluid_domain.STEP"}],',
    '  "legacy_paths": {"shared_runs": "../../runs"}',
    "}",
]
PROJECT_README_LINES = ["- `runs/`：项目输出位置。"]
FROZEN_REPORT_LINES = ["运行目录 `runs/run-1`。"]


class StackPathAuditCliTests(unittest.TestCase):
    def build_workspace(self, workspace: Path) -> None:
        (workspace / "README.md").write_text("\n".join(README_LINES) + "\n", encoding="utf-8")
        (workspace / "AGENTS.md").write_text("\n".join(AGENTS_LINES) + "\n", encoding="utf-8")
        (workspace / "docs").mkdir()
        (workspace / "docs" / "note.md").write_text("\n".join(NOTE_LINES) + "\n", encoding="utf-8")
        (workspace / "scripts").mkdir()
        (workspace / "scripts" / "legacy.py").write_text(
            "\n".join(LEGACY_SCRIPT_LINES) + "\n", encoding="utf-8"
        )
        project = workspace / "projects" / "demo"
        project.mkdir(parents=True)
        (project / "project.json").write_text("\n".join(MANIFEST_LINES) + "\n", encoding="utf-8")
        (project / "README.md").write_text("\n".join(PROJECT_README_LINES) + "\n", encoding="utf-8")
        (workspace / "reproduction").mkdir()
        (workspace / "reproduction" / "report.md").write_text(
            "\n".join(FROZEN_REPORT_LINES) + "\n", encoding="utf-8"
        )
        # Generated/foreign trees must never be scanned, even when they hold the same tokens.
        run = workspace / "runs" / "run-1"
        run.mkdir(parents=True)
        (run / "report.json").write_text('{"note": "runs/run-1"}\n', encoding="utf-8")
        for name in (".venv", "archive", "references"):
            (workspace / name).mkdir()
            (workspace / name / "generated.md").write_text("runs/run-1\n", encoding="utf-8")

    def run_audit(self, workspace: Path, report: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(AUDIT), "--workspace", str(workspace), "--report", str(report)],
            text=True,
            capture_output=True,
        )

    def test_classifies_exact_locations_and_blocks_move(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self.build_workspace(workspace)
            report = workspace / "projects" / "demo" / "reports" / "path-audit.json"

            completed = self.run_audit(workspace, report)
            self.assertEqual(completed.returncode, 0, completed.stderr)

            result = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "PASS")
            self.assertFalse(result["move_allowed"])
            self.assertEqual(result["counts"]["total"], len(result["findings"]))
            self.assertEqual(sum(result["counts"][key] for key in (
                "legacy-default", "historical-evidence", "migration-blocker", "allowed-policy-reference",
            )), result["counts"]["total"])

            located = {(item["file"], item["line"]): item for item in result["findings"]}
            expected = {
                ("README.md", 5): "allowed-policy-reference",
                ("README.md", 8): "legacy-default",
                ("AGENTS.md", 1): "legacy-default",
                ("docs/note.md", 1): "historical-evidence",
                ("scripts/legacy.py", 3): "legacy-default",
                ("scripts/legacy.py", 4): "migration-blocker",
                ("projects/demo/project.json", 2): "allowed-policy-reference",
                ("projects/demo/project.json", 3): "allowed-policy-reference",
                ("reproduction/report.md", 1): "historical-evidence",
            }
            for key, category in expected.items():
                self.assertIn(key, located, result["findings"])
                self.assertEqual(located[key]["category"], category, key)

            table = located[("README.md", 5)]
            self.assertEqual(table["column"], README_LINES[4].index("runs") + 1)
            self.assertEqual(table["rule"], "layout-role-declaration")

            # A project-local runs/ bullet is not a root binding.
            self.assertNotIn("projects/demo/README.md", {item["file"] for item in result["findings"]})
            # Generated, environment, archive and reference trees stay out of the scan.
            scanned = {item["path"] for item in result["scope"]["files"]}
            self.assertNotIn("runs/run-1/report.json", scanned)
            self.assertFalse(any(path.startswith((".venv/", "archive/", "references/")) for path in scanned))
            self.assertNotIn("projects/demo/reports/path-audit.json", scanned)

            codes = {blocker["code"] for blocker in result["blockers"]}
            self.assertEqual(
                codes,
                {"migration-blocker", "executable-absolute-path", "report-dependency", "reproduction-dependency"},
            )
            self.assertFalse(result["move_gate"]["no_migration_blocker"])
            self.assertFalse(result["move_gate"]["no_report_or_reproduction_dependency"])

    def test_delivery_provenance_does_not_hide_executable_or_report_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            delivery = workspace / "reproduction-2"
            (delivery / "cases").mkdir(parents=True)
            (delivery / "cases" / "manifest.json").write_text(json.dumps({
                "source_path": "E:/case/omp-case/runs/old/solution.cas.h5",
            }), encoding="utf-8")
            report = workspace / "audit.json"
            self.assertEqual(self.run_audit(workspace, report).returncode, 0)
            result = json.loads(report.read_text(encoding="utf-8"))
            self.assertTrue(result["move_allowed"])
            self.assertEqual(result["findings"][0]["category"], "historical-evidence")

            (delivery / "report.md").write_text("Use `runs/old/result.csv` to recompute.\n", encoding="utf-8")
            (delivery / "revise.py").write_text('backup = ROOT / "runs" / "old" / "backup.docx"\n', encoding="utf-8")
            self.assertEqual(self.run_audit(workspace, report).returncode, 0)
            result = json.loads(report.read_text(encoding="utf-8"))
            self.assertFalse(result["move_allowed"])
            findings = {finding["file"]: finding for finding in result["findings"]}
            self.assertTrue(findings["reproduction-2/report.md"]["report"])
            self.assertEqual(findings["reproduction-2/revise.py"]["category"], "migration-blocker")

    def test_report_is_reproducible_and_ignores_its_own_output(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self.build_workspace(workspace)
            report = workspace / "projects" / "demo" / "reports" / "path-audit.json"

            self.assertEqual(self.run_audit(workspace, report).returncode, 0)
            first = report.read_text(encoding="utf-8")
            self.assertEqual(self.run_audit(workspace, report).returncode, 0)
            second = report.read_text(encoding="utf-8")
            self.assertEqual(first, second)

            result = json.loads(second)
            report_findings = [item for item in result["findings"] if "path-audit" in item["file"]]
            self.assertEqual(report_findings, [])

    def test_fails_closed_on_unreadable_maintained_text(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self.build_workspace(workspace)
            (workspace / "docs" / "broken.md").write_bytes(b"\xff\xfe\x00not-text")
            report = workspace / "projects" / "demo" / "reports" / "path-audit.json"

            completed = self.run_audit(workspace, report)
            self.assertEqual(completed.returncode, 1, completed.stderr)
            result = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "FAIL")
            self.assertFalse(result["move_allowed"])
            self.assertTrue(any("docs/broken.md" in error for error in result["errors"]))


if __name__ == "__main__":
    unittest.main()
