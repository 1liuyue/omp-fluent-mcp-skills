from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import check_agent_docs as cad  # noqa: E402


class TestAgentDocs(unittest.TestCase):
    def test_workspace_agent_docs_are_consistent(self) -> None:
        self.assertEqual(cad.check(ROOT), [])

    def test_static_checker_imports_without_site_packages(self) -> None:
        result = subprocess.run(
            [sys.executable, "-S", str(ROOT / "scripts" / "check_agent_docs.py")],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_missing_template_and_stale_path_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            templates = root / ".omp/skills/journal-figure/templates"
            templates.mkdir(parents=True)
            stale = root / "projects/_template/runs/README.md"
            stale.parent.mkdir(parents=True)
            stale.write_text("Use scripts/run_init.py\n", encoding="utf-8")
            problems = cad.check_journal_templates(root) + cad.check_stale_paths(root)
            self.assertTrue(any("journal templates mismatch" in problem for problem in problems))
            self.assertTrue(any("removed scripts/run_init.py" in problem for problem in problems))

    def test_duplicate_sop_heading_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "docs/current-flow-sop.md"
            path.parent.mkdir(parents=True)
            path.write_text("## 三、Same\n\n## 三、Same\n", encoding="utf-8")
            self.assertEqual(len(cad.check_duplicate_headings(root)), 1)

    def test_reference_budget_violation_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            budget = root / ".omp/skills/fluent-sim-flow/budget.json"
            budget.parent.mkdir(parents=True)
            budget.write_text(
                '{"limits":{"max_reference_lines_total":1,"max_reference_bytes_total":10}}',
                encoding="utf-8",
            )
            refs = root / ".omp/skills/fluent-sim-flow/references"
            refs.mkdir(parents=True)
            (refs / "one.md").write_text("line1\nline2\n", encoding="utf-8")
            problems = cad.check_reference_budget(root)
            self.assertTrue(any("line budget" in problem for problem in problems))
            self.assertTrue(any("byte budget" in problem for problem in problems))

    def test_missing_skill_link_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / ".omp/skills/example/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("[missing](references/missing.md)\n", encoding="utf-8")
            self.assertTrue(any("references/missing.md" in problem for problem in cad.check_links(root)))


if __name__ == "__main__":
    unittest.main()
