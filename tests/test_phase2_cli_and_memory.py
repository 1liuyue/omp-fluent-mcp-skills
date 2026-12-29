"""Regression tests for Phase 2 CLI commands, SP0 pitfall cards, and full-official demo recipes."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from demo.pyfluent_cases import prepare_case_project
from omp_platform.memory.store import MemoryStore
from omp_platform.project.manager import check_project, init_project, init_project_run, register_input_file

REPO = Path(__file__).resolve().parents[1]


class TestPhase2CliAndMemory(unittest.TestCase):
    def test_three_new_sp0_pitfall_cards_recall(self) -> None:
        mem = MemoryStore(REPO / "memory")
        hits_fmd = [item["id"] for item in mem.recall_pitfalls(error_text="ftm-wf-out-E:\\case\\.msh.h5 mpt_accept connection timed out", top_k=3)]
        self.assertIn("omp-public/pitfalls/PF-SP0-FTM-EMPTY-FMDFILENAME", hits_fmd)

        hits_axis = [item["id"] for item in mem.recall_pitfalls(error_text="final_readback_mismatch symmetry missing axis boundary", top_k=3)]
        self.assertIn("omp-public/pitfalls/PF-SP0-AXIS-AUTO-RENAME", hits_axis)

        hits_dead = [item["id"] for item in mem.recall_pitfalls(error_text="Missing or extraneous adjacency origin- zoneType 40", top_k=3)]
        self.assertIn("omp-public/pitfalls/PF-SP0-FTM-DEAD-ZONES-AND-UNITS", hits_dead)

    def test_cli_stop_task_blocks_solve_submit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_case_project(root, "01-mixing-elbow")
            created = init_project_run(proj, decision="Phase 2 CLI test", run_id="cli-test-01")
            run_dir = Path(created["run_dir"])

            env = {**os.environ, "OMP_FLUENT_ALLOWED_ROOTS": str(root)}
            # 1. Emergency stop via omp-fluent stop-task
            p1 = subprocess.run(
                [sys.executable, "-m", "omp_fluent_mcp.cli", "stop-task", str(run_dir), "--scope", "task", "--reason", "cli_test_stop"],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            stopped = json.loads(p1.stdout)
            self.assertEqual(stopped["status"], "revoked")

            # 2. omp-fluent solve submit AFTER stop-task must be denied
            p2 = subprocess.run(
                [sys.executable, "-m", "omp_fluent_mcp.cli", "solve", "submit", str(run_dir), "--backend", "fake"],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p2.returncode, 0)
            denied = json.loads(p2.stdout or p2.stderr)
            self.assertIn(denied.get("error_code"), {"task_stopped", "permission_denied", "RunStoreError"})

    def test_full_official_demo_recipes_validate_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 02 official L2 periodic Watertight mesh_spec.json & L3 14-region spec.json
            scdoc = root / "cht_fin_htc_new.scdoc"
            scdoc.write_bytes(b"synthetic-scdoc")
            p02_l2 = prepare_case_project(root, "02-conjugate-heat-transfer", official_file=scdoc, spec_filename="mesh_spec.json")
            chk02_l2 = check_project(p02_l2)
            self.assertEqual(chk02_l2["route"], "regional_setup")
            self.assertIn("mesh", chk02_l2["required_actions"])

            # 04 official gascomb.msh.gz 2D axisymmetric combustion spec.json
            msh = root / "gascomb.msh.gz"
            msh.write_bytes(b"synthetic-gz")
            p04 = prepare_case_project(root, "04-species-transport", official_file=msh)
            chk04 = check_project(p04)
            self.assertEqual(chk04["route"], "solve")
            self.assertEqual(chk04["required_actions"], ["solve", "qualify"])

            # 05 official catalytic_converter.dsco L2 mesh_spec.json
            dsco = root / "catalytic_converter.dsco"
            dsco.write_bytes(b"synthetic-dsco")
            p05_l2 = prepare_case_project(root, "05-catalytic-converter", official_file=dsco, spec_filename="mesh_spec.json")
            chk05_l2 = check_project(p05_l2)
            self.assertEqual(chk05_l2["route"], "regional_setup")
            self.assertIn("mesh", chk05_l2["required_actions"])

            # 06 official exhaust_system.fmd L2->L3 FTM spec.json
            fmd = root / "exhaust_system.fmd"
            fmd.write_bytes(b"synthetic-fmd")
            p06 = prepare_case_project(root, "06-exhaust-system-ftm", official_file=fmd)
            chk06 = check_project(p06)
            self.assertEqual(chk06["route"], "mesh_then_solve")
            self.assertEqual(chk06["required_actions"], ["mesh", "qualify", "solve"])


if __name__ == "__main__":
    unittest.main()
