"""Contracts for the versioned AI Fluent workflow-step table."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.gate_table import (  # noqa: E402
    CONTRACT_REVISION,
    EVENT_PHASES,
    TOOL_PHASES,
    ContractError,
    default_contract,
    load_contract,
    parse_steps,
)
from omp_platform.gate_schema import compile_gate_schema  # noqa: E402


class WorkflowStepContractTest(unittest.TestCase):
    def test_default_contract_freezes_ten_ordered_steps(self):
        contract = default_contract()
        self.assertEqual(CONTRACT_REVISION, 4)
        self.assertEqual(
            list(contract.steps),
            [
                "frame_run",
                "audit_inputs",
                "preflight_physics_resources",
                "baseline_session",
                "validate_setup",
                "execute_solve",
                "audit_convergence_conservation",
                "validate_results",
                "render_and_audit_figures",
                "decide_delivery",
            ],
        )
        for step in contract.steps.values():
            self.assertIn(step.lifecycle_phase, EVENT_PHASES - {"recovery", "cleanup"})
            self.assertTrue(set(step.tool_phases) <= TOOL_PHASES)
            self.assertTrue(set(step.gates) <= set(contract.gates))
            self.assertTrue(step.input_roles)
            self.assertTrue(step.evidence)
            self.assertTrue(step.completion)

    def test_every_gate_is_owned_by_at_least_one_step(self):
        contract = default_contract()
        covered = {gate for step in contract.steps.values() for gate in step.gates}
        self.assertEqual(covered, set(contract.gates))

    def test_unknown_gate_is_a_contract_error(self):
        source = (ROOT / ".omp" / "skills" / "fluent-sim-flow" / "references" / "steps.md").read_text(
            encoding="utf-8"
        )
        source = source.replace(
            "| frame_run | frame | frame | L0 | task, grant | run_contract | environment, inputs, resource_capacity |",
            "| frame_run | frame | frame | L0 | task, grant | run_contract | environment, not_a_gate |",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "steps.md"
            path.write_text(source, encoding="utf-8")
            with self.assertRaises(ContractError):
                load_contract(steps_path=path)

    def test_duplicate_step_id_is_rejected(self):
        row = "| frame_run | frame | frame | L0 | task | run_contract | inputs | none | artifact-write | request-human | frozen | ai-orchestrator |"
        text = "# Steps\n\n## Steps\n\n| ID | Lifecycle phase | Tool phases | Evidence levels | Input roles | Evidence | Gates | Approval | Mutating capabilities | Recovery route | Completion predicate | Owner role |\n| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n" + row + "\n" + row + "\n"
        with self.assertRaises(ContractError):
            parse_steps(text)

    def test_compiled_schema_contains_the_step_projection(self):
        schema = compile_gate_schema()
        self.assertEqual(schema["contract_revision"], 4)
        self.assertEqual(len(schema["steps"]), 10)
        execute = schema["steps"]["execute_solve"]
        self.assertEqual(execute["lifecycle_phase"], "execute")
        self.assertEqual(execute["owner_role"], "cfd-runner")
        self.assertIn("fluent-write", execute["mutating_capabilities"])


if __name__ == "__main__":
    unittest.main()
