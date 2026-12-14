"""End-to-end revision-4 closure with named Physical PASS sign-offs."""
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

from gate_table import default_contract  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from pyfluent_mcp_compat.tool_control import approve_gate_tool, create_run_tool  # noqa: E402
from validate_run import Validator  # noqa: E402


class WorkflowFullClosureTests(unittest.IsolatedAsyncioTestCase):
    async def test_revision_four_run_closes_with_named_physical_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "input.txt"
            source.write_text("offline closure input", encoding="utf-8")
            probe = base / "probe.json"
            probe.write_text(json.dumps({"tool_names": ["inspect_saved_case"]}), encoding="utf-8")
            created = await create_run_tool(
                str(base),
                case="case80",
                task="check",
                mode="post-only",
                decision="Full revision-4 offline closure drill",
                inputs=[f"geometry={source}"],
                adapter_probe=str(probe),
                adapter_inventory_kind="offline-reader",
            )
            self.assertEqual(created["status"], "ok", created)
            run_dir = Path(created["run_dir"])
            self.assertTrue((base / "INDEX.md").is_file())
            self.assertIn("Full revision-4 offline closure drill", (run_dir / "README.md").read_text(encoding="utf-8"))

            store = RunArtifactStore(run_dir)
            run = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
            contract = default_contract()
            run["premises"] = {pid: False for pid in contract.premises}
            run["gates_declared"] = ["environment", "inputs", "baseline_audit", "delivery"]
            run["environment"]["compatibility"] = {
                "verdict": "offline-qualified",
                "official_support": "offline reader route",
                "runtime_compatibility": "verified by offline probe",
                "runtime_line": "offline-reader",
                "mutations_allowed": False,
            }
            run["status"] = "delivered"
            run["conclusion_level"] = "verified"
            store.write_json("run.json", run)
            store.write_derived("baseline.json", {"zones": {}, "offline": True})

            evidence = {
                "environment": ["raw/probe-adapter.json"],
                "inputs": ["run.json"],
                "baseline_audit": ["derived/baseline.json"],
                "delivery": ["run.json", "events.jsonl", "gates.json", "outputs.json"],
            }
            gates = {"contract_revision": 4, "gates": []}
            for name in run["gates_declared"]:
                gates["gates"].append(
                    {
                        "name": name,
                        "premise": "always",
                        "criterion_ids": [],
                        "verdict": "EVIDENCE-COMPLETE",
                        "reason": "offline closure fixture",
                        "observed": {"value": None, "units": "", "window": "fixture"},
                        "evidence": evidence[name],
                        "evaluated_utc": run["created_utc"],
                        "approver": None,
                        "approval_method": None,
                        "accepted_by": None,
                        "consequence": None,
                        "signoff": None,
                    }
                )
            store.write_json("gates.json", gates)

            for name in run["gates_declared"]:
                approved = await approve_gate_tool(
                    str(run_dir),
                    gate=name,
                    action="confirm",
                    approver="named-operator",
                    confirmation="APPROVE",
                )
                self.assertEqual(approved["status"], "approved", approved)

            result = Validator(run_dir, contract).run_all(True)
            self.assertEqual(result["exit_code"], 0, result)
            self.assertEqual(result["closure"]["closed"], True)
            current = json.loads(store.path_for("current.json").read_text(encoding="utf-8"))
            self.assertEqual(current["signoff_status"], "signed")
            manifest = json.loads(store.path_for("manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["current"]["signoff_status"], "signed")
            summary = (run_dir / "README.md").read_text(encoding="utf-8")
            self.assertIn("named-operator", summary)
            self.assertIn("PASS", summary)


if __name__ == "__main__":
    unittest.main()
