"""Consolidated security, path confinement, audit-chain, config, CLI, and supervision regressions."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from omp_fluent_mcp.cli import main as cli_main
from omp_fluent_mcp.config import load_config, merge_update_config
from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.geometry import features as geom_features
from omp_platform.jobs.supervision import (
    ProgressLease,
    SolveGuard,
    check_budget,
    renewing,
    reserved_workstation_resources,
    workstation_slot,
)
from omp_platform.memory.retrieval import BM25Index
from omp_platform.memory.store import MemoryCard, MemoryStore
from omp_platform.post.report import _render_sections, build_offline_report, check_report_sync
from omp_platform.post.trn_parser import parse_fluent_trn
from omp_platform.project import init_project, init_project_run
from omp_platform.project.cleanup import cleanup_run
from omp_platform.recovery.state_machine import RecoveryConfig, RecoveryStateMachine
from omp_platform.security import (
    AstSecurityError,
    PathSecurityError,
    atomic_copy_file,
    atomic_write_text,
    validate_cad_script,
)
from omp_platform.store import (
    RunStore,
    RunStoreError,
    audit_run_integrity,
    ingest_external_run,
    sha256_file,
    verify_event_chain,
)
from omp_platform.tx.saga import SagaExecutor
from omp_platform.tx.udf import check_udf_build_path
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.handlers_deliver import DELIVER_TOOL_NAMES
from pyfluent_mcp_compat.server import OmpMcpServer
from pyfluent_mcp_compat.universal import cold_reopen_check, native_mesh_check
from tests.workstation import isolated_workstation


class SecurityPathAndCadRegressions(unittest.TestCase):
    def test_step_audit_multiline_mixed_units_open_shell_and_atomic_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "multiline.step"
            src.write_text(
                "ISO-10303-21;\nDATA;\n#10 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,\n.METRE.) );\n"
                "#20 = PRODUCT('测试','测试','',(#1));\nENDSEC;\n",
                encoding="utf-8",
            )
            audit = audit_step_file(src)
            self.assertEqual((audit["length_unit"], audit["verdict"]), ("mm", "FAIL"))
            dst = root / "cleaned.step"
            res = clean_step_non_ascii(src, dst)
            self.assertGreater(res["replaced_bytes"], 0)
            self.assertEqual(audit_step_file(dst)["verdict"], "EVIDENCE-COMPLETE")
            self.assertEqual(list(root.glob("*.tmp")), [])

            mixed = root / "mixed.step"
            mixed.write_text("ISO-10303-21;\n#1 = SI_UNIT(.MILLI., .METRE.);\n#2 = SI_UNIT($, .METRE.);\n#3 = MANIFOLD_SOLID_BREP('body', #4);\n", encoding="utf-8")
            res_m = audit_step_file(mixed)
            self.assertEqual((res_m["verdict"], res_m["reason"], res_m["length_unit"]), ("FAIL", "mixed_length_units_detected", "mixed"))
            self.assertIn("PF-MESH-MIXED-UNITS", res_m["pitfalls"])

            open_only = root / "open.step"
            open_only.write_text("ISO-10303-21;\n#1 = SI_UNIT(.MILLI., .METRE.);\n#2 = OPEN_SHELL('sheet', (#3));\n", encoding="utf-8")
            res_o = audit_step_file(open_only)
            self.assertEqual((res_o["verdict"], res_o["reason"]), ("BLOCKED", "open_shell_only_no_solid_body"))

    def test_atomic_io_symlink_reparse_and_windows_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "out.txt"
            with mock.patch("omp_platform.security.paths._is_reparse_or_symlink", return_value=True):
                with self.assertRaises(PathSecurityError):
                    atomic_write_text(target, "should-not-write")
            self.assertFalse(target.exists())

            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src: Path, dst: Path) -> None:
                calls["n"] += 1
                if calls["n"] < 3:
                    raise PermissionError(5, "Access is denied", str(src))
                real_replace(src, dst)

            with mock.patch("omp_platform.security.paths.os.replace", side_effect=flaky_replace):
                atomic_write_text(target, '{"ok": true}\n')
            self.assertEqual(calls["n"], 3)
            self.assertEqual(list(root.glob("*.tmp")), [])

            src, victim, link = root / "src.txt", root / "victim.txt", root / "dst_link.txt"
            src.write_text("hello", encoding="utf-8")
            victim.write_text("keep", encoding="utf-8")
            try:
                os.symlink(victim, link)
            except (OSError, NotImplementedError):
                return
            with self.assertRaises(PathSecurityError):
                atomic_copy_file(src, link)
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_cad_ast_allowlist_cli_check_cad_and_minimal_env_strip(self) -> None:
        safe = "import FreeCAD\nimport Part\nimport math\nbox = Part.makeBox(10.0, 20.0, math.sqrt(9.0))\n"
        validate_cad_script(safe)
        for bad in (
            "import os\nos.system('whoami')\n",
            "import pathlib\np = pathlib.Path('x')\n",
            "import FreeCAD\nopen('evil.txt', 'w').write('x')\n",
            "from subprocess import Popen\n",
        ):
            with self.subTest(bad=bad), self.assertRaises(AstSecurityError):
                validate_cad_script(bad)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good, bad_file = root / "good.py", root / "bad.py"
            good.write_text(safe, encoding="utf-8")
            bad_file.write_text("import os\nos.remove('x')\n", encoding="utf-8")
            self.assertEqual(cli_main(["check-cad", str(good)]), 0)
            self.assertEqual(cli_main(["check-cad", str(bad_file)]), 1)

            step = root / "valid.step"
            step.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n#2=MANIFOLD_SOLID_BREP('fluid',#3);\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
            fake_exe = root / "freecadcmd.exe"
            fake_exe.write_text("stub", encoding="utf-8")
            captured: dict[str, str] = {}

            def fake_run(cmd, *, env=None, **kwargs):
                captured.update(env or {})
                proc = mock.Mock(returncode=1, stdout=b"")
                return proc

            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret", "OMP_FLUENT_APPROVAL_SECRET": "top-secret"}, clear=False), \
                 mock.patch.object(geom_features.subprocess, "run", side_effect=fake_run):
                res = geom_features.inspect_fluid(step, fake_exe, {})
            self.assertEqual(res["status"], "blocked")
            self.assertEqual(captured.get("OMP_STEP_INPUT"), str(step.resolve()))
            self.assertNotIn("OPENAI_API_KEY", captured)
            self.assertNotIn("OMP_FLUENT_APPROVAL_SECRET", captured)

        script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_architecture.py"
        spec = importlib.util.spec_from_file_location("check_architecture_mod", script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(mod._expr_references_os_environ(ast.parse("{**os.environ, 'X': '1'}", mode="eval").body))
        self.assertFalse(mod._expr_references_os_environ(ast.parse("build_minimal_env(extra={'X': '1'})", mode="eval").body))

    def test_udf_build_path_and_config_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_dir = root / "udf_ok"
            ok_dir.mkdir()
            self.assertEqual(check_udf_build_path(ok_dir), ok_dir.resolve())
            with self.assertRaisesRegex(ValueError, "udf_build_path_contains_whitespace"):
                check_udf_build_path(root / "has space")
            with self.assertRaisesRegex(ValueError, "udf_build_path_non_ascii"):
                check_udf_build_path(root / "中文目录")
            with self.assertRaisesRegex(ValueError, "udf_build_path_too_long"):
                check_udf_build_path(ok_dir, max_length=5)

            for name, body in (("bad_type.toml", "schema_version = 1\nansys_root = 2025\n"), ("bad_schema.toml", "schema_version = true\n"), ("bad_syntax.toml", "schema_version = [unclosed\n")):
                p = root / name
                p.write_text(body, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(p)
            valid_cfg = root / "config.toml"
            with self.assertRaises(ValueError):
                merge_update_config(config_path=valid_cfg, updates={"ansys_root": 123})  # type: ignore[dict-item]
            res = merge_update_config(config_path=valid_cfg, updates={"workspace_root": str(root)})
            self.assertEqual(res["changed_fields"], ["workspace_root"])
            self.assertEqual(load_config(valid_cfg).workspace_root, str(root))


class AuditChainReportAndIngestRegressions(unittest.TestCase):
    def test_event_chain_report_sync_audit_run_and_empty_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-audit"
            store = RunStore(run_dir)
            store.init_run(decision="forensic audit test", run_id="aud-1")

            # Empty gates must NEVER yield EVIDENCE-COMPLETE
            empty_dir = Path(tmp) / "run-empty"
            empty_store = RunStore(empty_dir)
            empty_store.init_run(decision="empty gates test", run_id="aud-empty")
            with empty_store._connect() as conn:
                conn.execute("DELETE FROM gates")
            self.assertEqual(_render_sections(empty_store)[0], Verdict.UNKNOWN)

            sm = RecoveryStateMachine()
            sm.evaluate(symptom="oscillation", current_residual=1e-2, equation_residuals={"momentum": 1e-2, "energy": 5e-4}, checkpoint_ref="ckpt-100", proposed_changes={"urf_momentum": 0.5})
            store.save_recovery_state(sm.to_dict())

            data_file = run_dir / "result" / "summary.txt"
            data_file.parent.mkdir(parents=True, exist_ok=True)
            data_file.write_text("verified-output", encoding="utf-8")
            store.register_artifact(path=data_file, role="summary", producer="test")

            rep = build_offline_report(run_dir)
            self.assertEqual(rep["status"], "ok")
            report_text = Path(rep["report_path"]).read_text(encoding="utf-8")
            self.assertIn("ckpt-100", report_text)
            self.assertIn("energy=0.0005", report_text)
            self.assertEqual(check_report_sync(run_dir)["status"], "ok")
            self.assertEqual(cli_main(["audit-run", str(run_dir)]), 0)
            self.assertTrue(audit_run_integrity(run_dir)["ok"])

            # Strip recovery marker -> stale
            rpath = Path(rep["report_path"])
            start = report_text.index("<!-- omp:auto:recovery:start -->")
            end = report_text.index("<!-- omp:auto:recovery:end -->") + len("<!-- omp:auto:recovery:end -->")
            rpath.write_text(report_text[:start] + report_text[end:], encoding="utf-8")
            self.assertIn({"section": "recovery", "reason": "missing_auto_sync_marker"}, check_report_sync(run_dir)["sync_errors"])
            rpath.write_text(report_text, encoding="utf-8")

            # Tamper registered artifact -> audit-run fails
            data_file.write_text("tampered-output", encoding="utf-8")
            self.assertEqual(cli_main(["audit-run", str(run_dir)]), 1)
            data_file.write_text("verified-output", encoding="utf-8")

            # Tamper events.jsonl -> head_hash_mismatch & event_hash_mismatch & report_sync stale
            ev_path = run_dir / ".evidence" / "events.jsonl"
            run_doc = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertTrue(verify_event_chain(ev_path, expected_head_sha256=run_doc["events_head_sha256"])["ok"])
            lines = ev_path.read_text(encoding="utf-8").splitlines()
            ev_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            self.assertEqual(verify_event_chain(ev_path, expected_head_sha256=run_doc["events_head_sha256"])["reason"], "head_hash_mismatch")
            self.assertEqual(check_report_sync(run_dir)["status"], "stale")
            row0 = json.loads(lines[0])
            row0["action"] = "forged_action"
            lines[0] = json.dumps(row0, ensure_ascii=False)
            ev_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual(verify_event_chain(ev_path)["reason"], "event_hash_mismatch")

    def test_trn_parser_nan_gbk_fatal_signals_and_recovery_from_dict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "diverged.trn"
            trn.write_text(
                "  iter  continuity  x-velocity  y-velocity  time/iter\n"
                "   100  1.2000e-04  2.5000e-05  3.1000e-05  0:00:01  10\n"
                "   101         nan  2.6000e-05  3.2000e-05  0:00:01   9\n"
                "   102  1.3000e-04         inf  3.3000e-05  0:00:01   8\n"
                "   103   -nan(ind)  2.7000e-05  3.4000e-05  0:00:01   7\n"
                "   104  1.4000e-04    1.#QNAN0  3.5000e-05  0:00:01   6\n",
                encoding="utf-8",
            )
            res = parse_fluent_trn(trn)
            self.assertEqual(res["residual_row_count"], 1)
            self.assertEqual(len(res["divergence_flags"]), 4)

            crash = Path(tmp) / "crash.trn"
            lines = ["Auto-Transcript Start Time: 16:54:02, 24 Dec 2026 中国标准时间\n", "  iter  continuity  x-velocity  y-velocity  energy  time/iter\n"]
            lines += [f"  {i}  1.0e-01  NaN  1.0e-02  1.0e-03  0:00:01\n" for i in range(1, 13)]
            lines += ["Error: Negative cell volume detected in zone 4\n", "FlexNet Licensing error:-15,570\n", "Error: host_to_node communication lost\n"]
            crash.write_bytes("".join(lines).encode("gb18030"))
            parsed = parse_fluent_trn(crash)
            self.assertEqual(parsed["non_finite_row_count"], 12)
            self.assertEqual(parsed["fatal_signals"]["negative_cell_volume"], 1)
            self.assertEqual(parsed["fatal_signals"]["license_lost"], 1)
            self.assertEqual(parsed["fatal_signals"]["mpi_host_node_error"], 1)

        for bad in ({"best_residual": float("nan")}, {"best_residual": -0.1}, {"attempts": -1}, {"attempts": True}, {"config": {"worsening_factor": float("inf")}}, {"halted": "false"}):
            with self.assertRaises(ValueError):
                RecoveryStateMachine.from_dict(bad)
        with self.assertRaises(ValueError):
            RecoveryConfig(max_attempts=0)
        with self.assertRaises(ValueError):
            RecoveryConfig(worsening_factor=1.0)

    def test_ingest_external_run_cli_upgrade_spec_and_universal_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas, dat, trn = root / "d0.cas.h5", root / "d0.dat.h5", root / "custom.trn"
            cas.write_bytes(b"fake-hdf5-case")
            dat.write_bytes(b"fake-hdf5-data")
            trn.write_text("  iter  continuity  x-velocity  energy  time/iter\n     1  1.0e-01  5.0e-02  1.0e-04  0:00:01  1\n     2  1.0e-04  2.0e-05  1.0e-08  0:00:00  0\n", encoding="utf-8")
            res = ingest_external_run(root / "ingested", cas_path=cas, dat_path=dat, trn_path=trn, producer="custom-pyfluent")
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["artifacts"]), 3)
            self.assertEqual(cli_main(["ingest-run", str(root / "ingested-cli"), "--cas", str(cas), "--dat", str(dat), "--trn", str(trn)]), 0)
            self.assertTrue(audit_run_integrity(root / "ingested-cli")["ok"])

            # CLI upgrade-spec
            v2_path, v3_path = root / "v2.json", root / "v3.json"
            v2_path.write_text(json.dumps({
                "schema_version": 2,
                "source": {"kind": "mesh", "rel_path": "inputs/geometry/pipe.msh.h5", "sha256": "b" * 64, "dimension": 3, "coord_unit": "m"},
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
            }), encoding="utf-8")
            self.assertEqual(cli_main(["upgrade-spec", str(v2_path), "--out", str(v3_path), "--region-zone", "core"]), 0)
            self.assertEqual(json.loads(v3_path.read_text(encoding="utf-8"))["regions"]["fluid"]["zone"], "core")

            with self.assertRaises(FileNotFoundError):
                native_mesh_check("/nonexistent/mesh.msh", dimension=2)
            with self.assertRaises(ValueError):
                native_mesh_check(cas, dimension=4)
            with self.assertRaises(ValueError):
                cold_reopen_check(cas, dat, iterations=0)


class SupervisionMemoryAndMcpHardeningRegressions(unittest.TestCase):
    def test_bm25_suppresses_noise_and_ranks_in_main_memory_store(self) -> None:
        cards = [
            MemoryCard(id="c1", title="Fluent mesh residual basics", kind="concept", stage=("solve",), applies_to=("steady",), source_path="memory/c1.md", layer="canonical", summary="General fluent mesh residual overview", body="fluent mesh residual solver setup", tags=("fluent", "mesh", "residual")),
            MemoryCard(id="c2", title="Fluent nonconformal thermal contact resistance", kind="pitfall", stage=("solve",), applies_to=("regional",), source_path="memory/c2.md", layer="canonical", summary="Contact resistance jump error on nonconformal sliding interface", body="fluent mesh residual nonconformal contact_resistance_m2_k_w shadow_zone", tags=("fluent", "nonconformal", "thermal-contact")),
            MemoryCard(id="c3", title="Fluent mesh quality skewness", kind="concept", stage=("mesh",), applies_to=("steady",), source_path="memory/c3.md", layer="canonical", summary="Fluent mesh skewness and orthogonal quality", body="fluent mesh residual skewness", tags=("fluent", "mesh")),
        ]
        idx = BM25Index(cards)
        self.assertGreater(idx.score("fluent mesh nonconformal contact_resistance_m2_k_w", "c2"), idx.score("fluent mesh nonconformal contact_resistance_m2_k_w", "c1") * 2.0)
        hits = MemoryStore(canonical_root=Path("memory")).recall_l1(query="SV_Y vtkFLUENTCFFReader", top_k=5)
        self.assertTrue(hits and any(any(r.startswith("bm25:") for r in h.get("match_reasons", [])) for h in hits))

    def test_workstation_slots_ram_budget_hint_and_progress_lease(self) -> None:
        class _FakeStore:
            def __init__(self) -> None:
                self.beats = 0

            def heartbeat(self, worker: str) -> None:
                self.beats += 1

        fstore = _FakeStore()
        with renewing(fstore, "w-1", interval_s=0.03, stall_timeout_s=0.08) as lease:
            time.sleep(0.20)
            self.assertTrue(lease.stalled)
        self.assertLessEqual(fstore.beats, 3)

        with tempfile.TemporaryDirectory() as tmp, isolated_workstation(tmp):
            with (mock.patch("psutil.cpu_count", return_value=8),
                  mock.patch("psutil.virtual_memory", return_value=mock.MagicMock(available=20 * 10**9)),
                  workstation_slot(max_slots=2, reserve_ram_gb=8.0, reserve_cores=4) as s0):
                self.assertEqual(s0, 0)
                with workstation_slot(max_slots=2) as s1:
                    self.assertEqual(s1, 1)
                    with self.assertRaisesRegex(RunStoreError, "workstation_busy"):
                        with workstation_slot(max_slots=2):
                            pass
                res = reserved_workstation_resources()
                self.assertEqual((res["reserved_ram_gb"], res["reserved_cores"]), (8.0, 4.0))
                meta = Path(tmp) / "omp-fluent-worker-slot-9.meta.json"
                meta.write_text(json.dumps({"slot_id": 9, "pid": os.getpid() + 99999, "reserved_ram_gb": 8.0, "reserved_cores": 2}), encoding="utf-8")
                with mock.patch("psutil.pid_exists", return_value=True), mock.patch("psutil.virtual_memory", return_value=mock.MagicMock(available=10 * 10**9)):
                    with self.assertRaisesRegex(RunStoreError, "insufficient_available_memory"):
                        check_budget(Path(tmp), {"max_ram_gb": 4.0, "min_free_disk_gb": 0}, 0, admission=True)

            # Tight RAM cap SP0 RSS hint
            fake_proc = mock.MagicMock()
            fake_proc.memory_info.return_value = mock.MagicMock(rss=2_100_000_000)
            fake_proc.children.return_value = []
            with mock.patch("omp_platform.jobs.supervision.psutil.Process", return_value=fake_proc):
                with self.assertRaises(RunStoreError) as ctx:
                    check_budget(Path(tmp), {"max_ram_gb": 2.0, "max_wall_seconds": 600}, 1.0)
            self.assertIn("Fluent 24.2 SP0 baseline RSS", str(ctx.exception))

            # ProgressLease propagation through Server -> Saga -> SolveGuard
            run_dir = Path(tmp) / "run-lease"
            store = RunStore(run_dir)
            store.init_run(decision="lease propagation", run_id="lease-1")
            grant = store.get_active_grant()
            store.transition_solve_job("j1", "submit", grant_id=grant["grant_id"], preview_sha256="lease-test")
            store.transition_solve_job("j1", "claim", worker="w-1")
            lease_obj = ProgressLease()
            srv = OmpMcpServer(backend_mode="fake", allowed_roots=[Path(tmp)])
            srv.progress_lease = lease_obj
            executor = SagaExecutor(store, FakeFluentBackend(), progress_lease=srv.progress_lease)
            t0 = lease_obj.last_progress_monotonic
            time.sleep(0.02)
            SolveGuard(store, "w-1", grant, {"max_wall_seconds": 60, "min_free_disk_gb": 0}, "tx-1", progress_lease=executor.progress_lease)()
            self.assertGreater(lease_obj.last_progress_monotonic, t0)

    def test_l5_handlers_write_freeze_cleanup_dag_and_server_rlock(self) -> None:
        self.assertEqual(DELIVER_TOOL_NAMES, {"figure_render", "figure_audit", "report_build", "approve_gate", "cleanup_run", "distill_pitfall"})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = init_project(root, "sec02-proj")
            run_dir = Path(init_project_run(proj["project_dir"], decision="sec02")["run_dir"])
            with self.assertRaisesRegex(RunStoreError, "protected"):
                RunStore(run_dir).set_kv("spec_snapshot_sha256", "a" * 64)

            srv = OmpMcpServer(allowed_roots=[root], backend_mode="fake")
            standalone = root / "standalone-run"
            srv.call_tool("create_run", {"run_dir": str(standalone), "decision": "freeze"})
            srv.call_tool("set_workflow_phase", {"run_dir": str(standalone), "layer": "deliver"})
            self.assertEqual(srv.call_tool("approve_gate", {"run_dir": str(standalone), "gate_id": "delivery", "verdict": "PASS", "reason": "try"})["error_code"], "gate_blocked")
            self.assertEqual(srv.call_tool("report_build", {"run_dir": str(standalone)})["status"], "ok")

            sstore = RunStore(standalone)
            tx, _ = sstore.begin_transaction(idempotency_key="idem-broken", layer="solve", preview_sha256="b" * 64, request={"iterations": 5})
            sstore.finalize_transaction(tx_id=tx["tx_id"], status="unknown-interrupted", error={"code": "simulated_power_loss"})
            step = root / "part.step"
            step.write_text("ISO-10303-21;\n#1=MANIFOLD_SOLID_BREP('pipe',#2);\nEND-ISO-10303-21;\n", encoding="utf-8")
            srv.call_tool("set_workflow_phase", {"run_dir": str(standalone), "layer": "mesh"})
            self.assertEqual(srv.call_tool("geometry_prepare", {"run_dir": str(standalone), "step_path": str(step)})["error_code"], "writes_frozen_interrupted")
            srv.call_tool("set_workflow_phase", {"run_dir": str(standalone), "layer": "deliver"})
            for tool, extra in (("figure_render", {"figure_id": "f1"}), ("report_build", {}), ("approve_gate", {"gate_id": "inputs", "verdict": Verdict.EVIDENCE_COMPLETE.value, "reason": "test"})):
                self.assertEqual(srv.call_tool(tool, {"run_dir": str(standalone), **extra})["error_code"], "writes_frozen_interrupted")

            # Cleanup DAG protection
            runs_root = root / "runs"
            parent_dir, child_dir = runs_root / "run-parent", runs_root / "run-child"
            p_store = RunStore(parent_dir)
            p_store.init_run(decision="parent run", run_id="run-parent")
            ckpt_dir = parent_dir / "solve" / "checkpoints"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            ckpt_ref, ckpt_old = ckpt_dir / "step100.cas.h5", ckpt_dir / "step050.cas.h5"
            ckpt_ref.write_bytes(b"referenced-by-child")
            ckpt_old.write_bytes(b"unreferenced-old")
            final_dir = parent_dir / "solve" / "final"
            final_dir.mkdir(parents=True, exist_ok=True)
            final_cas = final_dir / "final.cas.h5"
            final_cas.write_bytes(b"final-cas")
            p_store.register_artifact(path=final_cas, role="final_case", producer="test")
            RunStore(child_dir).init_run(decision="child branch", run_id="run-child", parent_run_id="run-parent", parent_checkpoint_sha256=sha256_file(ckpt_ref))
            res = cleanup_run(parent_dir, dry_run=False, keep_latest_checkpoints=0)
            self.assertEqual(res["status"], "cleaned")
            self.assertTrue(ckpt_ref.is_file() and ckpt_old.is_file() and not res["deleted"])

            # Concurrent reentrant _call_lock
            errors: list[Exception] = []

            def _worker():
                try:
                    for _ in range(5):
                        self.assertEqual(srv.call_tool("env_probe", {})["status"], "ok")
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=_worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
