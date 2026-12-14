"""Regression tests for the EVIDENCE-COMPLETE verdict and route field.

PASS is a named human/vision sign-off, not a mechanical schema verdict; a
surface-integral balance can reach EVIDENCE-COMPLETE with an explicit
precision disclosure but never PASS. Companion tool results name their route.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "mcp-compat" / "src"))

from gate_table import default_contract  # noqa: E402
from validate_run import Validator  # noqa: E402
from omp_platform.signoff import build_signoff  # noqa: E402


def _valid_fluxes():
    return {
        "metric_id": "outlet-flow",
        "accuracy": "surface-integral",
        "sign_convention": "positive = inflow",
        "flux_set": ["inlet", "outlet"],
        "surfaces": [
            {"name": "inlet", "value": 10.0, "source": "derived/si-inlet.json"},
            {"name": "outlet", "value": -9.0, "source": "derived/si-outlet.json"},
        ],
        "denominator": {
            "mode": "total-inflow", "definition": "sum of positive fluxes", "value": 10.0,
        },
        "reported_net": 1.0,
        "recomputed_net": 1.0,
        "net_difference": 0.0,
        "relative": 0.1,
        "relative_criterion_id": "flow-tolerance",
        "single_sided": False,
    }


def _receipt(surface, value):
    return {
        "status": "ok",
        "tool": "compute_surface_integral",
        "values": [{"surface": surface, "value": value}],
    }


def _conservation_findings(fluxes, signed, disclosure=None, receipt=_receipt):
    payload = dict(fluxes)
    if disclosure is not None:
        payload["precision_disclosure"] = disclosure
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "derived").mkdir()
        (root / "derived" / "fluxes.json").write_text(json.dumps(payload), encoding="utf-8")
        for surface in payload["surfaces"]:
            body = receipt(surface["name"], surface["value"])
            if body is not None:
                (root / surface["source"]).write_text(json.dumps(body), encoding="utf-8")
        validator = Validator(root, default_contract())
        validator.criteria = {
            "flow-tolerance": {"metric_id": "outlet-flow", "operator": "<=", "threshold": 0.2}
        }
        validator._check_gate_specifics("conservation", {
            "verdict": "PASS" if signed else "EVIDENCE-COMPLETE",
            "evidence": ["derived/fluxes.json"], "criterion_ids": ["flow-tolerance"],
        }, "gates.json:conservation")
        return [finding.code for finding in validator.findings]


class ConservationEvidenceCompleteTests(unittest.TestCase):
    def test_surface_integral_reaches_evidence_complete_with_disclosure(self):
        self.assertEqual(
            _conservation_findings(
                _valid_fluxes(), signed=False, disclosure="Flux Report unavailable on build 10192"
            ),
            [],
        )

    def test_surface_integral_without_disclosure_is_blocked(self):
        self.assertIn(
            "conservation.precision-disclosure",
            _conservation_findings(_valid_fluxes(), signed=False),
        )

    def test_fallback_without_saved_receipts_is_blocked(self):
        codes = _conservation_findings(
            _valid_fluxes(), signed=False, disclosure="lower precision", receipt=lambda n, v: None
        )
        self.assertIn("path.missing", codes)

    def test_fallback_value_must_match_its_receipt(self):
        codes = _conservation_findings(
            _valid_fluxes(), signed=False, disclosure="lower precision",
            receipt=lambda n, v: _receipt(n, v * 7),
        )
        self.assertIn("conservation.receipt", codes)

    def test_failed_fallback_receipt_is_blocked(self):
        codes = _conservation_findings(
            _valid_fluxes(), signed=False, disclosure="lower precision",
            receipt=lambda n, v: {"status": "error", "tool": "compute_surface_integral"},
        )
        self.assertIn("conservation.receipt", codes)

    def test_surface_integral_still_cannot_support_pass(self):
        self.assertIn(
            "conservation.accuracy",
            _conservation_findings(
                _valid_fluxes(), signed=True, disclosure="declared but still lower precision"
            ),
        )


class PassApproverTests(unittest.TestCase):
    def _gate_findings(self, entry):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "derived").mkdir()
            (root / "derived" / "evidence.json").write_text("{}", encoding="utf-8")
            full = {
                "name": "inputs",
                "premise": "always",
                "criterion_ids": [],
                "verdict": entry["verdict"],
                "reason": "",
                "observed": {"value": None, "units": "", "window": ""},
                "evidence": ["derived/evidence.json"],
                "evaluated_utc": "2026-01-01T00:00:00Z",
                "approver": entry.get("approver"),
                "approval_method": entry.get("approval_method"),
                "accepted_by": None,
                "consequence": None,
            }
            run_doc = {"contract_revision": 1, "mode": "audit", "premises": {}, "inputs": [], "objective": {"decision": "test"}}
            (root / "run.json").write_text(json.dumps(run_doc), encoding="utf-8")
            if full["verdict"] == "PASS":
                full["signoff"] = build_signoff(
                    root, full, approver=full["approver"], approval_method=full["approval_method"]
                )
            (root / "gates.json").write_text(
                json.dumps({"contract_revision": 1, "gates": [full]}), encoding="utf-8"
            )
            validator = Validator(root, default_contract())
            validator.run = run_doc
            validator.declared = set()
            validator.validate_gates()
            return [finding.code for finding in validator.findings]

    def test_pass_without_approver_is_an_overclaim(self):
        codes = self._gate_findings({"verdict": "PASS", "approver": None, "approval_method": None})
        self.assertIn("gate.approver", codes)

    def test_pass_with_named_approver_and_visual_method_is_allowed(self):
        codes = self._gate_findings(
            {"verdict": "PASS", "approver": "operator:liuyue", "approval_method": "operator-visual"}
        )
        self.assertEqual(codes, [])

    def test_receipt_only_method_cannot_sign_pass(self):
        codes = self._gate_findings(
            {"verdict": "PASS", "approver": "operator:liuyue", "approval_method": "receipt-only"}
        )
        self.assertIn("gate.approver", codes)

    def test_evidence_complete_needs_no_approver(self):
        codes = self._gate_findings(
            {"verdict": "EVIDENCE-COMPLETE", "approver": None, "approval_method": None}
        )
        self.assertEqual(codes, [])

    def test_evidence_complete_with_approver_is_rejected(self):
        codes = self._gate_findings(
            {"verdict": "EVIDENCE-COMPLETE", "approver": "operator:x", "approval_method": None}
        )
        self.assertIn("gate.approver", codes)


class RouteFieldTests(unittest.TestCase):
    def test_every_companion_tool_result_names_its_tool_and_route(self):
        from pyfluent_mcp_compat.annotations import COMPANION_TOOL_ANNOTATIONS
        from pyfluent_mcp_compat.tools import COMPAT_ROUTE, companion_domain_tools

        tools = {tool.spec.name: tool for tool in companion_domain_tools()}
        self.assertEqual(set(tools), set(COMPANION_TOOL_ANNOTATIONS))
        out = asyncio.run(tools["compute_flux_balance"].handler(None, surface_flows={"inlet": 1.0, "outlet": -1.0}))
        self.assertEqual(out["tool"], "compute_flux_balance")
        self.assertEqual(out["route"], COMPAT_ROUTE)


if __name__ == "__main__":
    unittest.main()
