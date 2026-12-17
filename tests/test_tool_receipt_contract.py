"""Saved MCP tool output is accepted verbatim as skill conservation evidence."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"))
sys.path.insert(0, str(ROOT / "packages" / "omp-fluent-mcp" / "src"))
sys.path.insert(0, str(ROOT / "packages" / "omp-fluent-mcp" / "tests"))

from gate_table import default_contract  # noqa: E402
from pyfluent_mcp_compat.tools import companion_domain_tools  # noqa: E402
from test_tools_surface import ARGS_OK, _backend, _flux_backend  # noqa: E402
from validate_run import Validator  # noqa: E402

SURFACE_REPORT = """Mass Flow Rate                                       [kg/s]
------------------------------------------------------------------
                       cold-inlet                         10.0
                           outlet                         -9.0
                                Net                        1.0
"""


def _call(tool_name, backend, **kwargs):
    tool = next(item for item in companion_domain_tools() if item.spec.name == tool_name)
    return asyncio.run(tool.handler(backend, **kwargs))


def _new_layout_run(root):
    (root / ".evidence" / "v1" / "evidence").mkdir(parents=True, exist_ok=True)
    (root / ".evidence" / "run.json").write_text("{}", encoding="utf-8")


def _findings(root, source, accuracy, names, verdict, disclosure=None):
    fluxes = {
        "metric_id": "outlet-flow",
        "accuracy": accuracy,
        "sign_convention": "positive = inflow",
        "flux_set": names,
        "surfaces": [
            {"name": name, "value": value, "source": source}
            for name, value in zip(names, (10.0, -9.0))
        ],
        "denominator": {"mode": "total-inflow", "definition": "inflow", "value": 10.0},
        "reported_net": 1.0,
        "recomputed_net": 1.0,
        "net_difference": 0.0,
        "relative": 0.1,
        "relative_criterion_id": "flow-tolerance",
        "single_sided": False,
    }
    if disclosure:
        fluxes["precision_disclosure"] = disclosure
    derived = root / ".evidence" / "v1" / "evidence" if (root / ".evidence").is_dir() else root / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    (derived / "fluxes.json").write_text(json.dumps(fluxes), encoding="utf-8")
    validator = Validator(root, default_contract())
    validator.criteria = {
        "flow-tolerance": {"metric_id": "outlet-flow", "operator": "<=", "threshold": 0.2}
    }
    validator._check_gate_specifics(
        "conservation",
        {"verdict": verdict, "evidence": ["derived/fluxes.json"], "criterion_ids": ["flow-tolerance"]},
        "gates.json:conservation",
    )
    return [finding.code for finding in validator.findings]


class SavedToolOutputTests(unittest.TestCase):
    def test_surface_integral_output_is_a_fallback_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _new_layout_run(root)
            receipt = _call(
                "compute_surface_integral", _backend(ARGS_OK, stdout=SURFACE_REPORT),
                operation="mass_flow_rate", field="mass_flow_rate", receipt_run_dir=directory,
                surfaces=["cold-inlet", "outlet"], domain="mixture",
            )
            self.assertEqual(receipt["status"], "ok")
            codes = _findings(
                root, receipt["receipt"], "surface-integral", ["cold-inlet", "outlet"],
                "EVIDENCE-COMPLETE", disclosure="Flux Report unavailable on build 10192",
            )
        self.assertEqual(codes, [])

    def test_boundary_flux_output_is_a_flux_report_receipt(self):
        receipt = _call("compute_boundary_flux", _flux_backend(), zones=["inlet", "outlet"])
        self.assertEqual(receipt["status"], "ok")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
            self.assertEqual(_findings(root, "receipt.json", "flux-report",
                                       ["inlet", "outlet"], "EVIDENCE-COMPLETE"), [])

    def test_single_phase_inactive_domain_boundary_flux_receipt_supports_conservation_pass(self):
        backend = _flux_backend()
        backend.get_command_arguments.return_value = {
            "arguments": {
                "zones": {"is_active": True, "allowed_values": ["inlet", "outlet"]},
                "domain": {"type_hint": "String", "is_active": False},
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _new_layout_run(root)
            receipt = _call(
                "compute_boundary_flux",
                backend,
                zones=["inlet", "outlet"],
                receipt_run_dir=directory,
            )
            self.assertEqual(receipt["status"], "ok")
            self.assertEqual(receipt["accuracy"], "flux-report")
            self.assertIsNone(receipt["domain"])
            self.assertEqual(
                _findings(root, receipt["receipt"], "flux-report", ["inlet", "outlet"], "PASS"),
                [],
            )

    @unittest.skipUnless(
        (ROOT / "runs" / "stack-60pct-20261115" / "run.json").is_file(),
        "historical run runs/stack-60pct-20261115 not migrated",
    )
    def test_historical_native_measurement_still_matches_its_receipt(self):
        root = ROOT / "runs" / "stack-60pct-20261115"
        run = json.loads((root / "run.json").read_text(encoding="utf-8"))
        gates = json.loads((root / "gates.json").read_text(encoding="utf-8"))
        entry = next(gate for gate in gates["gates"] if gate["name"] == "conservation")
        self.assertEqual(entry["verdict"], "PASS")  # Historical verdict, not a new sign-off.
        validator = Validator(root, default_contract())
        validator.criteria = {item["id"]: item for item in run["criteria"]}
        validator._check_gate_specifics("conservation", entry, "gates.json:conservation")
        self.assertEqual(validator.findings, [])
        report = Validator(root, default_contract()).run_all(check_inputs=True)
        self.assertEqual(report["status"], "STALE")
        self.assertFalse(report["inputs_rechecked"])
        self.assertEqual([item["code"] for item in report["structural_problems"]], ["contract.stale"])

    def test_stale_contract_run_reports_stale_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _new_layout_run(root)
            (root / ".evidence" / "run.json").write_text(
                json.dumps({"schema_version": 4, "contract_revision": 1}),
                encoding="utf-8",
            )
            receipt = _call(
                "compute_boundary_flux",
                _flux_backend(),
                zones=["inlet", "outlet"],
                receipt_run_dir=directory,
            )
            self.assertEqual(receipt["status"], "ok")
            codes = _findings(root, receipt["receipt"], "flux-report", ["inlet", "outlet"], "PASS")
            self.assertEqual(codes, [])
            report = Validator(root, default_contract()).run_all(check_inputs=True)
        self.assertEqual(report["status"], "STALE")
        self.assertFalse(report["inputs_rechecked"])
        self.assertEqual([item["code"] for item in report["structural_problems"]], ["contract.stale"])


if __name__ == "__main__":
    unittest.main()
