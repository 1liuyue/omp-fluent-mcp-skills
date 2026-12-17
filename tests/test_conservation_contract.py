"""Conservation PASS rejects an inflated denominator and an unreceipted label."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "packages" / "omp-fluent-mcp" / "src"
VECTORS = Path(__file__).resolve().parent / "fixtures" / "denominator_vectors.json"
sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.gate_table import default_contract  # noqa: E402
from omp_platform.checks.validate_run import Validator  # noqa: E402


def _fluxes(**overrides):
    record = {
        "metric_id": "outlet-flow",
        "accuracy": "flux-report",
        "sign_convention": "positive = inflow",
        "flux_set": ["inlet", "outlet"],
        "surfaces": [
            {"name": "inlet", "value": 10.0},
            {"name": "outlet", "value": -9.0},
        ],
        "denominator": {
            "mode": "total-inflow",
            "definition": "sum of positive signed fluxes",
            "value": 10.0,
        },
        "reported_net": 1.0,
        "recomputed_net": 1.0,
        "net_difference": 0.0,
        "relative": 0.1,
        "relative_criterion_id": "flow-tolerance",
        "single_sided": False,
    }
    record.update(overrides)
    return record


def _default_receipts(fluxes):
    surfaces = fluxes["surfaces"]
    accuracy = fluxes.get("accuracy")
    if accuracy == "flux-report":
        path = "derived/flux-report.json"
        for surface in surfaces:
            surface.setdefault("source", path)
        return {
            path: {
                "status": "ok",
                "accuracy": "flux-report",
                "command": "results/report/fluxes/mass_flow",
                "values": [
                    {"surface": surface["name"], "value": surface["value"]}
                    for surface in surfaces
                ],
            }
        }
    if accuracy == "dpf-reconstruction":
        receipts = {}
        for surface in surfaces:
            path = f"derived/dpf-{surface['name']}.json"
            surface.setdefault("source", path)
            receipts[path] = {
                "status": "ok",
                "tool": "dpf_probe_results",
                "quantity": "surface-flux",
                "flux": {
                    "surface": surface["name"],
                    "operator": "result.mass_flow_rate",
                    "total_kg_s": surface["value"],
                },
            }
        return receipts
    return {}


def _codes(fluxes, threshold=0.2, receipts=None):
    if receipts is None:
        receipts = _default_receipts(fluxes)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "derived").mkdir()
        (root / "derived" / "fluxes.json").write_text(json.dumps(fluxes), encoding="utf-8")
        for relative, payload in receipts.items():
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(payload), encoding="utf-8")
        validator = Validator(root, default_contract())
        validator.criteria = {
            "flow-tolerance": {
                "metric_id": "outlet-flow",
                "operator": "<=",
                "threshold": threshold,
            }
        }
        validator._check_gate_specifics("conservation", {
            "verdict": "PASS", "evidence": ["derived/fluxes.json"],
            "criterion_ids": ["flow-tolerance"],
        }, "gates.json:conservation")
        return [finding.code for finding in validator.findings]


class ConservationContractTests(unittest.TestCase):
    def test_a_recomputed_total_inflow_balance_passes(self):
        self.assertEqual(_codes(_fluxes()), [])

    def test_outflow_positive_convention_does_not_pass(self):
        codes = _codes(_fluxes(sign_convention="positive = outflow"))
        self.assertIn("conservation.fluxes", codes)

    def test_an_inflated_denominator_does_not_pass(self):
        codes = _codes(
            _fluxes(
                denominator={
                    "mode": "total-inflow",
                    "definition": "sum of positive signed fluxes",
                    "value": 1000.0,
                },
                relative=0.001,
            )
        )
        self.assertIn("conservation.denominator", codes)

    def test_a_reference_denominator_is_not_recomputed_from_the_surfaces(self):
        codes = _codes(
            _fluxes(
                denominator={
                    "mode": "reference",
                    "definition": "external design flow",
                    "value": 2.0,
                },
                relative=0.5,
            ),
            threshold=0.5,
        )
        self.assertNotIn("conservation.denominator", codes)
        self.assertEqual(codes, [])

    def test_surface_integral_accuracy_cannot_support_pass(self):
        codes = _codes(_fluxes(accuracy="surface-integral"))
        self.assertEqual(codes, ["conservation.accuracy"])

    def test_a_handwritten_flux_report_label_is_not_a_receipt(self):
        codes = _codes(_fluxes(), receipts={})
        self.assertIn("conservation.receipt", codes)

    def test_a_flux_report_value_must_match_the_receipt(self):
        fluxes = _fluxes()
        receipts = _default_receipts(fluxes)
        receipts["derived/flux-report.json"]["values"][0]["value"] = 11.0
        codes = _codes(fluxes, receipts=receipts)
        self.assertIn("conservation.receipt", codes)

    def test_a_matching_dpf_surface_flux_receipt_can_pass(self):
        codes = _codes(_fluxes(accuracy="dpf-reconstruction"))
        self.assertEqual(codes, [])

    def test_denominator_modes_match_the_shared_vectors(self):
        rows = json.loads(VECTORS.read_text(encoding="utf-8"))
        for row in rows:
            values = row["surfaces"]
            surfaces = [{"name": str(index), "value": value} for index, value in enumerate(values)]
            net = sum(values)
            expected = row["expected"]
            fluxes = _fluxes(
                surfaces=surfaces, reported_net=net, recomputed_net=net, net_difference=0,
                denominator={"mode": row["mode"], "value": expected, "definition": "fixture"},
                relative=abs(net) / expected,
            )
            codes = _codes(fluxes, threshold=100)
            self.assertNotIn("conservation.denominator", codes, row["mode"])
            fluxes["denominator"]["value"] *= 2
            self.assertIn("conservation.denominator", _codes(fluxes, threshold=100), row["mode"])
