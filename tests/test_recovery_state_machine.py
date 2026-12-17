from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "omp-fluent-mcp" / "src"))

from omp_platform.recovery_state_machine import (  # noqa: E402
    ESCALATE_HUMAN,
    HALTED_BUDGET_EXHAUSTED,
    HALTED_RESIDUAL_WORSENED,
    HEALTHY,
    REVISE_SCHEME,
    ROLLBACK_AND_TUNE,
    evaluate_recovery_step,
)

OSCILLATING_TRN = """iter continuity x-velocity k omega
100 2.0e-03 1.0e-04 1.0e-04 1.0e-04
101 3.2e-03 1.0e-04 1.0e-04 1.0e-04
102 1.8e-03 1.0e-04 1.0e-04 1.0e-04
103 3.4e-03 1.0e-04 1.0e-04 1.0e-04
104 1.9e-03 1.0e-04 1.0e-04 1.0e-04
105 3.6e-03 1.0e-04 1.0e-04 1.0e-04
106 2.1e-03 1.0e-04 1.0e-04 1.0e-04
"""

STALLED_TRN = """iter continuity x-velocity
""" + "\n".join(f"{100 + i} 5.0e-03 1.0e-04" for i in range(12)) + "\n"

HEALTHY_TRN = """iter continuity x-velocity
""" + "\n".join(f"{100 + i} {1e-3 / (i + 1):.3e} 1.0e-05" for i in range(12)) + "\n"


class RecoveryStateMachineTests(unittest.TestCase):
    def test_healthy_and_stalled_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            trn = run_dir / "healthy.trn"
            trn.write_text(HEALTHY_TRN, encoding="utf-8")
            res = evaluate_recovery_step(run_dir, trn, last_checkpoint="ckpt-100")
            self.assertEqual(res["state"], HEALTHY)
            self.assertFalse(res["human_review_required"])

            stall_trn = run_dir / "stalled.trn"
            stall_trn.write_text(STALLED_TRN, encoding="utf-8")
            res_stall = evaluate_recovery_step(run_dir, stall_trn, last_checkpoint="ckpt-100")
            self.assertEqual(res_stall["state"], REVISE_SCHEME)
            self.assertTrue(res_stall["human_review_required"])

    def test_hard_boundaries_never_auto_tune(self):
        for body in (
            "Error: negative cell volume detected\n" + OSCILLATING_TRN,
            "Ansys License Manager Error: No such feature exists\n" + OSCILLATING_TRN,
        ):
            with tempfile.TemporaryDirectory() as tmp:
                run_dir = Path(tmp)
                trn = run_dir / "bad.trn"
                trn.write_text(body, encoding="utf-8")
                res = evaluate_recovery_step(
                    run_dir, trn, last_checkpoint="ckpt-100", dry_run=False
                )
                self.assertEqual(res["state"], ESCALATE_HUMAN)
                self.assertIsNone(res["trial"])
                self.assertFalse((run_dir / "events.jsonl").exists())

    def test_missing_checkpoint_escalates_instead_of_tuning(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            trn = run_dir / "osc.trn"
            trn.write_text(OSCILLATING_TRN, encoding="utf-8")
            res = evaluate_recovery_step(run_dir, trn, last_checkpoint=None, dry_run=False)
            self.assertEqual(res["state"], ESCALATE_HUMAN)
            self.assertEqual(res["reason"], "no_stable_checkpoint")

    def test_single_variable_ladder_and_budget_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            trn = run_dir / "osc.trn"
            trn.write_text(OSCILLATING_TRN, encoding="utf-8")

            r1 = evaluate_recovery_step(
                run_dir,
                trn,
                last_checkpoint="ckpt-800",
                current_iter=850,
                current_urf_p=0.30,
                checkpoint_continuity=2.5e-3,
                dry_run=False,
                apply_callback=lambda t: {"readback": t["after"]},
            )
            self.assertEqual(r1["state"], ROLLBACK_AND_TUNE)
            self.assertEqual(r1["trial"]["action"], "urf_step_down")
            self.assertEqual(r1["trial"]["after"], 0.2)
            self.assertEqual(r1["attempts_used"], 1)

            r2 = evaluate_recovery_step(
                run_dir,
                trn,
                last_checkpoint="ckpt-800",
                current_iter=880,
                current_urf_p=0.20,
                current_dt_s=0.02,
                dry_run=False,
            )
            self.assertEqual(r2["state"], ROLLBACK_AND_TUNE)
            self.assertEqual(r2["trial"]["action"], "dt_halve")
            self.assertEqual(r2["trial"]["after"], 0.01)
            self.assertEqual(r2["attempts_used"], 2)

            r3 = evaluate_recovery_step(
                run_dir,
                trn,
                last_checkpoint="ckpt-800",
                current_iter=910,
                dry_run=False,
                max_attempts=2,
            )
            self.assertEqual(r3["state"], HALTED_BUDGET_EXHAUSTED)
            self.assertTrue(r3["human_review_required"])

            events = [
                json.loads(line)
                for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(
                [e["action"] for e in events],
                ["checkpoint_rollback", "urf_step_down", "checkpoint_rollback", "dt_halve"],
            )
            self.assertEqual(events[1]["readback"], 0.2)

    def test_residual_worsened_halts_at_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            trn1 = run_dir / "osc1.trn"
            trn1.write_text(OSCILLATING_TRN, encoding="utf-8")
            evaluate_recovery_step(
                run_dir,
                trn1,
                last_checkpoint="ckpt-800",
                checkpoint_continuity=1.0e-3,
                dry_run=False,
            )
            worse = OSCILLATING_TRN + "107 8.0e-03 1.0e-04 1.0e-04 1.0e-04\n"
            trn2 = run_dir / "osc2.trn"
            trn2.write_text(worse, encoding="utf-8")
            r2 = evaluate_recovery_step(run_dir, trn2, last_checkpoint="ckpt-800", dry_run=False)
            self.assertEqual(r2["state"], HALTED_RESIDUAL_WORSENED)
            self.assertEqual(r2["rollback_to"], "ckpt-800")


if __name__ == "__main__":
    unittest.main()
