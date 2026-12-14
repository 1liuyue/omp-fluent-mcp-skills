"""Public-seam parity and mutation checks for the portable gate projection kernel.

The runtime facade and the validator CLI consume ``gate_projection``; these tests
feed both seams the same run facts and assert identical verdict, reason code, open
gates and closure, then mutate blocker/premise/signoff facts to prove policy is live.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from gate_projection import (  # noqa: E402
    BLOCKER_CODE,
    DEPENDENCY_CODE,
    FAIL,
    FAIL_ACCEPTED,
    PASS,
    PREMISE_CODE,
    accepted_failure,
    attribute_blockers,
    closure,
    overall,
    policy_findings,
    premise_outcome,
    project,
)
from gate_table import default_contract  # noqa: E402
from init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.gate_evaluator import evaluate_run_gates  # noqa: E402
from omp_platform.signoff import build_signoff  # noqa: E402


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _artifact(run_dir: Path, rel_path: str) -> Path:
    return RunArtifactStore(run_dir).path_for(rel_path)


def _make_run(base: Path, *, blockers: list[dict], premises: dict | None = None) -> tuple[Path, list[str]]:
    source = base / "source.cas.h5"
    source.write_bytes(b"read-only-case")
    run_dir = base / "run"
    init_run(run_dir, mode="audit", decision="gate projection parity", inputs=[f"case={source}"])
    store = RunArtifactStore(run_dir)
    run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    run_doc["premises"] = {key: True for key in run_doc["premises"]}
    run_doc["premises"].update(premises or {})
    store.write_json("run.json", run_doc)
    declared = list(run_doc["gates_declared"])
    for rel in (
        "derived/baseline.json", "derived/mesh.json", "derived/convergence_check.json",
        "derived/fluxes.json", "derived/wall_resolution.json", "outputs.json",
    ):
        _write_json(_artifact(run_dir, rel), {})
    store.write_json("resource_status.json", {"status": "ok"})
    store.write_json("derived/preflight_bundle.json", {"overall_status": "FAIL" if blockers else "OK", "blockers": blockers, "checks": {}})
    return run_dir, declared


def _plan(declared: list[str], *, override: dict[str, str] | None = None) -> dict:
    override = override or {}
    return {
        name: {
            "verdict": override.get(name, "EVIDENCE-COMPLETE"),
            "reason": f"parity evidence for {name}",
            "evidence": ["run.json"],
            "criteria": [],
            "observed": {"value": None, "units": "", "window": ""},
        }
        for name in declared
    }


def _validate(run_dir: Path) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "validate_run.py"), str(run_dir)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return json.loads(proc.stdout)


def _write_entries(run_dir: Path, entries: list[dict]) -> None:
    path = _artifact(run_dir, "gates.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["gates"] = entries
    _write_json(path, doc)


class GateProjectionParityTests(unittest.TestCase):
    """Both adapters project identical facts to identical decisions."""

    CASES = (
        ("clean", [], {}, None, "inputs", "EVIDENCE-COMPLETE", "gate.measured", "parity evidence"),
        ("blocker-on-inputs", [{"gate": "inputs", "code": "preflight.conflict"}], {}, None, "inputs", "FAIL", BLOCKER_CODE, "Preflight blockers unresolved"),
        ("blocker-on-delivery", [{"gate": "baseline_audit", "code": "preflight.physics-oracle-failed"}], {}, None, "delivery", "FAIL", BLOCKER_CODE, "Preflight blockers unresolved"),
        ("upstream-failure", [], {"baseline_audit": FAIL}, None, "delivery", "UNKNOWN", DEPENDENCY_CODE, "Blocked by upstream"),
        ("premise-false", [], {}, {"mesh": False}, "mesh", "N/A", PREMISE_CODE, "is false"),
        ("premise-null", [], {}, {"mesh": None}, "mesh", "UNKNOWN", PREMISE_CODE, "cannot support"),
        ("premise-true-na", [], {"mesh": "N/A"}, {"mesh": True}, "mesh", "UNKNOWN", PREMISE_CODE, "contradicts"),
    )

    def test_table_driven_runtime_validator_parity(self) -> None:
        for name, blockers, override, premises, target, expected_verdict, expected_code, expected_fragment in self.CASES:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                run_dir, declared = _make_run(Path(directory), blockers=blockers, premises=premises)
                plan = _plan(declared, override=override)
                runtime = evaluate_run_gates(plan, declared=declared, run_dir=run_dir)
                by_name = {entry["name"]: entry for entry in runtime}

                self.assertEqual(by_name[target]["verdict"], expected_verdict, name)
                self.assertEqual(by_name[target]["reason_code"], expected_code, name)
                self.assertIn(expected_fragment, by_name[target]["reason"], name)

                contract = default_contract()
                order = [n for n in contract.dependency_order if n in declared]
                run_doc = json.loads(_artifact(run_dir, "run.json").read_text(encoding="utf-8"))
                kernel = project({
                    "declared": declared,
                    "order": order,
                    "premises": run_doc["premises"],
                    "premise_of": {n: contract.gates[n].premise_id for n in declared},
                    "upstream": {n: [u for u in contract.upstream(n) if u in declared] for n in declared},
                    "blockers": blockers,
                    "candidates": {
                        gate: {
                            "verdict": spec["verdict"],
                            "reason": spec["reason"],
                            "evidence": spec["evidence"],
                            "evidence_ok": True,
                            "signed": None,
                            "criteria": list(spec.get("criteria") or []),
                            "observed": spec.get("observed") or {"value": None, "units": "", "window": ""},
                        }
                        for gate, spec in plan.items()
                    },
                })
                self.assertEqual(kernel["verdicts"], {gate: by_name[gate]["verdict"] for gate in declared}, name)
                self.assertEqual(kernel["reason_codes"][target], by_name[target]["reason_code"], name)

                _write_entries(run_dir, runtime)
                report = _validate(run_dir)
                codes = {item["code"] for item in report["structural_problems"]}
                if name.startswith("premise-"):
                    self.assertNotIn(PREMISE_CODE, codes, name)

                expected_closure = closure(by_name, declared)
                self.assertEqual(report["closure"]["closed"], expected_closure["closed"], name)
                self.assertEqual(report["closure"]["delivery"], expected_closure["delivery"], name)
                self.assertEqual(report["closure"]["open_gates"], expected_closure["open_gates"], name)
                self.assertEqual(report["closure"]["gates"], expected_closure["gates"], name)
                self.assertEqual(
                    report["status"],
                    overall(structural=bool(report["structural_problems"]),
                            closed=expected_closure["closed"], inputs_rechecked=False),
                    name,
                )


class GateProjectionMutationTests(unittest.TestCase):
    """Mutating blocker, premise and signoff facts must move verdicts and closure."""

    def test_blocker_mutation_downgrades_gate_and_opens_closure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[])
            clean = {e["name"]: e for e in evaluate_run_gates(_plan(declared), declared=declared, run_dir=run_dir)}
            self.assertEqual(clean["inputs"]["verdict"], "EVIDENCE-COMPLETE")

            store = RunArtifactStore(run_dir)
            store.write_json("derived/preflight_bundle.json", {
                "overall_status": "FAIL",
                "blockers": [{"gate": "inputs", "code": "preflight.conflict"}],
                "checks": {},
            })
            mutated = {e["name"]: e for e in evaluate_run_gates(_plan(declared), declared=declared, run_dir=run_dir)}
            self.assertEqual(mutated["inputs"]["verdict"], FAIL)
            self.assertEqual(mutated["inputs"]["reason_code"], BLOCKER_CODE)
            self.assertEqual(attribute_blockers("inputs", [{"gate": "inputs", "code": "x"}]), [{"gate": "inputs", "code": "x"}])
            _write_entries(run_dir, list(clean.values()))
            self.assertIn(BLOCKER_CODE, {f["code"] for f in _validate(run_dir)["structural_problems"]})

    def test_premise_mutation_runtime_and_validator_agree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[])
            clean = {e["name"]: e for e in evaluate_run_gates(_plan(declared), declared=declared, run_dir=run_dir)}
            self.assertEqual(clean["mesh"]["verdict"], "EVIDENCE-COMPLETE")
            _write_entries(run_dir, list(clean.values()))

            store = RunArtifactStore(run_dir)
            run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
            run_doc["premises"]["mesh"] = None
            store.write_json("run.json", run_doc)
            reprojected = {e["name"]: e for e in evaluate_run_gates(_plan(declared), declared=declared, run_dir=run_dir)}
            self.assertEqual(reprojected["mesh"]["verdict"], "UNKNOWN")
            self.assertEqual(reprojected["mesh"]["reason_code"], PREMISE_CODE)
            self.assertIn(PREMISE_CODE, {f["code"] for f in _validate(run_dir)["structural_problems"]})

    def test_unsigned_fail_accepted_does_not_suppress_blocker(self) -> None:
        self.assertFalse(accepted_failure({"verdict": FAIL_ACCEPTED, "accepted_by": "x", "consequence": "y"}))
        self.assertFalse(accepted_failure({"verdict": FAIL_ACCEPTED, "accepted_by": "x", "consequence": "y", "signoff": {}}))
        self.assertTrue(accepted_failure({"verdict": FAIL_ACCEPTED, "accepted_by": "x", "consequence": "y", "signoff": {"subject": "s"}}))
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[{"gate": "inputs", "code": "preflight.conflict"}])
            store = RunArtifactStore(run_dir)
            gates_path = store.path_for("gates.json")
            doc = json.loads(gates_path.read_text(encoding="utf-8"))
            for entry in doc["gates"]:
                if entry["name"] == "inputs":
                    entry.update({
                        "verdict": FAIL_ACCEPTED, "reason": "accepted", "accepted_by": "engineer:test",
                        "consequence": "accept", "evidence": ["run.json"],
                        "observed": {"value": None, "units": "", "window": ""},
                    })
            store.write_json("gates.json", doc)
            codes = {f["code"] for f in _validate(run_dir)["structural_problems"]}
            self.assertIn(BLOCKER_CODE, codes)
            self.assertIn("gate.signoff", codes)

    def test_closure_rule_is_exact_and_fail_accepted_stays_open(self) -> None:
        cases = (
            ({"inputs": {"verdict": PASS}, "delivery": {"verdict": PASS}}, ["inputs"], True),
            ({"inputs": {"verdict": "N/A"}, "delivery": {"verdict": PASS}}, ["inputs"], True),
            ({"inputs": {"verdict": PASS}, "delivery": {"verdict": FAIL_ACCEPTED}}, ["inputs"], False),
            ({"inputs": {"verdict": PASS}, "delivery": {"verdict": "EVIDENCE-COMPLETE"}}, ["inputs"], False),
            ({"inputs": {"verdict": PASS}}, ["inputs", "delivery"], False),
        )
        for gates, declared, expected_closed in cases:
            with self.subTest(gates=gates):
                result = closure(gates, declared)
                self.assertIs(result["closed"], expected_closed)
                self.assertEqual([g["name"] for g in result["open_gates"]],
                                 [g["name"] for g in result["gates"] if g["verdict"] not in {PASS, "N/A"}])

    def test_premise_applicability_is_kernel_policy(self) -> None:
        self.assertEqual(premise_outcome("always", "N/A", {}), ("UNKNOWN", "a core gate is always applicable and cannot be N/A"))
        self.assertEqual(premise_outcome("mesh", "EVIDENCE-COMPLETE", {"mesh": False}), ("N/A", "premise 'mesh' is false, so the verdict must be N/A"))
        self.assertEqual(premise_outcome("mesh", "N/A", {"mesh": True}), ("UNKNOWN", "premise 'mesh' is true, so N/A contradicts run.json"))
        self.assertEqual(premise_outcome("mesh", PASS, {"mesh": None}), ("UNKNOWN", "an undetermined premise cannot support PASS"))
        gates = {"mesh": {"verdict": "EVIDENCE-COMPLETE"}}
        findings = list(policy_findings(gates, {"mesh": False}, {"mesh": "mesh"}, ["mesh"], lambda n: frozenset(), []))
        self.assertEqual([(name, code) for name, code, _ in findings], [("mesh", PREMISE_CODE)])
        gates["mesh"]["verdict"] = "N/A"
        self.assertEqual(list(policy_findings(gates, {"mesh": False}, {"mesh": "mesh"}, ["mesh"], lambda n: frozenset(), [])), [])

    def test_signoff_preservation_and_invalidation(self) -> None:
        observed = {"value": 1, "units": "1", "window": "final"}
        signed = {
            "verdict": FAIL_ACCEPTED, "reason": "accepted", "accepted_by": "engineer:test",
            "consequence": "accepted miss", "approver": None, "approval_method": None, "signoff": {"subject": "s"},
            "criterion_ids": ["crit_a"], "observed": observed, "evidence": ["run.json"],
        }
        candidate = {
            "verdict": "EVIDENCE-COMPLETE", "reason": "measured", "evidence": ["run.json"], "evidence_ok": True,
            "criteria": ["crit_a"], "observed": observed, "signed": signed,
        }
        kept = project({"declared": ["inputs"], "order": ["inputs"], "premise_of": {"inputs": "always"}, "candidates": {"inputs": candidate}})["gates"][0]
        self.assertEqual(kept["verdict"], FAIL_ACCEPTED)
        self.assertEqual(kept["accepted_by"], "engineer:test")
        elevated = {**candidate, "signed": {**signed, "verdict": PASS, "approver": "engineer:test", "approval_method": "operator-review"}}
        changed = project({
            "declared": ["inputs"], "order": ["inputs"], "premise_of": {"inputs": "always"},
            "candidates": {"inputs": elevated}, "blockers": [{"gate": "inputs", "code": "preflight.conflict"}],
        })["gates"][0]
        self.assertEqual(changed["verdict"], FAIL)
        self.assertIsNone(changed["approver"])
        self.assertIsNone(changed["signoff"])

    def test_signoff_dropped_when_criteria_or_observed_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, _ = _make_run(Path(directory), blockers=[])
            store = RunArtifactStore(run_dir)
            store.write_derived("evidence.json", {"value": 1})
            entry = {
                "name": "inputs", "premise": "always", "criterion_ids": ["crit_a"], "verdict": "PASS",
                "reason": "signed", "observed": {"value": 1, "units": "1", "window": "final"},
                "evidence": ["derived/evidence.json"], "evaluated_utc": "2026-01-01T00:00:00Z",
                "approver": "operator:test", "approval_method": "operator-review",
                "accepted_by": None, "consequence": None,
            }
            entry["signoff"] = build_signoff(run_dir, entry, approver="operator:test", approval_method="operator-review")
            gates_path = store.path_for("gates.json")
            doc = json.loads(gates_path.read_text(encoding="utf-8"))
            doc["gates"] = [entry]
            store.write_json("gates.json", doc)
            base_spec = {
                "verdict": "EVIDENCE-COMPLETE", "reason": "measured", "evidence": ["derived/evidence.json"],
                "criteria": ["crit_a"], "observed": {"value": 1, "units": "1", "window": "final"},
            }
            kept = evaluate_run_gates({"inputs": base_spec}, declared=["inputs"], run_dir=run_dir)[0]
            self.assertEqual(kept["verdict"], "PASS")
            for field, value in (("criteria", ["crit_b"]), ("observed", {"value": 2, "units": "1", "window": "final"})):
                mutated = {**base_spec, field: value}
                dropped = evaluate_run_gates({"inputs": mutated}, declared=["inputs"], run_dir=run_dir)[0]
                self.assertEqual(dropped["verdict"], "EVIDENCE-COMPLETE", field)
                self.assertIsNone(dropped["approver"], field)
                self.assertIsNone(dropped["approval_method"], field)
                self.assertIsNone(dropped["signoff"], field)


if __name__ == "__main__":
    unittest.main()
