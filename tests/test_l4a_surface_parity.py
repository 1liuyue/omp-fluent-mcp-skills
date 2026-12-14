"""LA-3: MCP, Gate Projection and Human Summary share one L4a receipt envelope.

The MCP response carries ``call_status`` next to the receipt's own
``evidence_status`` and its persisted locator. The Tool Surface adds only
tool/route identity, and both the gate plan and Human Summary read the same
stable receipt fields instead of per-file temporary producer keys.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (
    ROOT,
    ROOT / "mcp-compat" / "src",
    ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts",
):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.human_summary import render_human_summary  # noqa: E402
from omp_platform.l4a_gate_plan import build_l4a_gate_plan  # noqa: E402
from omp_platform.l4a_projection import l4a_envelope  # noqa: E402
from pyfluent_mcp_compat.sop_tools import (  # noqa: E402
    audit_yplus_distribution_tool,
    compute_gci_sensitivity_tool,
)
from pyfluent_mcp_compat.tool_registry import COMPAT_ROUTE  # noqa: E402
from pyfluent_mcp_compat.tools import companion_domain_tools  # noqa: E402

FILENAME = "l4a_yplus_audit.json"
LOCATOR = f"derived/{FILENAME}"


class L4aSurfaceParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "run"
        init_run(self.run_dir, mode="post-only", decision="LA-3 surface parity")

    def _yplus(self, values: list[float], **kwargs):
        return asyncio.run(
            audit_yplus_distribution_tool(
                yplus_values=values,
                face_areas=[1.0] * len(values),
                wall_treatment="standard-wall-fn",
                run_dir=str(self.run_dir),
                **kwargs,
            )
        )

    def test_call_status_ok_coexists_with_fail_and_warn_evidence(self) -> None:
        failed = self._yplus([1.0, float("nan"), -3.0])
        self.assertEqual(failed["status"], "ok")
        self.assertEqual(failed["call_status"], "ok")
        self.assertEqual(failed["evidence_status"], "FAIL")
        self.assertEqual(failed["receipt_locator"], LOCATOR)

        warned = self._yplus([5.0, 40.0, 40.0, 40.0, 40.0])
        self.assertEqual(warned["call_status"], "ok")
        self.assertEqual(warned["evidence_status"], "WARN")
        self.assertEqual(warned["receipt_locator"], LOCATOR)

    def test_response_receipt_matches_the_persisted_receipt(self) -> None:
        response = self._yplus([1.0, float("nan")])
        receipt = response["yplus_audit"]
        persisted = json.loads(
            RunArtifactStore(self.run_dir).path_for(LOCATOR).read_text(encoding="utf-8")
        )
        self.assertEqual(receipt, persisted)
        self.assertEqual(response["evidence_status"], persisted["evidence_status"])
        self.assertEqual(response["receipt_locator"], persisted["locator"])

    def test_tool_surface_adds_only_tool_and_route_identity(self) -> None:
        tool = next(
            item for item in companion_domain_tools()
            if item.spec.name == "audit_yplus_distribution"
        )
        result = asyncio.run(
            tool.handler(
                yplus_values=[40.0, 40.0],
                face_areas=[1.0, 1.0],
                wall_treatment="standard-wall-fn",
                run_dir=str(self.run_dir),
            )
        )
        self.assertEqual(result["tool"], "audit_yplus_distribution")
        self.assertEqual(result["route"], COMPAT_ROUTE)
        identity = {
            key: value
            for key, value in result.items()
            if key in {"tool", "route", "tool_name", "route_name"}
        }
        self.assertEqual(
            identity, {"tool": "audit_yplus_distribution", "route": COMPAT_ROUTE}
        )
        self.assertNotIn("tool", result["yplus_audit"])
        self.assertNotIn("route", result["yplus_audit"])
        self.assertEqual(result["call_status"], "ok")
        self.assertEqual(result["evidence_status"], result["yplus_audit"]["evidence_status"])

    def test_gate_plan_and_human_summary_read_the_same_envelope(self) -> None:
        response = self._yplus([1.0, float("nan"), -3.0])
        receipt = response["yplus_audit"]
        envelope = l4a_envelope(receipt)

        plan = build_l4a_gate_plan(self.run_dir)
        self.assertEqual(plan["wall_resolution"]["verdict"], "FAIL")
        self.assertEqual(plan["wall_resolution"]["envelope"], envelope)
        self.assertEqual(plan["wall_resolution"]["envelope"]["status"], response["evidence_status"])

        text = render_human_summary(self.run_dir)
        self.assertIn(f"`{LOCATOR}`", text)
        self.assertIn("evidence_status=`FAIL`", text)
        self.assertIn("confidence=`INSUFFICIENT`", text)
        self.assertIn("rollback=`L0`", text)
        self.assertIn(receipt["confidence"]["limitations"][0], text)
        self.assertIn(receipt["warnings"][0], text)

    def test_sensitivity_only_gci_receipt_stays_in_the_stable_envelope(self) -> None:
        response = asyncio.run(
            compute_gci_sensitivity_tool(
                n_fine=18000,
                n_medium=8000,
                n_coarse=4500,
                phi_fine=10.0,
                phi_medium=9.0,
                phi_coarse=1.0,
                dim=2,
                run_dir=str(self.run_dir),
            )
        )
        receipt = response["gci"]
        self.assertEqual(response["call_status"], "ok")
        self.assertEqual(response["evidence_status"], "WARN")
        self.assertEqual(response["receipt_locator"], "derived/l4a_gci.json")
        self.assertTrue(receipt["sensitivity"]["sensitivity_only"])

        plan = build_l4a_gate_plan(self.run_dir)
        self.assertEqual(plan["grid_independence"]["envelope"]["status"], "WARN")
        self.assertTrue(plan["grid_independence"]["envelope"]["sensitivity_only"])
        self.assertEqual(plan["grid_independence"]["verdict"], "UNKNOWN")
        self.assertIn("confidence=`LOW`", render_human_summary(self.run_dir))

    def test_gate_projection_ignores_temporary_producer_keys(self) -> None:
        RunArtifactStore(self.run_dir).write_json(
            "derived/l4a_sensitivity.json",
            {
                "schema_version": "l4a-evidence-receipt/1",
                "kind": "l4a_sensitivity",
                "producer": "gci_sensitivity",
                "status": "EVIDENCE-COMPLETE",
                "evidence_status": "EVIDENCE-COMPLETE",
                "confidence": {"level": "HIGH", "limitations": []},
                "sensitivity": {},
                "rollback": {"required": False, "target": None},
                "warnings": [],
                # Stale per-file producer keys must not drive projection.
                "sensitivity_only": True,
                "rollback_target": "L0",
                "rollback_reason": "stale rollback",
            },
        )
        plan = build_l4a_gate_plan(self.run_dir)
        self.assertEqual(plan["grid_independence"]["verdict"], "EVIDENCE-COMPLETE")
        self.assertNotIn("delivery", plan)


if __name__ == "__main__":
    unittest.main()
