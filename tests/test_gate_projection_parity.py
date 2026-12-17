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
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.gate_projection import (  # noqa: E402
    BLOCKER_CODE,
    DELIVERY_EVIDENCE,
    DEPENDENCY_CODE,
    FAIL,
    FAIL_ACCEPTED,
    L4A_GATE_TABLE,
    PASS,
    PREMISE_CODE,
    UNKNOWN,
    accepted_failure,
    attribute_blockers,
    closure,
    overall,
    policy_findings,
    premise_outcome,
    project,
    weaken_verdict,
)
from omp_platform.l4a_artifacts import adapt_legacy_l4a_receipt  # noqa: E402
from omp_platform.l4a_projection import l4a_envelope, l4a_verdict  # noqa: E402
from omp_platform.checks.gate_table import default_contract  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.gate_evaluator import (  # noqa: E402
    evaluate_run_gates,
    project_run_gates,
    read_gate_state,
)
from omp_platform.l4a_gate_plan import build_l4a_gate_plan  # noqa: E402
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
        [sys.executable, str(SCRIPTS / "omp_platform" / "checks" / "validate_run.py"), str(run_dir)],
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


class GateProjectionConsumerParityTests(unittest.TestCase):
    """Persisted gate views consume the same kernel closure the validator does."""

    def test_persisted_gate_state_matches_validator_closure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[])
            entries = evaluate_run_gates(_plan(declared), declared=declared, run_dir=run_dir)
            _write_entries(run_dir, entries)

            state = read_gate_state(run_dir)
            report = _validate(run_dir)
            self.assertEqual(state["declared"], declared)
            self.assertEqual(state["closure"], report["closure"])
            self.assertFalse(state["closure"]["closed"])
            self.assertEqual(state["overall"], "UNCLOSED")

            closed_entries = []
            for entry in entries:
                updated = {**entry, "verdict": "N/A"}
                if entry["name"] == "delivery":
                    updated.update({"verdict": "PASS", "evidence": ["run.json"]})
                closed_entries.append(updated)
            _write_entries(run_dir, closed_entries)

            closed_state = read_gate_state(run_dir)
            closed_report = _validate(run_dir)
            self.assertEqual(closed_state["closure"], closed_report["closure"])
            self.assertTrue(closed_state["closure"]["closed"])
            self.assertEqual(closed_state["overall"], "PASS")
            self.assertEqual(closed_state["closure"]["open_gates"], [])

    def test_projection_facade_returns_canonical_closure_and_overall(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[])
            plan = _plan(declared)
            projection = project_run_gates(plan, declared=declared, run_dir=run_dir)
            self.assertEqual(
                projection["gates"],
                evaluate_run_gates(plan, declared=declared, run_dir=run_dir),
            )
            by_name = {entry["name"]: entry for entry in projection["gates"]}
            expected = closure(by_name, declared)
            self.assertEqual(projection["closure"], expected)
            self.assertEqual(
                projection["overall"],
                overall(structural=False, closed=expected["closed"], inputs_rechecked=True),
            )
            self.assertEqual(projection["overall"], "UNCLOSED")

            _write_entries(run_dir, projection["gates"])
            self.assertEqual(read_gate_state(run_dir)["closure"], expected)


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


class GateProjectionL4aParityTests(unittest.TestCase):
    """L4a status, confidence, rollback and hints reach both adapters unchanged."""

    def _kernel(self, run_dir: Path, declared: list[str], plan: dict, premises: dict) -> dict:
        contract = default_contract()
        store = RunArtifactStore(run_dir)

        def _present(relative: str) -> bool:
            return store.path_for(str(relative).replace("\\", "/")).is_file()

        def _evidence_ok(spec: dict) -> bool:
            return any(_present(rel) for rel in (spec.get("evidence") or []))

        order = [n for n in contract.dependency_order if n in declared]
        return project({
            "declared": declared,
            "order": order,
            "premises": premises,
            "premise_of": {n: contract.gates[n].premise_id for n in declared},
            "upstream": {n: [u for u in contract.upstream(n) if u in declared] for n in declared},
            "blockers": [],
            "candidates": {
                name: {
                    "verdict": spec["verdict"],
                    "reason": spec["reason"],
                    "evidence": spec["evidence"],
                    "evidence_ok": _evidence_ok(spec),
                    "signed": None,
                    "criteria": list(spec.get("criteria") or []),
                    "observed": spec.get("observed") or {"value": None, "units": "", "window": ""},
                    "envelope": spec.get("envelope"),
                }
                for name, spec in plan.items()
            },
        })

    def test_single_table_owner_hint_and_rollback_route(self) -> None:
        self.assertEqual(L4A_GATE_TABLE["l4a_field_validation.json"]["gate"], "reference_consistency")
        self.assertEqual(L4A_GATE_TABLE["l4a_yplus_audit.json"]["gate"], "wall_resolution")
        self.assertEqual(L4A_GATE_TABLE["l4a_yplus_audit.json"]["evidence"], "derived/wall_resolution.json")
        self.assertEqual(L4A_GATE_TABLE["l4a_sensitivity.json"]["gate"], "grid_independence")
        self.assertTrue(L4A_GATE_TABLE["l4a_field_validation.json"]["rollback_delivery"])
        self.assertTrue(L4A_GATE_TABLE["l4a_sensitivity.json"]["rollback_delivery"])
        self.assertEqual(set(DELIVERY_EVIDENCE), {"run.json", "events.jsonl", "gates.json", "outputs.json"})

    def test_unified_envelope_supersedes_legacy_fields(self) -> None:
        unified = {
            "evidence_status": "WARN",
            "status": "PASS",
            "confidence": {"level": "LOW", "limitations": ["few samples"]},
            "sensitivity": {"sensitivity_only": True},
            "rollback": {"target": "L0", "reason": "class C flip"},
        }
        env = l4a_envelope(unified)
        self.assertEqual(env["status"], "WARN")
        self.assertTrue(env["sensitivity_only"])
        self.assertTrue(env["rollback_required"])
        self.assertEqual(env["rollback_reason"], "class C flip")
        self.assertEqual(weaken_verdict("EVIDENCE-COMPLETE", env), UNKNOWN)
        self.assertEqual(l4a_verdict(unified, rollback_blocks=True)[0], FAIL)
        # Per-file legacy keys are normalized by the artifact adapter; the
        # projection itself consumes only the stable receipt envelope.
        legacy = adapt_legacy_l4a_receipt(
            {"status": "WARN", "rollback_target": "L0", "rollback_reason": "legacy miss"},
            "l4a_sensitivity.json",
        )
        self.assertEqual(l4a_envelope(legacy)["rollback_target"], "L0")
        self.assertEqual(l4a_verdict(legacy, rollback_blocks=True)[0], FAIL)
        temporary = {
            "evidence_status": "EVIDENCE-COMPLETE",
            "confidence": {"level": "HIGH"},
            "sensitivity": {},
            "rollback": {"required": False, "target": None},
            "rollback_target": "L0",
            "rollback_reason": "stale",
            "sensitivity_only": True,
        }
        stable = l4a_envelope(temporary)
        self.assertEqual(stable["status"], "EVIDENCE-COMPLETE")
        self.assertFalse(stable["sensitivity_only"])
        self.assertFalse(stable["rollback_required"])
        self.assertEqual(weaken_verdict(FAIL, env), FAIL)

    def _rollback_case(self, filename: str, owner: str, detail: str) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[])
            store = RunArtifactStore(run_dir)
            if owner not in declared:
                declared = [*declared, owner]
                run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
                run_doc["gates_declared"] = declared
                store.write_json("run.json", run_doc)
            _write_json(_artifact(run_dir, f"derived/{filename}"), {
                "schema_version": "l4a-evidence-receipt/1",
                "status": "FAIL",
                "evidence_status": "FAIL",
                "rollback": {"required": True, "target": "L0", "reason": detail},
                "rollback_target": "L0",
                "rollback_reason": detail,
                "confidence": {"level": "INSUFFICIENT", "limitations": ["measured miss"]},
            })
            plan = build_l4a_gate_plan(run_dir)
            self.assertEqual(plan[owner]["verdict"], FAIL)
            self.assertEqual(plan["delivery"]["verdict"], FAIL)
            self.assertIn(f"derived/{filename}", plan["delivery"]["evidence"])
            self.assertIn(detail, plan["delivery"]["reason"])

            runtime = {entry["name"]: entry for entry in evaluate_run_gates(plan, declared=declared, run_dir=run_dir)}
            self.assertEqual(runtime[owner]["verdict"], FAIL)
            self.assertEqual(runtime["delivery"]["verdict"], FAIL)
            self.assertTrue(set(DELIVERY_EVIDENCE).issubset(runtime["delivery"]["evidence"]))

            run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
            kernel = self._kernel(run_dir, declared, plan, run_doc["premises"])
            self.assertEqual(kernel["verdicts"][owner], runtime[owner]["verdict"])
            self.assertEqual(kernel["verdicts"]["delivery"], runtime["delivery"]["verdict"])

            _write_entries(run_dir, list(runtime.values()))
            report = _validate(run_dir)
            self.assertFalse(report["closure"]["closed"])
            self.assertEqual(report["closure"]["delivery"], FAIL)

            for entry in runtime.values():
                if entry["name"] == "delivery":
                    entry["verdict"] = PASS
            _write_entries(run_dir, list(runtime.values()))
            self.assertIn("l4a.rollback-to-l0-required",
                          {finding["code"] for finding in _validate(run_dir)["structural_problems"]})

    def test_field_validation_rollback_reaches_owner_and_delivery(self) -> None:
        self._rollback_case("l4a_field_validation.json", "reference_consistency", "MAPE too high")

    def test_sensitivity_rollback_reaches_owner_and_delivery(self) -> None:
        self._rollback_case("l4a_sensitivity.json", "grid_independence", "class C flip")

    def test_validator_reads_stable_rollback_without_temporary_key(self) -> None:
        receipt = {
            "schema_version": "l4a-evidence-receipt/1",
            "kind": "l4a_sensitivity",
            "producer": "gci_sensitivity",
            "status": "WARN",
            "evidence_status": "WARN",
            "confidence": {"level": "LOW", "limitations": ["class C flip"]},
            "sensitivity": {},
            "rollback": {"required": True, "target": "L0", "reason": "class C flip"},
        }
        with tempfile.TemporaryDirectory() as directory:
            run_dir, declared = _make_run(Path(directory), blockers=[])
            _write_json(_artifact(run_dir, "derived/l4a_sensitivity.json"), receipt)
            plan = build_l4a_gate_plan(run_dir)
            self.assertEqual(plan["delivery"]["verdict"], FAIL)
            runtime = {
                entry["name"]: entry
                for entry in evaluate_run_gates(plan, declared=declared, run_dir=run_dir)
            }
            # The structural rollback check is reached through a positive gate.
            for entry in runtime.values():
                if entry["name"] == "delivery":
                    entry["verdict"] = PASS
            _write_entries(run_dir, list(runtime.values()))
            codes = {finding["code"] for finding in _validate(run_dir)["structural_problems"]}
            self.assertIn("l4a.rollback-to-l0-required", codes)

            # A stable no-rollback receipt must ignore the stale legacy key.
            receipt["rollback"] = {"required": False, "target": None}
            receipt["rollback_target"] = "L0"
            _write_json(_artifact(run_dir, "derived/l4a_sensitivity.json"), receipt)
            codes = {finding["code"] for finding in _validate(run_dir)["structural_problems"]}
        self.assertNotIn("l4a.rollback-to-l0-required", codes)

    def test_live_wall_and_l4a_wall_share_confidence_rule(self) -> None:
        weak = {
            "status": "WARN",
            "evidence_status": "WARN",
            "confidence": {"level": "LOW", "limitations": ["thin coverage"]},
        }
        observed = {"value": 12.0, "units": "1", "window": "final"}
        with tempfile.TemporaryDirectory() as directory:
            live_dir, _ = _make_run(Path(directory), blockers=[])
            _write_json(_artifact(live_dir, "derived/wall_resolution.json"), {"global_audit": weak, "zones": []})
            live_plan = {"wall_resolution": {
                "verdict": "EVIDENCE-COMPLETE", "reason": "live audit",
                "evidence": ["derived/wall_resolution.json"], "criteria": [], "observed": observed,
            }}
            live = evaluate_run_gates(live_plan, declared=["wall_resolution"], run_dir=live_dir)[0]
        with tempfile.TemporaryDirectory() as directory:
            l4a_dir, _ = _make_run(Path(directory), blockers=[])
            _write_json(_artifact(l4a_dir, "derived/l4a_yplus_audit.json"), weak)
            l4a_plan = build_l4a_gate_plan(l4a_dir)
            self.assertIn("derived/wall_resolution.json", l4a_plan["wall_resolution"]["evidence"])
            l4a = evaluate_run_gates(l4a_plan, declared=["wall_resolution"], run_dir=l4a_dir)[0]
        self.assertEqual(live["verdict"], UNKNOWN)
        self.assertEqual(l4a["verdict"], UNKNOWN)
        self.assertEqual(live["verdict"], l4a["verdict"])

    def test_yplus_requires_canonical_wall_hint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, _ = _make_run(Path(directory), blockers=[])
            _artifact(run_dir, "derived/wall_resolution.json").unlink()
            _write_json(_artifact(run_dir, "derived/l4a_yplus_audit.json"), {
                "schema_version": "l4a-evidence-receipt/1",
                "status": "EVIDENCE-COMPLETE",
                "evidence_status": "EVIDENCE-COMPLETE",
                "confidence": {"level": "HIGH", "limitations": []},
            })
            plan = build_l4a_gate_plan(run_dir)
            self.assertEqual(plan["wall_resolution"]["verdict"], UNKNOWN)
            self.assertIn("canonical evidence", plan["wall_resolution"]["reason"])

            absent = evaluate_run_gates(plan, declared=["wall_resolution"], run_dir=run_dir)[0]
            self.assertEqual(absent["verdict"], UNKNOWN)
            run_doc = json.loads(RunArtifactStore(run_dir).path_for("run.json").read_text(encoding="utf-8"))
            self.assertEqual(self._kernel(run_dir, ["wall_resolution"], plan, run_doc["premises"])["verdicts"]["wall_resolution"], UNKNOWN)

            _write_json(_artifact(run_dir, "derived/wall_resolution.json"), {"zones": []})
            rebuilt = build_l4a_gate_plan(run_dir)
            self.assertEqual(rebuilt["wall_resolution"]["verdict"], "EVIDENCE-COMPLETE")
            present = evaluate_run_gates(rebuilt, declared=["wall_resolution"], run_dir=run_dir)[0]
            self.assertEqual(present["verdict"], "EVIDENCE-COMPLETE")

    def test_reserved_l4a_artifacts_are_not_projected(self) -> None:
        reserved = ("l4a_time_step.json", "l4a_stationarity.json", "l4a_cross_run.json")
        for filename in reserved:
            self.assertTrue(L4A_GATE_TABLE[filename]["reserved"], filename)
        with tempfile.TemporaryDirectory() as directory:
            run_dir, _ = _make_run(Path(directory), blockers=[])
            for filename in reserved:
                _write_json(_artifact(run_dir, f"derived/{filename}"), {"status": "EVIDENCE-COMPLETE"})
            plan = build_l4a_gate_plan(run_dir)
        for gate in ("time_step_independence", "statistical_stationarity", "cross_run_comparability"):
            self.assertNotIn(gate, plan)

    def test_weakened_signed_pass_drops_signoff(self) -> None:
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
            doc = json.loads(store.path_for("gates.json").read_text(encoding="utf-8"))
            doc["gates"] = [entry]
            store.write_json("gates.json", doc)
            plan = {"inputs": {
                "verdict": "EVIDENCE-COMPLETE", "reason": "measured", "evidence": ["derived/evidence.json"],
                "criteria": ["crit_a"], "observed": {"value": 1, "units": "1", "window": "final"},
                "envelope": {"status": "WARN", "confidence_level": "LOW", "sensitivity_only": False,
                             "rollback_target": "", "rollback_reason": "", "rollback_required": False},
            }}
            result = evaluate_run_gates(plan, declared=["inputs"], run_dir=run_dir)[0]
        self.assertEqual(result["verdict"], UNKNOWN)
        self.assertIsNone(result["approver"])
        self.assertIsNone(result["approval_method"])
        self.assertIsNone(result["signoff"])


if __name__ == "__main__":
    unittest.main()
