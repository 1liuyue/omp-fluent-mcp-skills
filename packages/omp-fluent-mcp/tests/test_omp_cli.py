"""CLI dispatch tests for ``omp-fluent`` (options-first passthrough and light audit)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from omp_fluent_mcp.cli import main


class OmpCliTests(unittest.TestCase):
    def test_init_run_accepts_options_first_and_records_policy_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "daily-run"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(
                    [
                        "init-run",
                        "--run-dir",
                        str(run_dir),
                        "--mode",
                        "setup",
                        "--policy-mode",
                        "standard",
                        "--decision",
                        "clean machine cli test",
                    ]
                )
            self.assertEqual(rc, 0, out.getvalue())
            summary = json.loads(out.getvalue())
            self.assertEqual(summary["status"], "ok")
            run_doc = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run_doc["policy_mode"], "standard")
            self.assertEqual(run_doc["mode"], "setup")

    def test_audit_legacy_run_prints_observed_only_record(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "legacy-run"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "init-run",
                            "--run-dir",
                            str(run_dir),
                            "--mode",
                            "study",
                            "--decision",
                            "legacy fixture",
                        ]
                    ),
                    0,
                )
            (run_dir / "reports").mkdir()
            (run_dir / "reports" / "report.md").write_text("# report\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["audit-legacy-run", str(run_dir), "--write"]), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(report["verification"], "unverified-observed-only")
            self.assertIn("artifacts_present_while_status_framed", report["mismatches"])
            self.assertTrue((run_dir / ".evidence" / "legacy_audit.json").is_file())


if __name__ == "__main__":
    unittest.main()
