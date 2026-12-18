"""Truthful non-destructive audit for legacy or light-policy runs."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from omp_platform.checks.init_run import init_run
from omp_platform.light_audit import audit_legacy_run, write_legacy_audit


class LightAuditTests(unittest.TestCase):
    def test_standard_run_audit_is_observed_only_and_non_destructive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td).resolve() / "daily-run"
            init_run(
                run_dir,
                mode="resume",
                decision="light daily run",
                deliverables=["transaction receipt"],
                time_model="steady",
                policy_mode="standard",
            )
            figure = run_dir / "results" / "v1" / "figures" / "fig.png"
            figure.parent.mkdir(parents=True, exist_ok=True)
            figure.write_bytes(b"png")
            report_path = run_dir / ".evidence" / "run.json"
            before = report_path.read_bytes()

            report = audit_legacy_run(run_dir)
            self.assertEqual(report["policy_mode"], "standard")
            self.assertEqual(report["record_status"], "light-observed-only")
            self.assertEqual(report["verification"], "unverified-observed-only")
            self.assertGreater(report["gates"]["count"], 0)
            self.assertEqual(set(report["gates"]["verdicts"]), {"UNKNOWN"})
            self.assertIn("artifacts_present_while_status_framed", report["mismatches"])
            self.assertEqual(report["artifacts"]["filesystem"]["file_count"], 1)

            written = write_legacy_audit(run_dir, report)
            self.assertEqual(written, run_dir / ".evidence" / "legacy_audit.json")
            self.assertEqual(report_path.read_bytes(), before)
            sidecar = json.loads(written.read_text(encoding="utf-8"))
            self.assertEqual(sidecar["schema"], "legacy-run-audit/1")
            self.assertEqual(sidecar["verification"], "unverified-observed-only")

    def test_legacy_run_reports_unrecorded_policy_and_conclusion_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "legacy-run"
            init_run(
                run_dir,
                mode="study",
                decision="legacy study",
                deliverables=["report"],
                time_model="steady",
            )
            run_json = run_dir / ".evidence" / "run.json"
            payload = json.loads(run_json.read_text(encoding="utf-8"))
            payload.pop("policy_mode", None)
            payload["conclusion_level"] = "verified"
            run_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (run_dir / "reports").mkdir(exist_ok=True)
            (run_dir / "reports" / "report.md").write_text("# report\n", encoding="utf-8")

            report = audit_legacy_run(run_dir)
            self.assertEqual(report["policy_mode"], "unrecorded-legacy")
            self.assertEqual(report["record_status"], "legacy-observed-only")
            self.assertIn("policy_mode_unrecorded", report["mismatches"])
            self.assertIn("conclusion_exceeds_gate_verdicts", report["mismatches"])
            self.assertIn("gates_unknown_but_conclusion_declared", report["mismatches"])
            self.assertIn("artifacts_present_while_status_framed", report["mismatches"])
            self.assertEqual(report["verification"], "unverified-observed-only")

    def test_missing_run_directory_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                audit_legacy_run(Path(td) / "missing")


if __name__ == "__main__":
    unittest.main()
