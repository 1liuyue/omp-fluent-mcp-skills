"""One injected defect per case. A silent pass is a leak; leak rate must be 0."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.benchmark_contract import frozen_benchmark  # noqa: E402
from omp_platform.checks.corrector_ledger import build_ledger  # noqa: E402
from omp_platform.checks.evidence_checks.convergence import check_convergence  # noqa: E402
from omp_platform.checks.evidence_checks.setup_plausibility import (  # noqa: E402
    assert_setup_allows_iteration,
    check_setup_plausibility,
    pre_solve_disposition,
)
from omp_platform.checks.figure_qc import _field_checks  # noqa: E402
from omp_platform.checks.gate_table import default_contract  # noqa: E402
from omp_platform.checks.validate_run import Validator  # noqa: E402

_STACK_SCRIPTS = ROOT / "projects" / "stack-legacy" / "scripts"
if _STACK_SCRIPTS.is_dir():
    sys.path.insert(0, str(_STACK_SCRIPTS))
    from close_load_run import close_run  # noqa: E402
    from run_load_case import main as load_case_main  # noqa: E402
else:
    close_run = None
    load_case_main = None

def _caught(ok: bool) -> bool:
    return ok


class GateSensitivityTest(unittest.TestCase):
    def test_each_injected_defect_is_reported(self):
        leaks: list[str] = []

        def expect(name: str, caught: bool) -> None:
            if not caught:
                leaks.append(name)

        old = "solution is converged\niter continuity time/iter\n1 1e-8 0:00:01\n"
        new = "iter continuity time/iter\n1 1e-1 0:00:01\n2 1e-1 0:00:01\n"
        text = old + new
        resumed = check_convergence(
            text,
            [{"id": "c", "kind": "residual", "metric_id": "continuity", "operator": "<",
              "threshold": 1e-4, "window": 2}],
            byte_offset=len(old.encode("utf-8")),
        )
        expect("old-converged-phrase", resumed["solve_outcome"] != "converged")

        nan = check_convergence(
            "iter continuity time/iter\n1 nan 0:00:01\n",
            [{"id": "c", "kind": "residual", "metric_id": "continuity", "operator": "<",
              "threshold": 1e-4, "window": 1}],
        )
        expect("nan-residual", nan["solve_outcome"] == "diverged")

        missing_monitor = check_convergence(
            "iter continuity time/iter\n1 1e-8 0:00:01\n2 1e-8 0:00:01\n",
            [
                {"id": "c", "kind": "residual", "metric_id": "continuity", "operator": "<",
                 "threshold": 1e-4, "window": 2},
                {"id": "m", "kind": "monitor", "metric_id": "outlet-flow", "operator": "rel<=",
                 "threshold": 0.01, "window": 2},
            ],
            monitors={},
        )
        expect("missing-monitor", missing_monitor["solve_outcome"] != "converged")

        scaled = check_setup_plausibility({"omega": 1.0e6}, {"omega": 1.0e3})
        expect("bc-scaled-1000", any(item["variable"] == "omega" for item in scaled["findings"]))

        units = check_setup_plausibility(
            {"velocity": 10.0, "unit_system": "SI"},
            {"velocity": 10.0, "unit_system": "BTU"},
        )
        expect("unit-error", any(item["variable"] == "unit_system" for item in units["findings"]))

        record = {"kind": "contour", "issues": [], "warnings": []}
        _field_checks(
            {"variable": "pressure", "location": "cell", "units": "Pa", "selection": ["wall"],
             "bar_title": "pressure"},
            {"field": "temperature", "surfaces": ["wall"], "units": "Pa", "bar_title": "temperature",
             "distribution": {}},
            record,
        )
        expect("figure-variable", "field_mismatch" in record["issues"])

        if close_run is not None:
            with tempfile.TemporaryDirectory() as directory:
                run = Path(directory)
                (run / "derived").mkdir()
                (run / "raw").mkdir()
                (run / "run.json").write_text(json.dumps({
                    "contract_revision": 4,
                    "inputs": [{"role": "case", "path": "E:/unused"}],
                }), encoding="utf-8")
                (run / "raw" / "solve-receipt.json").write_text(
                    json.dumps({"status": "ok", "converged": True, "iterations": 10,
                                "final_residuals": {"continuity": 1e-8}}),
                    encoding="utf-8",
                )
                summary = close_run(run)
                expect("missing-mesh-evidence", summary["verdicts"]["mesh"] == "UNKNOWN")

                (run / "derived" / "fluxes.json").write_text(json.dumps({
                    "relative": 0.5,
                    "surfaces": [],
                }), encoding="utf-8")
                summary = close_run(run)
                expect("flux-imbalance", summary["verdicts"]["conservation"] == "FAIL")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "case.cas.h5"
            source.write_bytes(b"original")
            digest = hashlib.sha256(b"original").hexdigest()
            stamp = datetime.fromtimestamp(source.stat().st_mtime, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            source.write_bytes(b"tampered")
            validator = Validator(root, default_contract())
            validator.inputs = [{
                "path": str(source.resolve()),
                "size": len(b"original"),
                "mtime_utc": stamp,
                "sha256": digest,
            }]
            validator.check_inputs()
            codes = [item.code for item in validator.findings]
            expect("input-changed", "input.hash" in codes or "input.size" in codes)

            gates = root / "gates.json"
            gates.write_text(json.dumps({
                "contract_revision": 4,
                "gates": [{
                    "name": "delivery",
                    "premise": "always",
                    "criterion_ids": [],
                    "verdict": "PASS",
                    "reason": "claimed",
                    "observed": {"value": 1, "units": "1", "window": "final"},
                    "evidence": ["run.json"],
                    "evaluated_utc": "2026-01-02T00:00:00Z",
                    "approver": None,
                    "approval_method": None,
                    "accepted_by": None,
                    "consequence": None,
                }],
            }), encoding="utf-8")
            validator = Validator(root, default_contract())
            validator.contract_revision = 4
            validator.created = datetime(2026, 1, 1, tzinfo=timezone.utc)
            validator.run = {"criteria": []}
            validator.declared = {"delivery"}
            validator.validate_gates()
            expect("pass-without-approver", any(item.code == "gate.approver" for item in validator.findings))

        self.assertEqual(leaks, [], f"leak rate {len(leaks)}/{9}: {leaks}")


class CorrectorLedgerTest(unittest.TestCase):
    def test_ledger_maps_signature_to_action_and_status(self):
        with tempfile.TemporaryDirectory() as directory:
            reviews = Path(directory) / "run-a" / "reviews"
            reviews.mkdir(parents=True)
            (reviews / "04-correction-r1-handoff.json").write_text(json.dumps({
                "findings": [{"id": "f1", "signature": "divergence_amg", "severity": "blocker",
                              "claim": "AMG", "evidence_path": "derived/transcript_diagnosis.json",
                              "action_required": "stop"}],
                "decisions": [{"id": "d1", "topic": "urf", "proposal": "lower pressure URF 0.3 to 0.2",
                               "status": "proposed", "rationale": "single variable"}],
            }), encoding="utf-8")
            ledger = build_ledger(Path(directory))
        self.assertEqual(ledger["authority"], "references/recovery.md")
        self.assertEqual(ledger["rows"][0]["signature"], "divergence_amg")
        self.assertEqual(ledger["rows"][0]["action"], "lower pressure URF 0.3 to 0.2")
        self.assertEqual(ledger["rows"][0]["status"], "proposed")


def _positive_gate(name: str, evidence: list[str]) -> dict:
    return {
        "name": name,
        "premise": "fixture",
        "criterion_ids": [],
        "verdict": "EVIDENCE-COMPLETE",
        "reason": "fixture",
        "observed": {"value": None, "units": "", "window": ""},
        "evidence": evidence,
        "evaluated_utc": "2026-01-02T00:00:00Z",
        "approver": None,
        "approval_method": None,
        "accepted_by": None,
        "consequence": None,
    }


def _run_json(**extra) -> dict:
    payload = {
        "schema_version": 4,
        "contract_revision": 4,
        "run_id": "fixture",
        "created_utc": "2026-01-01T00:00:00Z",
        "mode": "audit",
        "status": "framed",
    }
    payload.update(extra)
    return payload


def _codes(run: Path) -> list[str]:
    report = Validator(run, default_contract()).run_all(False)
    return [item["code"] for item in report["structural_problems"]]


class ContractEvidenceTest(unittest.TestCase):
    def test_series_alone_with_stalled_outcome_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "derived").mkdir()
            (run / "derived" / "series.json").write_text("{}", encoding="utf-8")
            (run / "derived" / "convergence_check.json").write_text(
                json.dumps({"solve_outcome": "stalled"}), encoding="utf-8",
            )
            (run / "run.json").write_text(json.dumps(_run_json()), encoding="utf-8")
            (run / "gates.json").write_text(json.dumps({
                "contract_revision": 4,
                "gates": [_positive_gate("convergence", ["derived/series.json"])],
            }), encoding="utf-8")
            codes = _codes(run)
        self.assertIn("gate.evidence-artifact", codes)
        self.assertIn("convergence.solve-outcome", codes)

    def test_scaled_omega_blocks_until_decision_and_keeps_the_value(self):
        observed = {"omega": 1.0e6}
        report = check_setup_plausibility(observed, {"omega": 1.0e3})
        blocked = pre_solve_disposition(report, [], observed)
        self.assertFalse(blocked["allowed"])
        self.assertEqual(observed["omega"], 1.0e6)
        self.assertEqual(blocked["observed"]["omega"], 1.0e6)
        decision = {
            "id": "d-omega",
            "topic": "setup-plausibility",
            "status": "approved",
            "proposal": "keep the read-back omega",
            "rationale": "reviewed",
        }
        allowed = pre_solve_disposition(report, [decision], observed)
        self.assertTrue(allowed["allowed"])
        self.assertEqual(observed["omega"], 1.0e6)
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "derived").mkdir()
            (run / "reviews").mkdir()
            (run / "derived" / "setup_plausibility.json").write_text(
                json.dumps(report), encoding="utf-8",
            )
            (run / "run.json").write_text(json.dumps(_run_json(
                mode="fresh-solve", status="executing",
            )), encoding="utf-8")
            (run / "gates.json").write_text(
                json.dumps({"contract_revision": 4, "gates": []}), encoding="utf-8",
            )
            self.assertIn("setup.decision", _codes(run))
            stored = json.loads((run / "derived" / "setup_plausibility.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["findings"][0]["observed"], 1.0e6)
            with self.assertRaises(RuntimeError):
                assert_setup_allows_iteration(run)
            (run / "reviews" / "01-precheck-handoff.json").write_text(json.dumps({
                "decisions": [decision],
            }), encoding="utf-8")
            self.assertNotIn("setup.decision", _codes(run))
            assert_setup_allows_iteration(run)
            stored = json.loads((run / "derived" / "setup_plausibility.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["findings"][0]["observed"], 1.0e6)

    @unittest.skipIf(load_case_main is None, "local stack-legacy scripts excluded from portable repo")
    def test_missing_plausibility_file_stops_the_entry_before_iteration(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "derived").mkdir()
            (run / "events.jsonl").write_text("", encoding="utf-8")
            (run / "derived" / "residual-settings.json").write_text("{}", encoding="utf-8")
            case = run / "case.cas.h5"
            case.write_bytes(b"not-a-case")
            (run / "run.json").write_text(json.dumps({
                "run_id": "preflight",
                "mode": "fresh-solve",
                "inputs": [{"path": str(case)}, {"path": str(case)}],
            }), encoding="utf-8")
            code = load_case_main(["--run-dir", str(run), "--velocity", "1.0"])
            self.assertEqual(code, 2)
            self.assertFalse((run / "derived" / "series.json").is_file())
            self.assertFalse((run / "derived" / "convergence_check.json").is_file())
            receipt = json.loads((run / "raw" / "solve-receipt.json").read_text(encoding="utf-8"))
            self.assertIn("setup_plausibility.json", receipt["error"])
            self.assertNotIn("solver_version", receipt)
            resumed = run / "resume-run"
            resumed.mkdir()
            (resumed / "run.json").write_text(json.dumps({"mode": "resume"}), encoding="utf-8")
            assert_setup_allows_iteration(resumed, resume=True)

    def test_field_comparison_without_declarations_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "derived").mkdir()
            (run / "derived" / "field_comparison.json").write_text(
                json.dumps({"relative_l2": 0.1}), encoding="utf-8",
            )
            (run / "run.json").write_text(json.dumps(_run_json()), encoding="utf-8")
            (run / "gates.json").write_text(json.dumps({
                "contract_revision": 4,
                "gates": [_positive_gate(
                    "reference_consistency", ["derived/field_comparison.json"],
                )],
            }), encoding="utf-8")
            self.assertIn("reference.declaration", _codes(run))

    def test_script_that_misses_the_receipt_is_not_usable(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "derived").mkdir()
            (run / "derived" / "cd.json").write_text("{}", encoding="utf-8")
            (run / "run.json").write_text(json.dumps(_run_json()), encoding="utf-8")
            (run / "outputs.json").write_text(json.dumps({
                "contract_revision": 4,
                "outputs": [{
                    "path": "derived/cd.json",
                    "producer": "analysis-script",
                    "sources": ["derived/cd.json"],
                    "kind": "table",
                    "metric_ids": [],
                    "units": "1",
                    "inspected": False,
                    "script_value": 1.0,
                    "receipt_value": 2.0,
                }],
                "figures": [],
            }), encoding="utf-8")
            (run / "gates.json").write_text(
                json.dumps({"contract_revision": 4, "gates": []}), encoding="utf-8",
            )
            self.assertIn("output.receipt-mismatch", _codes(run))

    @unittest.skipIf(close_run is None, "local stack-legacy scripts excluded from portable repo")
    def test_drag_delivery_without_a_mesh_series_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "derived").mkdir()
            (run / "raw").mkdir()
            (run / "run.json").write_text(json.dumps(_run_json(
                quantitative_claims=[{"kind": "drag", "metric_id": "cd"}],
            )), encoding="utf-8")
            (run / "gates.json").write_text(json.dumps({
                "contract_revision": 4,
                "gates": [_positive_gate("delivery", ["run.json"])],
            }), encoding="utf-8")
            (run / "raw" / "solve-receipt.json").write_text(
                json.dumps({"status": "ok", "iterations": 1}), encoding="utf-8",
            )
            self.assertIn("delivery.grid-series", _codes(run))
            summary = close_run(run)
            self.assertEqual(summary["verdicts"]["grid_independence"], "UNKNOWN")
            self.assertNotEqual(summary["verdicts"]["delivery"], "EVIDENCE-COMPLETE")

    def test_benchmark_contract_freezes_three_runs_and_does_not_start_a_solver(self):
        contract = frozen_benchmark()
        self.assertEqual(contract["n"], 3)
        self.assertEqual(
            [item["id"] for item in contract["cases"]],
            ["poiseuille", "backward-facing-step"],
        )
        self.assertFalse(contract["solver_authorized"])


if __name__ == "__main__":
    unittest.main()
