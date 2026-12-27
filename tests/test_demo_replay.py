"""Cross-version replay against the public demo inputs at 9de75df."""
import hashlib
import json
import unittest
from pathlib import Path

from omp_platform.tx.plan_compiler import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project, physical_intent


def _digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class DemoReplay(unittest.TestCase):
    def test_physical_spec_and_ordered_plan(self):
        tests = Path(__file__).parent
        baseline = json.loads((tests / "demo_physical_sha256.json").read_bytes())
        for name, expected in baseline.items():
            with self.subTest(spec=name):
                raw = json.loads((tests.parent / "demo" / name).read_bytes())
                spec, physical = normalize_project(raw)
                self.assertEqual(_digest(physical), expected.get("physical_v2_sha256", expected["physical_sha256"]))
                if "plan_v2_sha256" not in expected:
                    self.assertEqual(_digest(physical_intent(spec, projection_version=1)), expected["physical_sha256"])
                solve = spec.get("solution") and spec["source"]["kind"] not in ("step", "cad")
                patch = {"solve_spec" if solve else "build_mesh": True}
                plan = compile_transaction_plan(spec, patch, registered_source="input")
                self.assertTrue(plan.ops)
                operations = [[op.op_type, op.order, op.params] for op in plan.ops]
                self.assertEqual(_digest([*operations, plan.expected_readback]), expected.get("plan_v2_sha256", expected["plan_sha256"]))
