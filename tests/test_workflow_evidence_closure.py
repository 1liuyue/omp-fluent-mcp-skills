"""WP5 L3/L4 evidence-closure and recovery integration tests."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "mcp-compat" / "src", ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from evidence_checks.setup_plausibility import assert_setup_allows_iteration  # noqa: E402
from init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.l4a_gate_plan import build_l4a_gate_plan  # noqa: E402
from omp_platform.yplus_audit import audit_yplus_arrays  # noqa: E402
from pyfluent_mcp_compat._tool_catalog import CATALOG_BY_NAME  # noqa: E402
from pyfluent_mcp_compat.tool_registry import phases_for  # noqa: E402
from pyfluent_mcp_compat.tool_recovery import evaluate_recovery_tool  # noqa: E402

HEALTHY_TRANSCRIPT = """iter continuity x-velocity
""" + "\n".join(f"{100 + i} {1e-3 / (i + 1):.3e} 1.0e-05" for i in range(12)) + "\n"


class WorkflowEvidenceClosureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "case80-solve-1213-0520"
        init_run(self.run_dir, mode="resume", decision="WP5 evidence closure")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_json(self, rel: str, payload: object) -> Path:
        return RunArtifactStore(self.run_dir).write_json(rel, payload)

    def test_l4a_artifacts_project_into_gate_plan(self):
        self.write_json("derived/l4a_field_validation.json", {"status": "WARN", "metrics": {"mape_pct": 4.5}})
        self.write_json("derived/l4a_gci.json", {"status": "EVIDENCE-COMPLETE"})
        self.write_json("derived/l4a_time_step.json", {"status": "FAIL"})
        self.write_json("derived/l4a_stationarity.json", {"status": "EVIDENCE-COMPLETE"})
        self.write_json("derived/l4a_cross_run.json", {"status": "EVIDENCE-COMPLETE"})
        plan = build_l4a_gate_plan(self.run_dir)
        # The legacy WARN artifact declares no confidence, so the receipt adapter
        # normalizes it to INSUFFICIENT and the gate stays open.
        self.assertEqual(plan["reference_consistency"]["verdict"], "UNKNOWN")
        self.assertEqual(plan["grid_independence"]["verdict"], "EVIDENCE-COMPLETE")
        # time_step / stationarity / cross_run are reserved: no producer exists,
        # so a hand-written file must never stand as projected evidence.
        self.assertNotIn("time_step_independence", plan)
        self.assertNotIn("statistical_stationarity", plan)
        self.assertNotIn("cross_run_comparability", plan)

    def test_repeated_yplus_tool_call_creates_v2(self):
        first = audit_yplus_arrays([1.0, 2.0], face_areas=[1.0, 1.0], run_dir=self.run_dir)
        second = audit_yplus_arrays([1.0, 2.0], face_areas=[1.0, 1.0], run_dir=self.run_dir)
        self.assertEqual(first["status"], second["status"])
        store = RunArtifactStore(self.run_dir)
        self.assertTrue(store.path_for("derived/l4a_yplus_audit.json").is_file())
        current = json.loads(store.path_for("current.json").read_text(encoding="utf-8"))
        self.assertEqual(current["result_version"], "v2")
        self.assertEqual(current["signoff_status"], "pending-signoff")
        self.assertTrue((self.run_dir / ".evidence" / "v1" / "evidence" / "l4a_yplus_audit.json").is_file())
        self.assertTrue((self.run_dir / ".evidence" / "v2" / "evidence" / "l4a_yplus_audit.json").is_file())
        outputs = json.loads(store.path_for("outputs.json").read_text(encoding="utf-8"))
        self.assertIn("derived/l4a_yplus_audit.json", {item["path"] for item in outputs["outputs"]})
        self.assertTrue((self.base / "INDEX.md").is_file())

    def test_sensitivity_rollback_blocks_delivery_plan(self):
        self.write_json("derived/l4a_sensitivity.json", {"status": "WARN", "rollback_target": "L0"})
        plan = build_l4a_gate_plan(self.run_dir)
        self.assertEqual(plan["delivery"]["verdict"], "FAIL")
        self.assertIn("rollback", plan["delivery"]["reason"])

    def test_setup_plausibility_reads_new_evidence_and_review_layout(self):
        self.write_json(
            "derived/setup_plausibility.json",
            {
                "findings": [
                    {
                        "id": "plausibility-velocity",
                        "severity": "major",
                        "variable": "velocity",
                        "observed": 100.0,
                    }
                ]
            },
        )
        with self.assertRaises(RuntimeError):
            assert_setup_allows_iteration(self.run_dir, resume=False)
        self.write_json(
            "reviews/setup-handoff.json",
            {"decisions": [{"status": "approved", "finding_ids": ["plausibility-velocity"]}]},
        )
        assert_setup_allows_iteration(self.run_dir, resume=False)

    async def test_recovery_tool_writes_current_evidence_plan(self):
        transcript = self.base / "healthy.trn"
        transcript.write_text(HEALTHY_TRANSCRIPT, encoding="utf-8")
        result = await evaluate_recovery_tool(str(self.run_dir), str(transcript), dry_run=True)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["state"], "HEALTHY")
        plan = RunArtifactStore(self.run_dir).path_for("derived/recovery_plan.json")
        self.assertTrue(plan.is_file())
        self.assertEqual(json.loads(plan.read_text(encoding="utf-8"))["state"], "HEALTHY")

    async def test_recovery_tool_non_dry_requires_write_grant(self):
        transcript = self.base / "healthy.trn"
        transcript.write_text(HEALTHY_TRANSCRIPT, encoding="utf-8")
        result = await evaluate_recovery_tool(str(self.run_dir), str(transcript), dry_run=False)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "recovery_failed")

    def test_recovery_tool_is_catalogued_in_solve_and_audit_phases(self):
        entry = CATALOG_BY_NAME["evaluate_recovery"]
        self.assertEqual(set(phases_for("evaluate_recovery")), {"solve", "post", "audit"})
        self.assertTrue(entry.toolkit_exposed)
        self.assertFalse(entry.fluent_write)


if __name__ == "__main__":
    unittest.main()
