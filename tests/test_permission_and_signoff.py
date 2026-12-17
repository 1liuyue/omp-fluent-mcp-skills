"""WP3 contracts for Permission Grants and version-bound sign-off."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.gate_evaluator import evaluate_run_gates  # noqa: E402
from omp_platform.permission_grant import (  # noqa: E402
    create_grant,
    load_grant,
    require_grant,
    revoke_grant,
    validate_grant,
)
from omp_platform.signoff import (  # noqa: E402
    build_delegated_pass,
    build_signoff,
    validate_signoff,
)


def _entry(name: str = "inputs", evidence: list[str] | None = None) -> dict:
    return {
        "name": name,
        "premise": "always",
        "criterion_ids": [],
        "verdict": "PASS",
        "reason": "signed test",
        "observed": {"value": 1, "units": "1", "window": "final"},
        "evidence": evidence or ["derived/evidence.json"],
        "evaluated_utc": "2026-01-01T00:00:00Z",
        "approver": "operator:test",
        "approval_method": "operator-review",
        "accepted_by": None,
        "consequence": None,
    }


class PermissionGrantTest(unittest.TestCase):
    def test_missing_or_read_only_grant_blocks_fluent_write(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="fresh-solve", decision="solve test")
            with self.assertRaises(PermissionError):
                require_grant(run_dir, "fluent-write")
            create_grant(run_dir, grantor="operator:test", scope="read-only")
            with self.assertRaises(PermissionError):
                require_grant(run_dir, "fluent-write")

    def test_write_approved_and_full_delegation_scopes(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="fresh-solve", decision="solve test")
            create_grant(run_dir, grantor="operator:test", scope="write-approved")
            self.assertEqual(require_grant(run_dir, "fluent-write")["scope"], "write-approved")
            with self.assertRaises(PermissionError):
                require_grant(run_dir, "delegated-pass")
            revoke_grant(run_dir)
            create_grant(run_dir, grantor="operator:test", scope="full-delegation")
            self.assertEqual(require_grant(run_dir, "delegated-pass")["scope"], "full-delegation")

    def test_task_revision_and_revocation_invalidate_grant(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="fresh-solve", decision="solve test")
            create_grant(run_dir, grantor="operator:test", scope="write-approved")
            store = RunArtifactStore(run_dir)
            run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
            run_doc["objective"]["decision"] = "changed task"
            store.write_json("run.json", run_doc)
            self.assertIn("permission grant task hash is stale", validate_grant(run_doc, load_grant(run_dir)))
            run_doc["objective"]["decision"] = "solve test"
            run_doc["contract_revision"] = 5
            store.write_json("run.json", run_doc)
            self.assertIn("permission grant contract revision is stale", validate_grant(run_doc, load_grant(run_dir)))
            run_doc["contract_revision"] = 4
            store.write_json("run.json", run_doc)
            revoke_grant(run_dir)
            with self.assertRaises(PermissionError):
                require_grant(run_dir, "fluent-write")


class VersionBoundSignoffTest(unittest.TestCase):
    def test_physical_signoff_detects_evidence_change(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="audit", decision="signoff test")
            store = RunArtifactStore(run_dir)
            store.write_derived("evidence.json", {"value": 1})
            entry = _entry()
            entry["signoff"] = build_signoff(
                run_dir, entry, approver=entry["approver"], approval_method=entry["approval_method"]
            )
            self.assertEqual(validate_signoff(run_dir, entry), [])
            store.write_derived("evidence.json", {"value": 2})
            self.assertIn("signoff subject is stale", validate_signoff(run_dir, entry))

    def test_delegated_pass_requires_active_full_delegation(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="audit", decision="delegated test")
            store = RunArtifactStore(run_dir)
            store.write_derived("evidence.json", {"value": 1})
            create_grant(run_dir, grantor="operator:test", scope="full-delegation")
            entry = _entry()
            entry["signoff"] = build_delegated_pass(run_dir, entry, ai_approver="ai:runner")
            entry["approver"] = "ai:runner"
            entry["approval_method"] = "delegated"
            self.assertEqual(validate_signoff(run_dir, entry), [])
            revoke_grant(run_dir)
            self.assertTrue(validate_signoff(run_dir, entry))

    def test_evaluator_preserves_valid_signoff_and_drops_stale_signoff(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="audit", decision="evaluator signoff test")
            store = RunArtifactStore(run_dir)
            store.write_derived("evidence.json", {"value": 1})
            entry = _entry()
            entry["signoff"] = build_signoff(
                run_dir, entry, approver=entry["approver"], approval_method=entry["approval_method"]
            )
            gates_path = store.path_for("gates.json")
            gates_doc = json.loads(gates_path.read_text(encoding="utf-8"))
            gates_doc["gates"] = [entry]
            store.write_json("gates.json", gates_doc)
            plan = {"inputs": {
                "verdict": "EVIDENCE-COMPLETE", "reason": "measured", "evidence": ["derived/evidence.json"],
                "observed": {"value": 1, "units": "1", "window": "final"},
            }}
            kept = evaluate_run_gates(plan, declared=["inputs"], run_dir=run_dir)[0]
            self.assertEqual(kept["verdict"], "PASS")
            self.assertEqual(kept["approver"], "operator:test")
            store.write_derived("evidence.json", {"value": 2})
            dropped = evaluate_run_gates(plan, declared=["inputs"], run_dir=run_dir)[0]
            self.assertEqual(dropped["verdict"], "EVIDENCE-COMPLETE")
            self.assertIsNone(dropped["signoff"])


if __name__ == "__main__":
    unittest.main()
