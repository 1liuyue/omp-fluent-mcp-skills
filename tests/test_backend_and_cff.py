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

            cas, dat = bk.save_case_data(work_dir / "solve" / "final")
            self.assertTrue(cas.is_file() and dat.is_file())
            rl = bk.reload_case_data(cas, dat)
            self.assertTrue(rl["reloaded"] and rl["finite_ok"])

            disc = bk.disconnect()
            self.assertFalse(disc["connected"])
            self.assertTrue(mock_sess.exited)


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


if __name__ == "__main__":
    unittest.main()
