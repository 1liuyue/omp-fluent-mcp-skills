"""Behavioral tests for workflow-step guards and MCP control tools."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.gate_projection import BLOCKER_CODE  # noqa: E402
from omp_platform.checks.gate_table import STEPS_PATH, default_contract  # noqa: E402
from omp_platform.checks.validate_run import Validator  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore, RunLayout  # noqa: E402
from omp_platform.permission_grant import load_grant, validate_grant  # noqa: E402
from omp_platform.signoff import validate_signoff  # noqa: E402
from omp_platform.workflow_steps import StepRequirementError, require_step  # noqa: E402
from pyfluent_mcp_compat._tool_catalog import CATALOG, CATALOG_BY_NAME, TOOL_STEPS  # noqa: E402
from pyfluent_mcp_compat.tool_registry import phases_for, workflow_phases  # noqa: E402
from pyfluent_mcp_compat.tool_control import (  # noqa: E402
    approve_gate_tool,
    create_run_tool,
    promote_round_tool,
    request_permission_grant_tool,
    revoke_grant_tool,
)


class WorkflowControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def make_run(self, *, case: str = "case80", task: str = "solve") -> Path:
        result = await create_run_tool(
            str(self.base),
            case=case,
            task=task,
            mode="resume",
            decision="WP4 workflow control test",
        )
        self.assertEqual(result["status"], "ok", result)
        return Path(result["run_dir"])

    def write_json(self, run_dir: Path, rel: str, payload: object) -> Path:
        return RunArtifactStore(run_dir).write_json(rel, payload)

    def read_json(self, run_dir: Path, rel: str) -> dict:
        return json.loads(RunArtifactStore(run_dir).path_for(rel).read_text(encoding="utf-8"))

    async def test_create_run_freezes_steps_and_returns_permission_prompt(self):
        run_dir = await self.make_run()
        self.assertRegex(run_dir.name, r"^case80-solve-\d{4}-\d{4}$")
        run = self.read_json(run_dir, "run.json")
        self.assertEqual(len(run["steps"]), 10)
        self.assertEqual(run["steps_sha256"], hashlib.sha256(STEPS_PATH.read_bytes()).hexdigest())
        self.assertEqual(run["steps"][0]["id"], "frame_run")
        self.assertIn("WP4 workflow control test", (run_dir / "README.md").read_text(encoding="utf-8"))
        self.assertTrue((self.base / "INDEX.md").is_file())
        invalid = await create_run_tool(
            str(self.base), case="Case 80", task="solve", mode="resume", decision="invalid"
        )
        self.assertEqual(invalid["error_code"], "invalid_run_name")

    async def test_same_minute_name_collision_uses_seconds(self):
        fixed = datetime(2026, 12, 13, 5, 20)
        with patch("pyfluent_mcp_compat.tool_control.datetime") as clock:
            clock.now.return_value = fixed
            first = await self.make_run()
            second = await self.make_run()
        self.assertEqual(first.name, "case80-solve-1213-0520")
        self.assertEqual(second.name, "case80-solve-1213-052000")

    async def test_validator_rejects_stale_frozen_steps(self):
        run_dir = await self.make_run()
        clean = Validator(run_dir, default_contract()).run_all(False)
        self.assertNotIn("workflow.steps-stale", {item["code"] for item in clean["structural_problems"]})
        run = self.read_json(run_dir, "run.json")
        run["steps"][0]["id"] = "changed"
        self.write_json(run_dir, "run.json", run)
        stale = Validator(run_dir, default_contract()).run_all(False)
        self.assertEqual(stale["exit_code"], 2)
        self.assertIn("workflow.steps-stale", {item["code"] for item in stale["structural_problems"]})

    async def test_permission_request_does_not_grant_until_confirmed(self):
        run_dir = await self.make_run()
        pending = await request_permission_grant_tool(str(run_dir))
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(
            [item["scope"] for item in pending["permission_options"]],
            ["read-only", "write-approved", "full-delegation"],
        )
        self.assertIsNone(load_grant(run_dir))
        denied = await request_permission_grant_tool(
            str(run_dir), action="confirm", scope="write-approved", grantor="operator"
        )
        self.assertEqual(denied["error_code"], "permission_unconfirmed")
        granted = await request_permission_grant_tool(
            str(run_dir),
            action="confirm",
            scope="write-approved",
            grantor="operator",
            confirmation="GRANT",
        )
        self.assertEqual(granted["status"], "granted")
        run = self.read_json(run_dir, "run.json")
        self.assertEqual(validate_grant(run, load_grant(run_dir)), [])
        revoked = await revoke_grant_tool(str(run_dir))
        self.assertEqual(revoked["status"], "revoked")
        self.assertTrue(validate_grant(run, load_grant(run_dir)))

    async def test_physical_pass_is_version_bound_and_stales_on_evidence_change(self):
        run_dir = await self.make_run()
        proof = self.write_json(run_dir, "derived/proof.json", {"value": 1})
        gates = self.read_json(run_dir, "gates.json")
        entry = next(item for item in gates["gates"] if item["name"] == "environment")
        entry.update(
            {
                "verdict": "EVIDENCE-COMPLETE",
                "evidence": ["derived/proof.json"],
                "criterion_ids": ["env-1"],
                "observed": {"value": 1, "units": "", "window": "test"},
            }
        )
        self.write_json(run_dir, "gates.json", gates)
        pending = await approve_gate_tool(str(run_dir), gate="environment")
        self.assertEqual(pending["status"], "pending")
        approved = await approve_gate_tool(
            str(run_dir),
            gate="environment",
            action="confirm",
            approver="named-operator",
            confirmation="APPROVE",
        )
        self.assertEqual(approved["status"], "approved", approved)
        self.assertEqual(validate_signoff(run_dir, approved["gate"]), [])
        proof.write_text('{"value": 2}', encoding="utf-8")
        self.assertIn("signoff subject is stale", validate_signoff(run_dir, approved["gate"]))

    async def test_delegated_pass_requires_full_delegation_grant(self):
        run_dir = await self.make_run()
        await request_permission_grant_tool(
            str(run_dir),
            action="confirm",
            scope="full-delegation",
            grantor="named-operator",
            confirmation="GRANT",
        )
        gates = self.read_json(run_dir, "gates.json")
        entry = next(item for item in gates["gates"] if item["name"] == "environment")
        entry["verdict"] = "EVIDENCE-COMPLETE"
        self.write_json(run_dir, "gates.json", gates)
        approved = await approve_gate_tool(
            str(run_dir),
            gate="environment",
            action="confirm",
            delegated=True,
            ai_approver="cfd-runner",
        )
        self.assertEqual(approved["status"], "approved", approved)
        self.assertEqual(approved["gate"]["approval_method"], "delegated")
        self.assertEqual(approved["gate"]["signoff"]["delegated_by"], "named-operator")
        self.assertEqual(validate_signoff(run_dir, approved["gate"]), [])

    async def test_fail_accepted_requires_named_consequence(self):
        run_dir = await self.make_run()
        gates = self.read_json(run_dir, "gates.json")
        entry = next(item for item in gates["gates"] if item["name"] == "environment")
        entry["verdict"] = "FAIL"
        self.write_json(run_dir, "gates.json", gates)
        denied = await approve_gate_tool(
            str(run_dir), gate="environment", action="confirm", verdict="FAIL-ACCEPTED", confirmation="ACCEPT"
        )
        self.assertEqual(denied["error_code"], "acceptance_unconfirmed")
        approved = await approve_gate_tool(
            str(run_dir),
            gate="environment",
            action="confirm",
            verdict="FAIL-ACCEPTED",
            confirmation="ACCEPT",
            accepted_by="named-operator",
            consequence="Accepted for handover only",
        )
        self.assertEqual(approved["status"], "approved", approved)
        self.assertEqual(approved["gate"]["verdict"], "FAIL-ACCEPTED")
        self.assertEqual(validate_signoff(run_dir, approved["gate"]), [])

    async def test_promote_round_blocks_open_gates_then_copies_current_case(self):
        run_dir = await self.make_run()
        case = self.base / "current.cas.h5"
        dat = self.base / "current.dat.h5"
        case.write_bytes(b"case")
        dat.write_bytes(b"data")
        blocked = await promote_round_tool(str(run_dir), version="v1", case_path=str(case), dat_path=str(dat))
        self.assertEqual(blocked["error_code"], "version_not_ready")
        gates = self.read_json(run_dir, "gates.json")
        for entry in gates["gates"]:
            entry["verdict"] = "N/A"
        self.write_json(run_dir, "gates.json", gates)
        # Canonical closure needs delivery=PASS, not merely "no blocking verdict".
        still_open = await promote_round_tool(str(run_dir), version="v1", case_path=str(case), dat_path=str(dat))
        self.assertEqual(still_open["error_code"], "version_not_ready")
        self.write_json(run_dir, "derived/delivery_proof.json", {"value": 1})
        delivery = next(entry for entry in gates["gates"] if entry["name"] == "delivery")
        delivery.update({"verdict": "EVIDENCE-COMPLETE", "evidence": ["derived/delivery_proof.json"]})
        self.write_json(run_dir, "gates.json", gates)
        approved = await approve_gate_tool(
            str(run_dir),
            gate="delivery",
            action="confirm",
            approver="named-operator",
            confirmation="APPROVE",
        )
        self.assertEqual(approved["status"], "approved", approved)
        self.assertTrue(approved["closure"]["closed"], approved)
        self.assertEqual(approved["overall"], "PASS")
        self.assertEqual(
            Validator(run_dir, default_contract()).run_all(False)["closure"],
            approved["closure"],
        )
        promoted = await promote_round_tool(str(run_dir), version="v1", case_path=str(case), dat_path=str(dat))
        self.assertEqual(promoted["status"], "promoted", promoted)
        self.assertTrue(promoted["closure"]["closed"], promoted)
        self.assertEqual((run_dir / "case" / case.name).read_bytes(), b"case")
        current = self.read_json(run_dir, "current.json")
        self.assertEqual(current["result_version"], "v1")
        self.assertEqual(current["signoff_status"], "pending-signoff")
        self.assertEqual(current["case_path"], f"case/{case.name}")

    async def test_fail_accepted_gate_clears_blocker_but_never_closes_or_promotes(self):
        source = self.base / "input.txt"
        source.write_text("offline accepted-failure input", encoding="utf-8")
        probe = self.base / "probe.json"
        probe.write_text(json.dumps({"tool_names": ["inspect_saved_case"]}), encoding="utf-8")
        created = await create_run_tool(
            str(self.base),
            case="case80",
            task="check",
            mode="resume",
            decision="accepted failure stays open",
            inputs=[f"case={source}"],
            adapter_probe=str(probe),
            adapter_inventory_kind="offline-reader",
        )
        self.assertEqual(created["status"], "ok", created)
        run_dir = Path(created["run_dir"])
        run = self.read_json(run_dir, "run.json")
        run["premises"] = {pid: False for pid in default_contract().premises}
        run["gates_declared"] = ["delivery"]
        run["status"] = "documented"
        run["conclusion_level"] = "documented"
        self.write_json(run_dir, "run.json", run)
        delivery = {
            "name": "delivery",
            "premise": "always",
            "criterion_ids": [],
            "verdict": "FAIL-ACCEPTED",
            "reason": "delivery miss accepted for handover",
            "observed": {"value": None, "units": "", "window": "final"},
            "evidence": ["run.json"],
            "evaluated_utc": run["created_utc"],
            "approver": None,
            "approval_method": None,
            "accepted_by": "named-operator",
            "consequence": "Handover only; delivery miss accepted",
            "signoff": None,
        }
        self.write_json(run_dir, "gates.json", {
            "contract_revision": run["contract_revision"],
            "gates": [delivery],
        })
        self.write_json(run_dir, "derived/preflight_bundle.json", {
            "overall_status": "FAIL",
            "blockers": [{"gate": "delivery", "code": "preflight.physics-oracle-failed"}],
            "checks": {},
        })

        # An unsigned acceptance keeps the preflight blocker as a structural finding.
        unsigned = Validator(run_dir, default_contract()).run_all(False)
        self.assertIn(BLOCKER_CODE, {item["code"] for item in unsigned["structural_problems"]})
        self.assertFalse(unsigned["closure"]["closed"])

        # Recording the named acceptance clears that blocker but never closes the run.
        delivery.update({"verdict": "FAIL", "accepted_by": None, "consequence": None})
        self.write_json(run_dir, "gates.json", {
            "contract_revision": run["contract_revision"],
            "gates": [delivery],
        })
        accepted = await approve_gate_tool(
            str(run_dir),
            gate="delivery",
            action="confirm",
            verdict="FAIL-ACCEPTED",
            confirmation="ACCEPT",
            accepted_by="named-operator",
            consequence="Handover only; delivery miss accepted",
        )
        self.assertEqual(accepted["status"], "approved", accepted)
        self.assertEqual(accepted["gate"]["verdict"], "FAIL-ACCEPTED")
        self.assertIsNone(accepted["gate"]["approver"])
        self.assertIsNone(accepted["gate"]["approval_method"])
        self.assertFalse(accepted["closure"]["closed"], accepted)
        self.assertEqual(accepted["overall"], "UNCLOSED")
        self.assertEqual(
            [(gate["name"], gate["verdict"]) for gate in accepted["closure"]["open_gates"]],
            [("delivery", "FAIL-ACCEPTED")],
        )
        self.assertEqual(self.read_json(run_dir, "current.json")["signoff_status"], "pending-signoff")

        report = Validator(run_dir, default_contract()).run_all(False)
        self.assertFalse(report["closure"]["closed"])
        self.assertEqual(report["closure"], accepted["closure"])
        self.assertNotIn(BLOCKER_CODE, {item["code"] for item in report["structural_problems"]})

        case = self.base / "current.cas.h5"
        dat = self.base / "current.dat.h5"
        case.write_bytes(b"case")
        dat.write_bytes(b"data")
        refused = await promote_round_tool(
            str(run_dir), version="v1", case_path=str(case), dat_path=str(dat)
        )
        self.assertEqual(refused["error_code"], "version_not_ready")
        self.assertIn("delivery=FAIL-ACCEPTED", refused["message"])
        self.assertFalse((run_dir / "case" / case.name).exists())

    async def test_promote_round_rejects_backward_version_before_copying_case(self):
        run_dir = await self.make_run()
        gates = self.read_json(run_dir, "gates.json")
        for entry in gates["gates"]:
            entry["verdict"] = "N/A"
        self.write_json(run_dir, "gates.json", gates)
        layout = RunLayout(run_dir)
        layout.create_version("v2")
        layout.write_current("v2")
        case = self.base / "old.cas.h5"
        dat = self.base / "old.dat.h5"
        case.write_bytes(b"old-case")
        dat.write_bytes(b"old-data")
        rejected = await promote_round_tool(str(run_dir), version="v1", case_path=str(case), dat_path=str(dat))
        self.assertEqual(rejected["error_code"], "version_not_forward")
        self.assertEqual(self.read_json(run_dir, "current.json")["result_version"], "v2")
        self.assertFalse((run_dir / "case" / case.name).exists())

    async def test_require_step_blocks_until_baseline_mesh_preflight_and_grant_exist(self):
        run_dir = await self.make_run()
        await request_permission_grant_tool(
            str(run_dir),
            action="confirm",
            scope="write-approved",
            grantor="named-operator",
            confirmation="GRANT",
        )
        with self.assertRaises(StepRequirementError) as ctx:
            require_step(run_dir, "execute_solve", capability="fluent-write")
        self.assertEqual(ctx.exception.step_id, "execute_solve")
        self.assertEqual(ctx.exception.recovery_route, "rollback-checkpoint")
        self.assertIn("derived/baseline.json", ctx.exception.missing_evidence)
        self.write_json(run_dir, "derived/baseline.json", {"zones": {}})
        self.write_json(run_dir, "derived/mesh.json", {"complete": False})
        self.write_json(run_dir, "derived/preflight_bundle.json", {"overall_status": "PASS", "blockers": []})
        with self.assertRaises(StepRequirementError):
            require_step(run_dir, "execute_solve", capability="fluent-write")
        self.write_json(run_dir, "derived/mesh.json", {"complete": True})
        step = require_step(run_dir, "execute_solve", capability="fluent-write")
        self.assertEqual(step["id"], "execute_solve")
        run = self.read_json(run_dir, "run.json")
        run["steps_sha256"] = "stale"
        self.write_json(run_dir, "run.json", run)
        with self.assertRaises(StepRequirementError):
            require_step(run_dir, "execute_solve", capability="fluent-write")

    def test_control_tools_are_catalogued_with_contract_aligned_phases(self):
        expected = {
            "create_run": {"frame"},
            "request_permission_grant": {"frame"},
            "approve_gate": {"audit"},
            "revoke_grant": {"frame", "mesh", "solve", "post", "audit"},
            "promote_round": {"post", "audit"},
            "list_artifacts": {"audit"},
            "show_artifact": {"audit"},
            "export_artifact": {"audit"},
        }
        for name, phases in expected.items():
            self.assertIn(name, CATALOG_BY_NAME)
            self.assertEqual(set(phases_for(name)), phases)
            self.assertTrue(CATALOG_BY_NAME[name].toolkit_exposed)
        contract = default_contract()
        self.assertIn("mesh-write", contract.steps["audit_inputs"].mutating)
        self.assertIn("fluent-write", contract.steps["validate_setup"].mutating)
        self.assertIn("solve", phases_for("compute_boundary_flux"))
        self.assertTrue(set(TOOL_STEPS) <= set(CATALOG_BY_NAME))
        self.assertTrue(all(step in contract.steps for steps in TOOL_STEPS.values() for step in steps))
        for entry in CATALOG:
            self.assertTrue(set(phases_for(entry.name)) <= set(workflow_phases()), entry.name)


if __name__ == "__main__":
    unittest.main()
