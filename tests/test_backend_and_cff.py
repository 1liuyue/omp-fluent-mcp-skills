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
from omp_platform.project import CleanupError, cleanup_run, init_project, init_project_run
from omp_platform.store import RunStore
from omp_platform.tx import SagaExecutor, compile_transaction_plan
from omp_platform.tx.binding import prepare_execution
from tests._demo_fixtures import prepare_synthetic_project
from tests._host_receipts import host_matrix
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
        from types import SimpleNamespace
        self.application_runtime = SimpleNamespace(is_solution_data_available=lambda: True,
                                                   get_build_info=lambda: SimpleNamespace(build_id='isolated-SP0'))
        self.health_check = SimpleNamespace(is_serving=True)
        self.get_fluent_version = lambda: SimpleNamespace(value='24.2.0')

    def exit(self) -> None:
        self.exited = True


class TestBackendArchitecture(unittest.TestCase):
    def test_protocol_conformance(self) -> None:
        self.assertIsInstance(FakeFluentBackend(), FluentBackendProtocol)
        self.assertIsInstance(UnavailableFluentBackend(), FluentBackendProtocol)
        self.assertIsInstance(PyFluentBackend(), FluentBackendProtocol)
        with self.assertRaises(BackendUnavailableError):
            UnavailableFluentBackend().execution_identity()
        with self.assertRaisesRegex(ValueError, 'live_solver_unavailable'):
            FakeFluentBackend().execution_identity()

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
                compile_transaction_plan({}, {"inlet_velocity_m_s": 2.5})
            self.assertIn("unsupported_patch_keys", str(bad_ctx.exception))

            bk.apply_plan(compile_transaction_plan({}, {"iterations": 5, "turbulence_model": "sst-k-omega"}),
                          lambda: self.assertTrue(bk.connected))
            self.assertEqual(mock_sess.settings.iter_calls, [5])
            self.assertEqual(mock_sess.settings.setup.models.viscous.model.value, "k-omega")
            self.assertEqual(mock_sess.settings.setup.models.viscous.k_omega_model.value, "sst")
            # readback queries live Fluent settings directly (never echoes _shadow_state)
            self.assertEqual(bk.readback(["turbulence_model"]), {"turbulence_model": "sst-k-omega"})
            self.assertEqual(bk.readback(["iterations"]), {"iterations": None})

            rb = bk.rollback(ckpt, check=lambda: self.assertTrue(bk.connected))
            self.assertTrue(rb["verified"])
            self.assertEqual(len(mock_sess.settings.file.read), 1)
            self.assertIsNone(bk.read_state().get("iterations"))

            # Corrupt checkpoint file triggers hash mismatch and verified=False
            ckpt_cas = Path(rb["cas_path"])
            ckpt_cas.write_bytes(b"corrupted")
            rb_bad = bk.rollback(ckpt, check=lambda: self.assertTrue(bk.connected))
            self.assertFalse(rb_bad["verified"])
            self.assertIn("hash mismatch", rb_bad["error"])

            # Path traversal in checkpoint label must be rejected
            with self.assertRaises(ValueError):
                bk.checkpoint("../../outside")

            # Parameter validation must happen BEFORE mutating Fluent (no partial side effects)
            prev_iters = list(mock_sess.settings.iter_calls)
            with self.assertRaises(ValueError):
                compile_transaction_plan({}, {"iterations": 9, "turbulence_model": "nonexistent-model"})
            self.assertEqual(mock_sess.settings.iter_calls, prev_iters)

            cas, dat = bk.save_case_data(work_dir / "solve" / "final")
            self.assertTrue(cas.is_file() and dat.is_file())
            rl = bk.reload_case_data(cas, dat, check=lambda: self.assertTrue(bk.connected))
            self.assertFalse(rl['reloaded'] or rl['finite_ok'])  # nonempty files are not proof of a CFF pair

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
            project = init_project(Path(tmp), "controls")["project_dir"]
            run = init_project_run(project, decision="Saga auto-rollback verification")
            run_dir = Path(run["run_dir"])
            store = RunStore(run_dir)

            bk = PyFluentBackend(dimension=3, processor_count=1, work_dir=run_dir, launcher=lambda **_: mock_sess)
            bk.connect()
            self.addCleanup(bk.disconnect)
            bound = prepare_execution(store, layer='solve', patch={"turbulence_model": "sst-k-omega"},
                                      backend=bk, probe=host_matrix,
                                      session=lambda: dict(mode='solver', dimension=3, cores=1))
            saga = SagaExecutor(store, bk, binding=bound)
            plan = bound.plan
            preview = saga.dry_run(layer="solve", plan=plan)
            res = saga.execute(
                idempotency_key="tx-mismatch-001",
                layer="solve",
                plan=plan,
                preview_sha256=preview["preview_sha256"],
            )
            self.assertEqual(res["status"], "rolled_back", res)
            self.assertIn("readback mismatch", res["error"])
            self.assertEqual(len(mock_sess.settings.file.read), 1)
            self.assertEqual(bk.read_state()["turbulence_model"], "laminar")

    def test_server_round2_security_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_a = Path(tmp) / "run_a"
            run_b = Path(tmp) / "run_b"
            store_a = RunStore(run_a)
            store_a.init_run(decision="Round 2 guard checks")
            store_a.set_session_layer("s-r2", "solve")

            class _FailingReloadBackend(FakeFluentBackend):
                def reload_case_data(self, cas_path: Path, dat_path: Path, *, check) -> dict[str, Any]:
                    check()
                    return {"reloaded": False, "finite_ok": False, "error": "corrupt_file"}

            srv = OmpMcpServer(session_id="s-r2", backend=_FailingReloadBackend())
            # Binding session to run_a blocks silent switch to run_b until disconnected
            self.assertEqual(srv.call_tool("connect", {"run_dir": str(run_a)})["status"], "ok")
            sw = srv.call_tool("connect", {"run_dir": str(run_b)})
            self.assertEqual(sw["error_code"], "session_bound_to_other_run")

            # save_reload failure must NOT report status=ok or write reload receipt
            sr = srv.call_tool("solve_control", {"run_dir": str(run_a), "action": "save_reload"})
            self.assertEqual(sr["status"], "preview")
            result = srv.call_tool("cfd_transaction", dict(run_dir=str(run_a), patch=sr["patch"],
                                   preview_sha256=sr["preview_sha256"], idempotency_key="bad-reload"))
            self.assertEqual(result["status"], "rolled_back")
            self.assertIn("reload_verification_failed", result["error"])
            self.assertFalse(list((run_a / "solve" / "snapshots").glob("*/reload-receipt.json")))
            self.assertFalse(store_a.list_artifacts())
            self.assertFalse((run_a / "solve" / "final" / "reload-receipt.json").exists())

            # recover_tx via MCP rejects unknown tx_id cleanly
            rec = srv.call_tool(
                "recover_tx",
                {"run_dir": str(run_a), "tx_id": "tx-1", "resolution": "mark-aborted", "operator": "alice"},
            )
            self.assertEqual(rec["error_code"], "recover_tx_rejected")

            srv.call_tool("disconnect", {})
            self.assertEqual(srv.call_tool("connect", {"run_dir": str(run_b)})["error_code"], "run_not_found")
            self.assertFalse(run_b.exists())
            RunStore(run_b).init_run(decision="independent second session")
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

            # Two paired checkpoints (older c1, newer c2) with .ckpt.json sidecar metadata
            ckpt_dir = run_dir / "solve" / "checkpoints"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            c1_cas, c1_dat, c1_meta = ckpt_dir / "c1.cas.h5", ckpt_dir / "c1.dat.h5", ckpt_dir / "c1.ckpt.json"
            c2_cas, c2_dat, c2_meta = ckpt_dir / "c2.cas.h5", ckpt_dir / "c2.dat.h5", ckpt_dir / "c2.ckpt.json"
            c1_cas.write_bytes(b"1"); c1_dat.write_bytes(b"1"); c1_meta.write_text("{}", encoding="utf-8")
            c2_cas.write_bytes(b"2"); c2_dat.write_bytes(b"2"); c2_meta.write_text("{}", encoding="utf-8")
            os.utime(c1_cas, (1000, 1000)); os.utime(c1_dat, (1010, 1010)); os.utime(c1_meta, (1010, 1010))
            # Deliberately make c2.cas slightly older than c2.dat to catch file-level splitting bugs
            os.utime(c2_cas, (1005, 1005)); os.utime(c2_dat, (1020, 1020)); os.utime(c2_meta, (1020, 1020))

            # Pending transaction must block cleanup
            store.begin_transaction(idempotency_key="pending-1", layer="solve", preview_sha256="abc", request={})
            with self.assertRaises(CleanupError) as ctx:
                cleanup_run(run_dir, dry_run=False, keep_latest_checkpoints=1)
            self.assertEqual(ctx.exception.code, "run_interrupted")

            # Neither group is a committed segment. Even coherent timestamps are not ownership.
            txs = store.list_transactions()
            store.finalize_transaction(tx_id=str(txs[0]["tx_id"]), status="committed")
            res = cleanup_run(run_dir, dry_run=False, keep_latest_checkpoints=1)
            self.assertTrue(c2_cas.exists() and c2_dat.exists() and c2_meta.exists())
            self.assertTrue(c1_cas.exists() and c1_dat.exists() and c1_meta.exists())
            self.assertEqual(len(res["kept_checkpoints"]), 6)
            self.assertFalse(res["deleted"])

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

    @unittest.skipUnless(importlib.util.find_spec("h5py") is not None, "h5py not installed")
    def test_phase2_apply_order_and_hdf5_finiteness_audit(self) -> None:
        import h5py  # type: ignore[import-not-found]

        order: list[str] = []
        mock_sess = _MockFluentSession()
        orig_set = mock_sess.settings.setup.models.viscous.model.set_state
        orig_iter = mock_sess.settings.solution.run_calculation.iterate

        def tracked_set(val: Any) -> None:
            order.append(f"model:{val}")
            orig_set(val)

        def tracked_iter(*, iter_count: int) -> None:
            order.append(f"iterate:{iter_count}")
            orig_iter(iter_count=iter_count)

        mock_sess.settings.setup.models.viscous.model.set_state = tracked_set  # type: ignore[method-assign]
        mock_sess.settings.solution.run_calculation.iterate = tracked_iter  # type: ignore[method-assign]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bk = PyFluentBackend(dimension=3, work_dir=root, launcher=lambda **_: mock_sess)
            bk.connect()

            # 1. Turbulence model must be applied BEFORE solver iteration
            bk.apply_plan(compile_transaction_plan({}, {"iterations": 5, "turbulence_model": "sst-k-omega"}),
                          lambda: self.assertTrue(bk.connected))
            self.assertEqual(order, ["model:k-omega", "iterate:5"])

            # 2. HDF5 .dat.h5 with finite data passes with hdf5_verified
            cas = root / "ok.cas.h5"
            dat_ok = root / "ok.dat.h5"
            with h5py.File(cas, 'w') as hf:
                mesh = hf.create_group('meshes/1')
                mesh.attrs.update(cellCount=3, dimension=3)
                mesh['nodes/coords/1'] = np.zeros((4, 3))
                mesh['cells/zoneTopology/minId'] = [1]
                mesh['cells/zoneTopology/maxId'] = [3]
                for key in ('Version', 'Solver', 'Origin'):
                    hf['settings/' + key] = [b'fixture']
            with h5py.File(dat_ok, 'w') as hf:
                for key in ('Version', 'Solver', 'Origin'):
                    hf['settings/' + key] = [b'fixture']
                hf['settings/Case File'] = [b'ok.cas.h5']
                for field in ('SV_P', 'SV_U', 'SV_V', 'SV_W'):
                    hf[f'results/1/phase-1/cells/{field}/1'] = [1., 2.5, 3.]
            def revoked():
                raise PermissionError('revoked')

            with self.assertRaisesRegex(PermissionError, 'revoked'):
                bk.reload_case_data(cas, dat_ok, check=revoked)
            self.assertEqual(mock_sess.settings.file.read, [])
            res_ok = bk.reload_case_data(cas, dat_ok, check=lambda: self.assertTrue(bk.connected))
            self.assertTrue(res_ok["reloaded"] and res_ok["finite_ok"])
            self.assertEqual(res_ok["finite_check"], "hdf5_verified")

            # 3. HDF5 .dat.h5 containing NaN MUST fail finite_ok honestly
            with h5py.File(dat_ok, 'r+') as hf:
                hf['results/1/phase-1/cells/SV_U/1'][1] = float('nan')
            res_nan = bk.reload_case_data(cas, dat_ok, check=lambda: self.assertTrue(bk.connected))
            self.assertFalse(res_nan['reloaded'] or res_nan['finite_ok'])
            self.assertIn('SV_U', res_nan['error'])
            self.assertEqual(bk._session.settings.file.read, [str(cas)])

            # 4. Empty case/data file is rejected
            empty_dat = root / "empty.dat.h5"
            empty_dat.write_bytes(b"")
            res_empty = bk.reload_case_data(cas, empty_dat, check=lambda: self.assertTrue(bk.connected))
            self.assertFalse(res_empty["reloaded"] or res_empty["finite_ok"])
            bk.disconnect()

    def test_phase3_disk_checkpoint_extended_patches_and_solver_controls(self) -> None:
        from types import SimpleNamespace

        class _Val:
            def __init__(self, v: Any) -> None:
                self.value = v

            def get_state(self) -> Any:
                return self.value

            def set_state(self, v: Any) -> None:
                self.value = v

            def allowed_values(self):
                return [self.value]

        mock_sess = _MockFluentSession()
        # Extend mock session with energy, k-epsilon, BCs, initialization, interrupt, switch_to_solver
        mock_sess.settings.setup.models.energy = SimpleNamespace(enabled=_Val(False))
        mock_sess.settings.setup.models.viscous.k_epsilon_model = _Val("standard")
        class _Zones(dict):
            def get_object_names(self):
                return list(self)

        mock_sess.settings.setup.boundary_conditions = SimpleNamespace(
            velocity_inlet=_Zones(inlet=SimpleNamespace(momentum=SimpleNamespace(velocity=SimpleNamespace(value=_Val(1.0)),
                            velocity_specification_method=_Val('Magnitude, Normal to Boundary'), reference_frame=_Val('Absolute')))),
            mass_flow_inlet=_Zones(m_in=SimpleNamespace(momentum=SimpleNamespace(mass_flow_rate=SimpleNamespace(value=_Val(0.5))))),
            wall=_Zones(heated_wall=SimpleNamespace(thermal=SimpleNamespace(
                heat_flux=SimpleNamespace(value=_Val(0.0)), thermal_condition=_Val("heat flux")))),
        )
        init_calls: list[str] = []
        interrupt_calls: list[bool] = []
        mock_sess.settings.solution.initialization = SimpleNamespace(
            hybrid_initialize=lambda: init_calls.append("hybrid"),
            standard_initialize=lambda: init_calls.append("standard"),
        )
        mock_sess.settings.solution.run_calculation.interrupt = lambda: interrupt_calls.append(True)
        switched_flag: list[bool] = []
        mock_sess.switch_to_solver = lambda: (switched_flag.append(True) or mock_sess)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Disk-persisted checkpoint survives backend restart (new PyFluentBackend instance)
            bk1 = PyFluentBackend(dimension=3, work_dir=root, launcher=lambda **_: mock_sess)
            bk1.connect()
            ref = bk1.checkpoint("restart-safe")
            self.assertTrue((root / "solve" / "checkpoints" / "restart-safe.ckpt.json").is_file())
            bk1.disconnect()

            bk2 = PyFluentBackend(dimension=3, work_dir=root, launcher=lambda **_: mock_sess)
            bk2.connect()
            def lost_owner():
                raise PermissionError('wrong owner')

            with self.assertRaisesRegex(PermissionError, 'wrong owner'):
                bk2.rollback(ref, check=lost_owner)
            self.assertEqual(mock_sess.settings.file.read, [])
            rb = bk2.rollback(ref, check=lambda: self.assertTrue(bk2.connected))
            self.assertTrue(rb["verified"])
            data = root / 'solve' / 'checkpoints' / 'restart-safe.dat.h5'
            data.write_bytes(b'nonempty but corrupted checkpoint')
            broken = bk2.rollback(ref, check=lambda: self.assertTrue(bk2.connected))
            self.assertFalse(broken['verified'])
            self.assertIn('hash mismatch', broken['error'])

            # 2. Extended physical patches + live readback
            bk2.apply_plan(compile_transaction_plan(
                {},
                {
                    "energy_enabled": True,
                    "turbulence_model": "k-epsilon-realizable",
                    "boundary": "inlet",
                    "velocity_m_s": 4.25,
                    "thermal_boundary": "heated_wall",
                    "heat_flux_w_m2": 1200.0,
                }
            ), lambda: self.assertTrue(bk2.connected))
            obs = bk2.readback(["energy_enabled", "turbulence_model", "velocity_m_s", "heat_flux_w_m2"])
            self.assertEqual(obs["energy_enabled"], True)
            self.assertEqual(obs["turbulence_model"], "k-epsilon-realizable")
            self.assertAlmostEqual(obs["velocity_m_s"], 4.25)
            self.assertAlmostEqual(obs["heat_flux_w_m2"], 1200.0)

            momentum = mock_sess.settings.setup.boundary_conditions.velocity_inlet['inlet'].momentum
            momentum.velocity_specification_method.set_state('Components')
            with self.assertRaisesRegex(ValueError, 'selector'):
                bk2.apply_plan(compile_transaction_plan({}, {'boundary': 'inlet', 'velocity_m_s': 5.}),
                               lambda: self.assertTrue(bk2.connected))
            self.assertEqual(momentum.velocity.value.get_state(), 4.25)
            self.assertIsNone(bk2.readback(['velocity_m_s'])['velocity_m_s'])

            # Missing boundary for velocity_m_s fails closed before mutating Fluent
            with self.assertRaises(ValueError):
                compile_transaction_plan({}, {"velocity_m_s": 5.0})

            # 3. switch_to_solver, initialize, interrupt on PyFluentBackend
            sw = bk2.switch_to_solver()
            self.assertTrue(sw["switched"] and len(switched_flag) == 1)
            self.assertTrue(bk2.initialize("hybrid", check=lambda: self.assertTrue(bk2.connected))["initialized"])
            self.assertTrue(bk2.interrupt()["interrupted"])
            self.assertEqual(init_calls, ["hybrid"])
            self.assertEqual(interrupt_calls, [True])
            bk2.disconnect()

            # 4. End-to-end MCP server wiring: switch_to_solver, solve_control actions, figure_render artifacts
            run_dir = root / "mcp-p3"
            srv = OmpMcpServer(allowed_roots=[root], backend_mode="fake")
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "p3 wiring"})
            store = RunStore(run_dir)
            srv.call_tool("connect", {"run_dir": str(run_dir)})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "mesh"})
            sw_mcp = srv.call_tool("switch_to_solver", {"run_dir": str(run_dir)})
            self.assertEqual(sw_mcp["status"], "ok")
            self.assertTrue(sw_mcp["switched"])

            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            init = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "initialize"})
            self.assertEqual(init["status"], "preview")
            result = srv.call_tool("cfd_transaction", dict(run_dir=str(run_dir), patch=init["patch"],
                                   preview_sha256=init["preview_sha256"], idempotency_key="initialize"))
            self.assertEqual(result["status"], "committed", result)
            self.assertEqual(srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "checkpoint"})["status"], "ok")
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
            fr = srv.call_tool("figure_render", {"run_dir": str(run_dir), "figure_id": "fig_p3"})
            self.assertFalse(fr["image_rendered"])
            roles = {a["role"] for a in store.list_artifacts()}
            self.assertIn("figure_recipe", roles)
            self.assertIn("figure_manifest", roles)

            srv.call_tool('set_workflow_phase', {'run_dir': str(run_dir), 'layer': 'solve'})
            self.assertEqual(srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "interrupt"})["status"], "ok")
            srv.call_tool('set_workflow_phase', {'run_dir': str(run_dir), 'layer': 'deliver'})
            denied = srv.call_tool('figure_render', {'run_dir': str(run_dir), 'figure_id': 'late'})
            self.assertIn(denied['error_code'], ('task_stopped', 'permission_denied'))
            self.assertEqual(roles, {a['role'] for a in store.list_artifacts()})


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
