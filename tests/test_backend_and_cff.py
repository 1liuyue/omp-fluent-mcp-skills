"""Tests for FluentBackendProtocol, PyFluentBackend, honest backend factory, and CFF HDF5 reader."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np

from omp_platform.post import load_cff_fields, read_cff_sv_y, reconstruct_cff_cell_centroids
from omp_platform.project import CleanupError, cleanup_run
from omp_platform.store import RunStore
from omp_platform.tx import SagaExecutor
from pyfluent_mcp_compat.backends import (
    BackendUnavailableError,
    FakeFluentBackend,
    FluentBackendProtocol,
    PyFluentBackend,
    UnavailableFluentBackend,
    create_backend,
)
from pyfluent_mcp_compat.server import OmpMcpServer


class _MockFileApi:
    def __init__(self) -> None:
        self.written: list[str] = []
        self.read: list[str] = []

    def write_case_data(self, *, file_name: str) -> None:
        stem = Path(file_name)
        stem.parent.mkdir(parents=True, exist_ok=True)
        stem.with_suffix(".cas.h5").write_bytes(b"cas")
        stem.with_suffix(".dat.h5").write_bytes(b"dat")
        self.written.append(file_name)

    def read_case_data(self, *, file_name: str) -> None:
        self.read.append(file_name)


class _MockSettingsApi:
    def __init__(self) -> None:
        self.file = _MockFileApi()
        self.iter_calls: list[int] = []

        class _RunCalc:
            def __init__(self, outer: _MockSettingsApi) -> None:
                self._outer = outer

            def iterate(self, *, iter_count: int) -> None:
                self._outer.iter_calls.append(iter_count)

        class _Solution:
            def __init__(self, outer: _MockSettingsApi) -> None:
                self.run_calculation = _RunCalc(outer)

        class _Attr:
            def __init__(self) -> None:
                self.value: Any = None

            def set_state(self, val: Any) -> None:
                self.value = val

            def get_state(self) -> Any:
                return self.value

        class _Viscous:
            def __init__(self) -> None:
                self.model = _Attr()
                self.k_omega_model = _Attr()

        class _Models:
            def __init__(self) -> None:
                self.viscous = _Viscous()

        class _Setup:
            def __init__(self) -> None:
                self.models = _Models()

        self.solution = _Solution(self)
        self.setup = _Setup()


class _MockFluentSession:
    def __init__(self) -> None:
        self.settings = _MockSettingsApi()
        self.exited = False

    def exit(self) -> None:
        self.exited = True


class TestBackendArchitecture(unittest.TestCase):
    def test_protocol_conformance(self) -> None:
        self.assertIsInstance(FakeFluentBackend(), FluentBackendProtocol)
        self.assertIsInstance(UnavailableFluentBackend(), FluentBackendProtocol)
        self.assertIsInstance(PyFluentBackend(), FluentBackendProtocol)

    def test_no_silent_fallback_to_fake_backend(self) -> None:
        with patch("pyfluent_mcp_compat.backends.factory._has_pyfluent", return_value=False):
            auto_bk = create_backend("auto")
            self.assertIsInstance(auto_bk, UnavailableFluentBackend)
            self.assertEqual(auto_bk.backend_status, "unavailable")
            with self.assertRaises(BackendUnavailableError):
                create_backend("pyfluent")

            srv = OmpMcpServer(backend_mode="auto")
            probe = srv.call_tool("env_probe", {})
            self.assertEqual(probe["status"], "ok")
            self.assertEqual(probe["backend_name"], "unavailable")
            self.assertEqual(probe["backend_status"], "unavailable")
            conn = srv.call_tool("connect", {})
            self.assertEqual(conn["status"], "unavailable")
            self.assertEqual(conn["error_code"], "fluent_unavailable")

    def test_explicit_fake_backend_works(self) -> None:
        bk = create_backend("fake")
        self.assertIsInstance(bk, FakeFluentBackend)
        self.assertEqual(bk.backend_status, "simulated")
        srv = OmpMcpServer(backend_mode="fake")
        probe = srv.call_tool("env_probe", {})
        self.assertEqual(probe["backend_name"], "fake-fluent-m0")
        self.assertEqual(probe["backend_status"], "simulated")

    def test_pyfluent_backend_cwd_isolation_and_saga_hooks(self) -> None:
        captured: dict[str, Any] = {}
        mock_sess = _MockFluentSession()

        def fake_launch(**kwargs: Any) -> _MockFluentSession:
            captured.update(kwargs)
            return mock_sess

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "run_01"
            bk = PyFluentBackend(
                dimension=2,
                precision="double",
                processor_count=2,
                work_dir=work_dir,
                launcher=fake_launch,
            )
            info = bk.connect()
            self.assertTrue(info["connected"])
            # Must use dimension= (not deprecated version=) and isolated _fluent_cwd
            self.assertEqual(captured["dimension"], 2)
            self.assertNotIn("version", captured)
            self.assertEqual(Path(captured["cwd"]), work_dir.resolve() / "_fluent_cwd")

            ckpt = bk.checkpoint("before-solve")
            # Unsupported patch keys must fail closed (never silently accepted)
            with self.assertRaises(ValueError) as bad_ctx:
                bk.apply_patch({"inlet_velocity_m_s": 2.5})
            self.assertIn("unsupported_patch_keys", str(bad_ctx.exception))

            applied = bk.apply_patch({"iterations": 5, "turbulence_model": "sst-k-omega"})
            self.assertEqual(applied["iterations"], 5)
            self.assertEqual(mock_sess.settings.iter_calls, [5])
            self.assertEqual(mock_sess.settings.setup.models.viscous.model.value, "k-omega")
            self.assertEqual(mock_sess.settings.setup.models.viscous.k_omega_model.value, "sst")
            # readback queries live Fluent settings directly (never echoes _shadow_state)
            self.assertEqual(bk.readback(["turbulence_model"]), {"turbulence_model": "sst-k-omega"})
            self.assertEqual(bk.readback(["iterations"]), {"iterations": None})

            rb = bk.rollback(ckpt)
            self.assertTrue(rb["verified"])
            self.assertEqual(len(mock_sess.settings.file.read), 1)
            # _shadow_state is restored to pre-patch state after successful rollback
            self.assertNotIn("iterations", bk._shadow_state)

            # Corrupt checkpoint file triggers hash mismatch and verified=False
            ckpt_cas = Path(rb["cas_path"])
            ckpt_cas.write_bytes(b"corrupted")
            rb_bad = bk.rollback(ckpt)
            self.assertFalse(rb_bad["verified"])
            self.assertIn("hash mismatch", rb_bad["error"])

            # Path traversal in checkpoint label must be rejected
            with self.assertRaises(ValueError):
                bk.checkpoint("../../outside")

            # Parameter validation must happen BEFORE mutating Fluent (no partial side effects)
            prev_iters = list(mock_sess.settings.iter_calls)
            with self.assertRaises(ValueError):
                bk.apply_patch({"iterations": 9, "turbulence_model": "nonexistent-model"})
            self.assertEqual(mock_sess.settings.iter_calls, prev_iters)

            cas, dat = bk.save_case_data(work_dir / "solve" / "final")
            self.assertTrue(cas.is_file() and dat.is_file())
            rl = bk.reload_case_data(cas, dat)
            self.assertTrue(rl["reloaded"] and rl["finite_ok"])

            disc = bk.disconnect()
            self.assertFalse(disc["connected"])
            self.assertTrue(mock_sess.exited)

    def test_saga_auto_rollback_on_live_readback_mismatch(self) -> None:
        mock_sess = _MockFluentSession()
        # Simulate Fluent silently keeping 'laminar' even when asked to switch to 'sst-k-omega'
        mock_sess.settings.setup.models.viscous.model.value = "laminar"

        def stubborn_set_state(val: Any) -> None:
            # Silently ignore write to simulate solver refusing the change
            pass

        mock_sess.settings.setup.models.viscous.model.set_state = stubborn_set_state  # type: ignore[method-assign]

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_saga"
            store = RunStore(run_dir)
            store.init_run(decision="Saga auto-rollback verification")
            proposed = store.propose_grant(scope="write-approved", allow_actions=["solve"])
            store.approve_grant_oob(nonce=str(proposed["challenge_nonce"]), grantor="human")

            bk = PyFluentBackend(dimension=2, work_dir=run_dir, launcher=lambda **_: mock_sess)
            bk.connect()
            saga = SagaExecutor(store, bk)
            patch = {"turbulence_model": "sst-k-omega"}
            preview = saga.dry_run(layer="solve", patch=patch)
            res = saga.execute(
                idempotency_key="tx-mismatch-001",
                layer="solve",
                patch=patch,
                preview_sha256=preview["preview_sha256"],
            )
            self.assertEqual(res["status"], "rolled_back")
            self.assertNotIn("turbulence_model", bk._shadow_state)

    def test_server_round2_security_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_a = Path(tmp) / "run_a"
            run_b = Path(tmp) / "run_b"
            store_a = RunStore(run_a)
            store_a.init_run(decision="Round 2 guard checks")
            prop = store_a.propose_grant(scope="write-approved", allow_actions=["solve"])
            store_a.approve_grant_oob(nonce=str(prop["challenge_nonce"]), grantor="human")
            store_a.set_session_layer("s-r2", "solve")

            class _FailingReloadBackend(FakeFluentBackend):
                def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]:
                    return {"reloaded": False, "finite_ok": False, "error": "corrupt_file"}

            srv = OmpMcpServer(session_id="s-r2", backend=_FailingReloadBackend())
            # Binding session to run_a blocks silent switch to run_b until disconnected
            self.assertEqual(srv.call_tool("connect", {"run_dir": str(run_a)})["status"], "ok")
            sw = srv.call_tool("connect", {"run_dir": str(run_b)})
            self.assertEqual(sw["error_code"], "session_bound_to_other_run")

            # save_reload failure must NOT report status=ok or write reload receipt
            sr = srv.call_tool("solve_control", {"run_dir": str(run_a), "action": "save_reload"})
            self.assertEqual(sr["status"], "error")
            self.assertEqual(sr["error_code"], "reload_verification_failed")
            self.assertFalse((run_a / "solve" / "final" / "reload-receipt.json").exists())

            # recover_tx via MCP must require out-of-band CLI even with active grant and fake operator
            rec = srv.call_tool(
                "recover_tx",
                {"run_dir": str(run_a), "tx_id": "tx-1", "resolution": "mark-aborted", "operator": "alice"},
            )
            self.assertEqual(rec["error_code"], "oob_cli_required")

            srv.call_tool("disconnect", {})
            self.assertEqual(srv.call_tool("connect", {"run_dir": str(run_b)})["status"], "ok")

    def test_round3_cleanup_pairing_pending_and_saga_float_tol(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_r3"
            store = RunStore(run_dir)
            store.init_run(decision="Round 3 verification")
            # Register valid final artifact under solve/final/
            final_cas = run_dir / "solve" / "final" / "final.cas.h5"
            final_cas.parent.mkdir(parents=True, exist_ok=True)
            final_cas.write_bytes(b"final-cas")
            store.register_artifact(path=final_cas, role="final_case", producer="test")

            # Two paired checkpoints (older c1, newer c2)
            ckpt_dir = run_dir / "solve" / "checkpoints"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            c1_cas, c1_dat = ckpt_dir / "c1.cas.h5", ckpt_dir / "c1.dat.h5"
            c2_cas, c2_dat = ckpt_dir / "c2.cas.h5", ckpt_dir / "c2.dat.h5"
            c1_cas.write_bytes(b"1"); c1_dat.write_bytes(b"1")
            c2_cas.write_bytes(b"2"); c2_dat.write_bytes(b"2")
            os.utime(c1_cas, (1000, 1000)); os.utime(c1_dat, (1010, 1010))
            # Deliberately make c2.cas slightly older than c2.dat to catch file-level splitting bugs
            os.utime(c2_cas, (1005, 1005)); os.utime(c2_dat, (1020, 1020))

            # Pending transaction must block cleanup
            store.begin_transaction(idempotency_key="pending-1", layer="solve", preview_sha256="abc", request={})
            with self.assertRaises(CleanupError) as ctx:
                cleanup_run(run_dir, dry_run=False, keep_latest_checkpoints=1)
            self.assertEqual(ctx.exception.code, "run_interrupted")

            # Mark resolved, then keep_latest_checkpoints=1 must keep BOTH c2.cas.h5 and c2.dat.h5
            txs = store.list_transactions()
            store.finalize_transaction(tx_id=str(txs[0]["tx_id"]), status="committed")
            res = cleanup_run(run_dir, dry_run=False, keep_latest_checkpoints=1)
            self.assertTrue(c2_cas.exists() and c2_dat.exists())
            self.assertFalse(c1_cas.exists() or c1_dat.exists())
            self.assertEqual(len(res["kept_checkpoints"]), 2)

            # PyFluentBackend checkpoint writes into <work_dir>/solve/checkpoints/
            bk = PyFluentBackend(dimension=2, work_dir=run_dir, launcher=lambda **_: _MockFluentSession())
            bk.connect()
            bk.checkpoint("unified")
            self.assertTrue((run_dir / "solve" / "checkpoints" / "unified.cas.h5").is_file())
            bk.disconnect()

            # SagaExecutor float comparison tolerates IEEE 754 noise (1e-17) and rejects NaN
            from omp_platform.tx.saga import _values_match
            self.assertTrue(_values_match(0.075, 0.07500000000000001))
            self.assertFalse(_values_match(0.075, float("nan")))
            self.assertFalse(_values_match(True, 1.0))


class TestCffHdf5Reader(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("h5py") is not None, "h5py not installed")
    def test_sv_y_and_c0_c1_length_mismatch(self) -> None:
        import h5py  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas = root / "sample.cas.h5"
            dat = root / "sample.dat.h5"

            # Minimal 2-cell 2D quad mesh: 6 nodes, 7 faces (1 interior + 6 boundary)
            coords = np.array(
                [
                    [0.0, 0.0],
                    [1.0, 0.0],
                    [2.0, 0.0],
                    [0.0, 1.0],
                    [1.0, 1.0],
                    [2.0, 1.0],
                ],
                dtype=np.float64,
            )
            # Face 0 is the only interior face connecting cell 1 and cell 2
            f_nodes = np.array(
                [
                    2, 5,  # interior (c0=1, c1=2)
                    1, 2,  # bnd c0=1
                    2, 3,  # bnd c0=2
                    3, 6,  # bnd c0=2
                    6, 5,  # bnd c0=2
                    5, 4,  # bnd c0=1
                    4, 1,  # bnd c0=1
                ],
                dtype=np.int64,
            )
            nnodes = np.full(7, 2, dtype=np.int64)
            c0 = np.array([1, 1, 2, 2, 2, 1, 1], dtype=np.int64)
            c1 = np.array([2], dtype=np.int64)  # shorter than c0 (CFF invariant!)

            with h5py.File(cas, "w") as chf:
                chf.create_dataset("meshes/1/nodes/coords/1", data=coords)
                chf.create_dataset("meshes/1/faces/c0/1", data=c0)
                chf.create_dataset("meshes/1/faces/c1/1", data=c1)
                chf.create_dataset("meshes/1/faces/nodes/1/nnodes", data=nnodes)
                chf.create_dataset("meshes/1/faces/nodes/1/nodes", data=f_nodes)

            sv_y = np.array([[0.25, 0.75], [np.nan, 0.1]], dtype=np.float64)
            with h5py.File(dat, "w") as dhf:
                dhf.create_dataset("results/1/phase-1/cells/SV_Y/1", data=sv_y)
                dhf.create_dataset("results/1/phase-1/cells/SV_U/1", data=np.array([1.0, 2.0]))

            res_y = read_cff_sv_y(dat, species_index=0)
            self.assertEqual(res_y["shape"], [2, 2])
            self.assertEqual(res_y["finite_count"], 1)
            self.assertEqual(res_y["nan_count"], 1)
            self.assertAlmostEqual(res_y["mean"], 0.25)

            cent = reconstruct_cff_cell_centroids(cas, n_cells=2)
            self.assertEqual(cent.shape, (2, 2))
            self.assertAlmostEqual(cent[0, 0], 0.5, places=6)
            self.assertAlmostEqual(cent[1, 0], 1.5, places=6)

            loaded = load_cff_fields(cas, dat, field_names=("SV_U", "SV_Y"))
            self.assertEqual(loaded["n_cells"], 2)
            self.assertIn("SV_U", loaded["fields"])

            # Multi-zone CFF face groups must fail closed instead of silently dropping faces
            cas_multi = root / "multi.cas.h5"
            with h5py.File(cas_multi, "w") as chf:
                chf.create_dataset("meshes/1/nodes/coords/1", data=coords)
                chf.create_dataset("meshes/1/faces/c0/1", data=c0)
                chf.create_dataset("meshes/1/faces/c0/2", data=c0)
            with self.assertRaises(NotImplementedError):
                reconstruct_cff_cell_centroids(cas_multi)


if __name__ == "__main__":
    unittest.main()
