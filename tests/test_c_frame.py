"""Offline MCP frame contracts: real Run ledgers, isolated sessions, no Fluent launch."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from omp_platform.store import RunStore
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project
from tests.test_execution_closure import Endpoint


class FrameContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch("tempfile.tempdir", str(self.root)))
        from tests.workstation import isolated_workstation
        self.enterContext(isolated_workstation(self.root))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.root / "offline.toml")))
        self.server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])

    def create(self, path):
        args = {"run_dir": str(path)}
        result = self.server.call_tool("create_run", dict(args, decision="offline frame contracts"))
        self.assertEqual(result["status"], "ok", result)
        phase = self.server.call_tool("set_workflow_phase", dict(args, layer="frame"))
        self.assertEqual(phase["status"], "ok", phase)
        return RunStore(path)

    @staticmethod
    def grants(store):
        with closing(sqlite3.connect(store.db_path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT grant_id, status FROM grants ORDER BY rowid").fetchall()

    def redirect(self, link):
        outside = self.root / "unrelated"
        outside.mkdir(exist_ok=True)
        (outside / "private.dat").write_bytes(b"private data")
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside), str(link))
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(outside, target_is_directory=True)
            self.addCleanup(link.unlink)

    def test_inspection_refuses_redirected_stage_roots_and_nested_directories(self):
        for stage in ("solve/logs", "result/subdir"):
            with self.subTest(stage=stage):
                store = self.create(self.root / stage.split("/")[0])
                args = dict(run_dir=str(store.run_dir))
                log = store.run_dir / "solve" / "logs"
                (log / "sample").write_bytes(b"abc")
                info = self.server.call_tool("case_inspect", args)
                self.assertEqual(info["stages"]["solve/logs"], {"file_count": 1, "total_bytes": 3})
                link = store.run_dir / stage
                if link == log:
                    (log / "sample").unlink()
                    log.rmdir()
                self.redirect(link)
                info = self.server.call_tool("case_inspect", args)
                self.assertEqual(info.get("error_code"), "path_security_error")
                self.assertNotIn("stages", info)

    def test_redirected_solver_directory_rejected_before_any_attempt(self):
        project = prepare_synthetic_project(self.root, "04-species-transport")
        store = self.create(project / "runs" / "redirect")
        self.redirect(store.run_dir / "_fluent_cwd")
        endpoint = Endpoint()
        server = OmpMcpServer(backend=PyFluentBackend(launcher=endpoint.launch), allowed_roots=[self.root])
        self.addCleanup(server.call_tool, "disconnect")
        result = server.call_tool("connect", {"run_dir": str(store.run_dir)})
        self.assertEqual(result.get("error_code"), "path_security_error")
        self.assertEqual(endpoint.calls, 0)
        self.assertEqual(store.task_usage()["attempts"], 0)

    def test_cross_layer_reads_do_not_write_or_share_session_layers(self):
        first, second = self.create(self.root / "first"), self.create(self.root / "second")
        a, b = (dict(run_dir=str(store.run_dir)) for store in (first, second))
        observer = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
        self.server.call_tool("set_workflow_phase", dict(a, layer="solve"))
        observer.call_tool("set_workflow_phase", dict(a, layer="deliver"))
        self.assertTrue(self.server.call_tool("connect", b)["connected"])
        with closing(sqlite3.connect(first.db_path.as_uri() + "?mode=ro", uri=True)) as db:
            before = db.execute("PRAGMA data_version").fetchone()
            for session, layer in ((self.server, "solve"), (observer, "deliver")):
                status = session.call_tool("run_status", a)
                self.assertEqual(status["active_layer"], layer)
                self.assertEqual(status["active_grant"]["grant_id"], "autonomous")
                self.assertEqual(session.call_tool("case_inspect", dict(a, verify_hashes=True))["status"], "ok")
                history = session.call_tool("memory_query", dict(a, mode="history"))
                self.assertEqual(history["items"], first.memory_history())
            self.assertEqual(db.execute("PRAGMA data_version").fetchone(), before)
        self.assertEqual(self.server.call_tool("run_status", b)["active_layer"], "frame")
        self.assertEqual(observer.call_tool("run_status", b)["active_layer"], "env")
        self.assertFalse(observer.call_tool("env_probe")["backend_connected"])
        self.assertTrue(self.server.call_tool("env_probe")["backend_connected"])

    def test_standalone_creation_never_replaces_unrelated_projections(self):
        target = self.root / "workspace"
        target.mkdir()
        readme = target / "README.md"
        readme.write_text("Independent project notes")
        outcome = self.server.call_tool("create_run", dict(run_dir=str(target), decision="new run"))
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(readme.read_text(), "Independent project notes")
        self.assertFalse((target / ".evidence").exists())
        empty = target / "empty"
        empty.mkdir()
        self.assertTrue(self.create(empty).db_path.is_file())

    def test_task_stop_blocks_reconnect(self):
        project = prepare_synthetic_project(self.root, "04-species-transport")
        store = self.create(project / "runs" / "stopped")
        args = dict(run_dir=str(store.run_dir))
        revoked = store.revoke_active_grant(reason="stop this task", stop_scope="task")
        self.assertEqual(revoked["stop"]["scope"], "task")
        self.assertEqual(revoked["stop"]["state"], "requested")
        status = self.server.call_tool("run_status", args)
        self.assertEqual(status["task"]["stop"], revoked["stop"])
        self.assertIn("task_stopped", str(self.server.call_tool("connect", args)))
        self.assertFalse(self.server.backend.connected)

    def test_failed_disconnect_keeps_live_binding_and_redacts_exception(self):
        first = self.create(self.root / "first")
        other = self.create(self.root / "other")
        args = dict(run_dir=str(first.run_dir), dimension=2)
        self.assertTrue(self.server.call_tool("connect", args)["connected"])
        with patch.object(self.server.backend, "disconnect", side_effect=OSError("private-session-diagnostic")):
            failed = self.server.call_tool("disconnect")
        with self.subTest(scope="diagnostic"):
            self.assertNotIn("private-session-diagnostic", str(failed))
            self.assertEqual(failed["error_code"], "session_exit_not_verified")
            self.assertTrue(failed["connected"])
        switched = self.server.call_tool("connect", {"run_dir": str(other.run_dir)})
        self.assertEqual(switched.get("error_code"), "session_bound_to_other_run")
        self.assertTrue(self.server.call_tool("connect", args)["connected"])
        self.assertFalse(self.server.call_tool("disconnect")["connected"])

    def test_repeated_disconnect_cannot_turn_unverified_exit_into_success(self):
        project = prepare_synthetic_project(self.root, "04-species-transport")
        store = self.create(project / "runs" / "endpoint")
        args = dict(run_dir=str(store.run_dir))
        endpoint = Endpoint()
        server = OmpMcpServer(backend=PyFluentBackend(launcher=endpoint.launch), allowed_roots=[self.root])
        self.addCleanup(server.call_tool, "disconnect")
        with (patch.dict(os.environ, OMP_FLUENT_MIN_AVAILABLE_RAM_GB="1", OMP_FLUENT_MAX_SLOTS="1"),
              patch("psutil.virtual_memory", return_value=SimpleNamespace(available=32 * 10**9))):
            response = server.call_tool("connect", args)
            self.assertEqual(response["status"], "ok", response)
            self.assertTrue(server.call_tool("connect", args)["reused"])
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                result = server.call_tool("disconnect")
                self.assertFalse(result["connected"])
                self.assertFalse(result["exited"])
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["error_code"], "session_exit_not_verified")
                self.assertNotIn("exit_proof", result)
                self.assertIn("run_status", result["message"])
        task = server.call_tool("run_status", args)["task"]
        self.assertEqual(task["external_holds"], store.external_holds())
        self.assertEqual(task["external_holds"][0]["state"], "unverified")
        self.assertEqual(task["budget"]["attempts"], 1)
        blocked = server.call_tool("connect", args)
        self.assertIn("external_exit_unverified", str(blocked))
        self.assertEqual(endpoint.calls, 1)

    def test_connection_reuse_keeps_state_but_rebind_drops_state_and_checkpoints(self):
        left = self.create(self.root / "left")
        right = self.create(self.root / "right")
        a, b = (dict(run_dir=str(store.run_dir)) for store in (left, right))
        backend = FakeFluentBackend(initial_state={"velocity_m_s": 1.25})
        server = OmpMcpServer(backend=backend, allowed_roots=[self.root])
        server.call_tool("set_workflow_phase", dict(a, layer="solve"))
        self.assertTrue(server.call_tool("connect", a)["connected"])
        patch = dict(a, patch={"boundary": "inlet", "velocity_m_s": 2.5})
        preview = server.call_tool("cfd_transaction", dict(patch, dry_run=True))
        applied = server.call_tool("cfd_transaction", dict(patch, preview_sha256=preview["preview_sha256"],
                                                            idempotency_key="left-inlet"))
        self.assertEqual(applied["status"], "committed", applied)
        checkpoint = backend.checkpoint("left-only")
        self.assertEqual(server.call_tool("connect", b)["error_code"], "session_bound_to_other_run")
        self.assertEqual(server.call_tool("connect", dict(a, cores=2))["error_code"], "session_config_mismatch")
        self.assertTrue(server.call_tool("connect", a)["connected"])
        self.assertEqual(server.call_tool("solve_monitor", a)["state"]["velocity_m_s"], 2.5)
        self.assertFalse(server.call_tool("disconnect")["connected"])
        self.assertTrue(server.call_tool("connect", b)["connected"])
        with self.subTest(scope="session"):
            self.assertEqual(server.call_tool("solve_monitor", b)["state"], {"velocity_m_s": 1.25})
        with self.subTest(scope="checkpoint"):
            self.assertFalse(backend.rollback(checkpoint, check=self.fail)["verified"])
        self.assertEqual(left.list_transactions()[0]["status"], "committed")
        self.assertEqual(right.list_transactions(), [])

    def test_pending_and_unknown_freeze_connect(self):
        store = self.create(self.root / "trial")
        args = dict(run_dir=str(store.run_dir))
        tx, _ = store.begin_transaction(layer="solve", preview_sha256="preview", idempotency_key="lost", request={})
        for status in ("pending", "unknown-interrupted"):
            with self.subTest(status=status):
                if status == "unknown-interrupted":
                    store.finalize_transaction(tx_id=tx["tx_id"], status=status)
                opened = self.server.call_tool("connect", args)
                self.assertEqual(opened.get("error_code"), "writes_frozen_interrupted")
                self.assertFalse(self.server.backend.connected)
        self.assertEqual(store.has_unresolved_transactions()[0]["status"], "unknown-interrupted")

    def test_physics_rejects_unrepresentable_scales_from_finite_inputs(self):
        point = dict(velocity_m_s=2, length_m=1, density_kg_m3=1, viscosity_pa_s=0.1)
        normal = self.server.call_tool("physics_check", point)
        self.assertEqual(normal["scales"]["reynolds"], 20)
        for change in (dict(velocity_m_s=1e300), dict(velocity_m_s=1e-300), dict(area_m2=1e308)):
            with self.subTest(change=change):
                result = self.server.call_tool("physics_check", dict(point, **change))
                self.assertEqual(result["status"], "error")
                self.assertNotIn("scales", result)
        self.assertFalse(self.server.backend.connected)

    def test_probe_reports_only_explicit_confined_configuration_metadata(self):
        path = self.root / "host.toml"
        probe = self.server.call_tool
        escaped = probe("env_probe", {"config_path": "../outside.toml"})
        self.assertEqual(escaped.get("error_code"), "path_security_error")
        self.assertEqual(probe("env_probe", {"config_path": path.name})["config"],
                         {"exists": False, "valid": False})
        self.assertFalse(path.exists())
        path.write_text('schema_version = 2\nlicense_file = "private-host"\nworkspace_root = ".."\n')
        result = probe("env_probe", {"config_path": path.name})
        self.assertEqual(result["config"], {"exists": True, "valid": True, "schema_version": 2})
        self.assertNotIn("private-host", str(result))
        self.assertEqual(probe("env_probe", {"profile_lock_path": "../outside.json"})["error_code"],
                         "path_security_error")
        path.write_text('schema_version = "private-host"\n')
        result = probe("env_probe", {"config_path": path.name})
        self.assertEqual(result["config"], {"exists": True, "valid": False, "error_code": "invalid_config"})
        self.assertNotIn("private-host", str(result))
