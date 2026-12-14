"""Unit tests for scripts/audit_runs.py hygiene checks and safe scratch cleanup."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AUDIT_RUNS = ROOT / "scripts" / "audit_runs.py"


def _run_audit(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AUDIT_RUNS), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class RunsHygieneTests(unittest.TestCase):
    def test_clean_runs_layout_passes_strict(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "runs").mkdir()
            (ws / "runs" / "README.md").write_text("# runs\n", encoding="utf-8")
            (ws / "runs" / "workspace-verification.json").write_text("{}\n", encoding="utf-8")
            (ws / "runs" / "profile-verification.json").write_text("{}\n", encoding="utf-8")
            (ws / "runs" / "legacy-run-1").mkdir()
            (ws / "tests").mkdir()
            (ws / "tests" / "test_dummy.py").write_text("REF = 'runs/legacy-run-1'\n", encoding="utf-8")

            proc = _run_audit("audit", "--workspace", str(ws), "--strict", "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "PASS")
            self.assertEqual(data["violations"], [])

    def test_detects_stray_root_file_and_unreferenced_dir(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "runs").mkdir()
            (ws / "runs" / "ws-check-D.json").write_text("{}\n", encoding="utf-8")
            (ws / "runs" / "verify-tmp").mkdir()

            proc = _run_audit("audit", "--workspace", str(ws), "--strict", "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "WARN")
            codes = {(v["code"], v["path"]) for v in data["violations"]}
            self.assertIn(("stray_root_file", "runs/ws-check-D.json"), codes)
            self.assertIn(("unreferenced_root_dir", "runs/verify-tmp"), codes)

    def test_protected_dir_is_not_flagged_and_runs_readme_is_not_a_reference(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "runs").mkdir()
            (ws / "runs" / "README.md").write_text("Mentions only-in-readme and real-ref\n", encoding="utf-8")
            (ws / "archive").mkdir()
            (ws / "archive" / "cleanup.json").write_text('{"dir": "only-in-readme"}\n', encoding="utf-8")
            (ws / "runs" / "only-in-readme").mkdir()
            (ws / "runs" / "real-ref").mkdir()
            (ws / "scripts").mkdir()
            (ws / "scripts" / "foo.py").write_text("PATH = 'runs/real-ref/out.json'\n", encoding="utf-8")

            proc = _run_audit("audit", "--workspace", str(ws), "--strict", "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            by_name = {entry["name"]: entry["category"] for entry in data["root_runs"]}
            self.assertEqual(by_name["only-in-readme"], "unreferenced_root_dir")
            self.assertEqual(by_name["real-ref"], "protected_referenced")

    def test_clean_scratch_respects_dry_run_and_only_clears_scratch(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            scratch_file = ws / "runs" / "_scratch" / "demo" / "a.txt"
            scratch_file.parent.mkdir(parents=True)
            scratch_file.write_text("temp", encoding="utf-8")
            keep_file = ws / "runs" / "keep-dir" / "b.txt"
            keep_file.parent.mkdir(parents=True)
            keep_file.write_text("keep", encoding="utf-8")

            dry = _run_audit("clean-scratch", "--workspace", str(ws))
            self.assertEqual(dry.returncode, 0)
            self.assertTrue(json.loads(dry.stdout)["dry_run"])
            self.assertTrue(scratch_file.is_file())
            self.assertTrue(keep_file.is_file())

            applied = _run_audit("clean-scratch", "--workspace", str(ws), "--apply")
            self.assertEqual(applied.returncode, 0)
            payload = json.loads(applied.stdout)
            self.assertFalse(payload["dry_run"])
            self.assertEqual(payload["removed_count"], 1)
            self.assertFalse((ws / "runs" / "_scratch" / "demo").exists())
            self.assertTrue((ws / "runs" / "_scratch").is_dir())
            self.assertTrue(keep_file.is_file())

    def test_layout_passes_for_allowed_entries_and_flags_unexpected_root_items(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "runs").mkdir()
            (ws / "docs").mkdir()
            (ws / "README.md").write_text("# ws\n", encoding="utf-8")
            (ws / "GLOSSARY.md").write_text("# Glossary\n", encoding="utf-8")

            clean = _run_audit("layout", "--workspace", str(ws), "--strict", "--json")
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertEqual(json.loads(clean.stdout)["status"], "PASS")

            (ws / "stray-folder").mkdir()
            (ws / "temp_notes.txt").write_text("clutter\n", encoding="utf-8")

            dirty = _run_audit("layout", "--workspace", str(ws), "--strict", "--json")
            self.assertEqual(dirty.returncode, 1)
            payload = json.loads(dirty.stdout)
            self.assertEqual(payload["status"], "WARN")
            paths = {v["path"] for v in payload["violations"] if v["code"] == "unexpected_top_level"}
            self.assertEqual(paths, {"stray-folder", "temp_notes.txt"})


if __name__ == "__main__":
    unittest.main()
