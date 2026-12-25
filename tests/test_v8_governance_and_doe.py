"""Regression tests for v8 governance, CAD AST allowlist, audit-run, and multi-round DoE."""
from __future__ import annotations

import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.studies.experiments import Constraint, propose_next_batch
from omp_platform.post.report import build_offline_report
from omp_platform.security import AstSecurityError, validate_cad_script
from omp_platform.store import RunStore, audit_run_integrity


@dataclass(frozen=True)
class _Var:
    minimum: float
    maximum: float
    field: str = "generic"


class V8GovernanceAndDoeTests(unittest.TestCase):
    def test_validate_cad_script_allowlist(self) -> None:
        safe = (
            "import FreeCAD\n"
            "import Part\n"
            "import math\n"
            "box = Part.makeBox(10.0, 20.0, math.sqrt(9.0))\n"
        )
        validate_cad_script(safe)

        for bad in (
            "import os\nos.system('whoami')\n",
            "import pathlib\np = pathlib.Path('x')\n",
            "import FreeCAD\nopen('evil.txt', 'w').write('x')\n",
            "from subprocess import Popen\n",
        ):
            with self.subTest(bad=bad), self.assertRaises(AstSecurityError):
                validate_cad_script(bad)

    def test_audit_run_integrity_cli_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-audit"
            store = RunStore(run_dir)
            store.init_run(decision="forensic audit test", run_id="aud-1")
            data_file = run_dir / "result" / "summary.txt"
            data_file.parent.mkdir(parents=True, exist_ok=True)
            data_file.write_text("verified-output", encoding="utf-8")
            store.register_artifact(path=data_file, role="summary", producer="test")
            build_offline_report(run_dir)

            ok = audit_run_integrity(run_dir)
            self.assertEqual(ok["status"], "ok", ok)
            self.assertEqual(ok["issue_count"], 0)
            self.assertEqual(cli_main(["audit-run", str(run_dir)]), 0)

            # Corrupt registered artifact on disk -> audit-run must fail closed with exit code 1
            data_file.write_text("tampered-output", encoding="utf-8")
            bad = audit_run_integrity(run_dir)
            self.assertEqual(bad["status"], "failed")
            self.assertTrue(any(i["check"] == "artifacts" for i in bad["issues"]))
            self.assertEqual(cli_main(["audit-run", str(run_dir)]), 1)

    def test_propose_next_batch_space_filling_and_rbf_surrogate(self) -> None:
        variables = {"x": _Var(0.0, 10.0), "y": _Var(0.0, 10.0)}
        constraint = Constraint(coefficients={"x": 1.0, "y": 1.0}, upper=12.0)

        # Cold start (few observations) -> maximin space filling
        cold = propose_next_batch(
            variables=variables,
            observed=[],
            objective="loss",
            direction="min",
            batch_size=3,
            constraints=[constraint],
            seed=7,
        )
        self.assertEqual(cold["strategy"], "maximin_space_filling")
        self.assertTrue(cold["surrogate_advisory_only"])
        self.assertEqual(len(cold["candidates"]), 3)
        for cand in cold["candidates"]:
            self.assertLessEqual(cand["values"]["x"] + cand["values"]["y"], 12.0 + 1e-9)

        # With >= dim + 2 observations on quadratic bowl centered at (3, 4) -> RBF hybrid steers near (3, 4)
        obs = []
        for x, y in ((1, 1), (1, 8), (8, 1), (5, 5), (2, 4), (4, 3), (6, 2)):
            obs.append({"values": {"x": float(x), "y": float(y)}, "metrics": {"loss": float((x - 3) ** 2 + (y - 4) ** 2)}})
        warm = propose_next_batch(
            variables=variables,
            observed=obs,
            objective="loss",
            direction="min",
            batch_size=2,
            constraints=[constraint],
            exploration_weight=0.1,
            seed=11,
        )
        self.assertEqual(warm["strategy"], "rbf_maximin_hybrid")
        top = warm["candidates"][0]["values"]
        dist_to_opt = ((top["x"] - 3.0) ** 2 + (top["y"] - 4.0) ** 2) ** 0.5
        self.assertLess(dist_to_opt, 2.5)
        self.assertLessEqual(top["x"] + top["y"], 12.0 + 1e-9)


if __name__ == "__main__":
    unittest.main()
