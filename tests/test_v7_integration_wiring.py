"""End-to-end integration wiring tests for v7-1 and v7-2."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.geometry.step_audit import audit_step_file
from omp_platform.jobs.supervision import check_budget, reserved_workstation_resources, workstation_slot
from omp_platform.memory.store import MemoryStore
from omp_platform.post.report import build_offline_report, check_report_sync
from omp_platform.recovery import RecoveryStateMachine
from omp_platform.store import RunStore, RunStoreError


class V7IntegrationWiringTests(unittest.TestCase):
    def test_memory_query_uses_bm25_in_main_ranking(self) -> None:
        store = MemoryStore(canonical_root=Path("memory"))
        hits = store.recall_l1(query="SV_Y vtkFLUENTCFFReader", top_k=5)
        self.assertTrue(hits)
        self.assertTrue(any(any(r.startswith("bm25:") for r in h.get("match_reasons", [])) for h in hits))

    def test_report_sync_verifies_event_chain_and_renders_vector_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-rep"
            store = RunStore(run_dir)
            store.init_run(decision="v7 report audit", run_id="rep-v7")
            sm = RecoveryStateMachine()
            sm.evaluate(
                symptom="oscillation",
                current_residual=1e-2,
                equation_residuals={"momentum": 1e-2, "energy": 5e-4},
                checkpoint_ref="ckpt-100",
                proposed_changes={"urf_momentum": 0.5},
            )
            store.save_recovery_state(sm.to_dict())
            rep = build_offline_report(run_dir)
            self.assertEqual(rep["status"], "ok")
            report_text = Path(rep["report_path"]).read_text(encoding="utf-8")
            self.assertIn("ckpt-100", report_text)
            self.assertIn("energy=0.0005", report_text)

            ok = check_report_sync(run_dir)
            self.assertEqual(ok["status"], "ok")
            self.assertTrue(ok["event_chain_audit"]["ok"])

            # Tamper with events.jsonl -> check_report_sync must turn stale
            ev_path = run_dir / ".evidence" / "events.jsonl"
            lines = ev_path.read_text(encoding="utf-8").splitlines()
            ev_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            stale = check_report_sync(run_dir)
            self.assertEqual(stale["status"], "stale")
            self.assertTrue(any(e["section"] == "event_chain" for e in stale["sync_errors"]))

    def test_cli_upgrade_spec_converts_v2_to_v3_without_mutating_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v2_path = root / "v2.json"
            v3_path = root / "v3.json"
            v2 = {
                "schema_version": 2,
                "source": {
                    "kind": "mesh",
                    "rel_path": "inputs/geometry/pipe.msh.h5",
                    "sha256": "b" * 64,
                    "dimension": 3,
                    "coord_unit": "m",
                },
                "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
                "material": {"name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5},
                "boundaries": {
                    "inlet": {"kind": "velocity-inlet", "zone": "in", "velocity_m_s": 1.0},
                    "outlet": {"kind": "pressure-outlet", "zone": "out", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True}},
                    "wall": {"kind": "wall", "zone": "wall"},
                },
                "acceptance": {"mass_balance_rel_tol": 1e-3},
                "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
                "confirmed": True,
                "origin": "cli-test",
            }
            v2_path.write_text(json.dumps(v2), encoding="utf-8")
            rc = cli_main(["upgrade-spec", str(v2_path), "--out", str(v3_path), "--region-zone", "core"])
            self.assertEqual(rc, 0)
            out = json.loads(v3_path.read_text(encoding="utf-8"))
            self.assertEqual(out["schema_version"], 3)
            self.assertEqual(out["regions"]["fluid"]["zone"], "core")

    def test_step_audit_detects_mixed_units_and_open_shell_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mixed = root / "mixed.step"
            mixed.write_text(
                "ISO-10303-21;\n"
                "#1 = SI_UNIT(.MILLI., .METRE.);\n"
                "#2 = SI_UNIT($, .METRE.);\n"
                "#3 = MANIFOLD_SOLID_BREP('body', #4);\n",
                encoding="utf-8",
            )
            res_m = audit_step_file(mixed)
            self.assertEqual(res_m["verdict"], "FAIL")
            self.assertEqual(res_m["reason"], "mixed_length_units_detected")
            self.assertEqual(res_m["length_unit"], "mixed")
            self.assertIn("PF-MESH-MIXED-UNITS", res_m["pitfalls"])

            open_only = root / "open.step"
            open_only.write_text(
                "ISO-10303-21;\n"
                "#1 = SI_UNIT(.MILLI., .METRE.);\n"
                "#2 = OPEN_SHELL('sheet', (#3));\n",
                encoding="utf-8",
            )
            res_o = audit_step_file(open_only)
            self.assertEqual(res_o["verdict"], "BLOCKED")
            self.assertEqual(res_o["reason"], "open_shell_only_no_solid_body")
            self.assertIn("PF-MESH-OPEN-SHELL-ONLY", res_o["pitfalls"])

    def test_slot_ram_reservation_prevents_concurrent_oversubscription(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("tempfile.gettempdir", return_value=tmp):
            with workstation_slot(max_slots=2, reserve_ram_gb=8.0, reserve_cores=4):
                # Pretend another live process owns slot-0 by checking reserved resources without exclude_pid
                res = reserved_workstation_resources()
                self.assertEqual(res["reserved_ram_gb"], 8.0)
                self.assertEqual(res["reserved_cores"], 4.0)

                # Simulate another live PID reserving 8 GB while host has 10 GB available -> requesting 4 GB must fail
                meta = Path(tmp) / "omp-fluent-worker-slot-9.meta.json"
                meta.write_text(json.dumps({"slot_id": 9, "pid": os.getpid() + 99999, "reserved_ram_gb": 8.0, "reserved_cores": 2}), encoding="utf-8")
                with mock.patch("psutil.pid_exists", return_value=True), mock.patch(
                    "psutil.virtual_memory", return_value=mock.MagicMock(available=10 * 10**9)
                ):
                    with self.assertRaisesRegex(RunStoreError, "insufficient_available_memory"):
                        check_budget(Path(tmp), {"max_ram_gb": 4.0, "min_free_disk_gb": 0}, 0, admission=True)


if __name__ == "__main__":
    unittest.main()
