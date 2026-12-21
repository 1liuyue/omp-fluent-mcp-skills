"""Round-6 hardening regression tests for streaming .trn NaN/Inf detection, CFF NaN centroids, recovery validation, and config typing."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

import numpy as np

from omp_fluent_mcp.config import load_config, merge_update_config
from omp_platform.post.cff_reader import reconstruct_cff_cell_centroids
from omp_platform.post.trn_parser import parse_fluent_trn
from omp_platform.recovery.state_machine import RecoveryConfig, RecoveryStateMachine

_HAS_H5PY = importlib.util.find_spec("h5py") is not None


class TestRound6Hardening(unittest.TestCase):
    def test_trn_parser_flags_nan_and_inf_residual_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "diverged_silent.trn"
            trn.write_text(
                "  iter  continuity  x-velocity  y-velocity  time/iter\n"
                "   100  1.2000e-04  2.5000e-05  3.1000e-05  0:00:01  10\n"
                "   101         nan  2.6000e-05  3.2000e-05  0:00:01   9\n"
                "   102  1.3000e-04         inf  3.3000e-05  0:00:01   8\n"
                "   103   -nan(ind)  2.7000e-05  3.4000e-05  0:00:01   7\n"
                "   104  1.4000e-04    1.#QNAN0  3.5000e-05  0:00:01   6\n"
                "    10 inf non_numeric_log_note\n",
                encoding="utf-8",
            )
            res = parse_fluent_trn(trn)
            self.assertEqual(res["residual_row_count"], 1)
            self.assertEqual(res["continuity_diagnostic"]["status"], "diverged")
            self.assertEqual(
                res["divergence_flags"],
                [
                    "non_finite_residual_row:iter=101:continuity=nan",
                    "non_finite_residual_row:iter=102:x-velocity=inf",
                    "non_finite_residual_row:iter=103:continuity=-nan(ind)",
                    "non_finite_residual_row:iter=104:x-velocity=1.#QNAN0",
                ],
            )

    @unittest.skipUnless(_HAS_H5PY, "h5py not installed")
    def test_cff_centroids_orphan_cell_is_nan_and_bounds_checked(self) -> None:
        import h5py  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            cas = Path(tmp) / "orphan.cas.h5"
            with h5py.File(cas, "w") as hf:
                coords = np.array(
                    [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
                    dtype=np.float64,
                )
                hf.create_dataset("meshes/1/nodes/coords/1", data=coords)
                # 4 boundary faces forming a unit square for cell 1
                hf.create_dataset("meshes/1/faces/c0/1", data=np.array([1, 1, 1, 1], dtype=np.int64))
                hf.create_dataset("meshes/1/faces/nodes/1/nnodes", data=np.array([2, 2, 2, 2], dtype=np.int64))
                hf.create_dataset(
                    "meshes/1/faces/nodes/1/nodes",
                    data=np.array([1, 2, 2, 3, 3, 4, 4, 1], dtype=np.int64),
                )

            centroids = reconstruct_cff_cell_centroids(cas, n_cells=2)
            self.assertEqual(centroids.shape, (2, 2))
            np.testing.assert_allclose(centroids[0], [0.5, 0.5])
            self.assertTrue(np.isnan(centroids[1]).all())

            # Out-of-bounds c1 minId must fail closed
            bad_cas = Path(tmp) / "bad_c1.cas.h5"
            with h5py.File(bad_cas, "w") as hf:
                hf.create_dataset(
                    "meshes/1/nodes/coords/1",
                    data=np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64),
                )
                hf.create_dataset("meshes/1/faces/c0/1", data=np.array([1, 1], dtype=np.int64))
                c1_ds = hf.create_dataset("meshes/1/faces/c1/1", data=np.array([2, 2], dtype=np.int64))
                c1_ds.attrs["minId"] = 3  # start=2, end=4 > n_faces=2
                hf.create_dataset("meshes/1/faces/nodes/1/nnodes", data=np.array([2, 2], dtype=np.int64))
                hf.create_dataset("meshes/1/faces/nodes/1/nodes", data=np.array([1, 2, 2, 3], dtype=np.int64))

            with self.assertRaises(ValueError):
                reconstruct_cff_cell_centroids(bad_cas)

    def test_recovery_state_machine_rejects_corrupted_from_dict(self) -> None:
        with self.assertRaises(ValueError):
            RecoveryConfig(max_attempts=0)
        with self.assertRaises(ValueError):
            RecoveryConfig(worsening_factor=1.0)
        with self.assertRaises(ValueError):
            RecoveryStateMachine.from_dict({"best_residual": float("nan")})
        with self.assertRaises(ValueError):
            RecoveryStateMachine.from_dict({"best_residual": -0.1})
        with self.assertRaises(ValueError):
            RecoveryStateMachine.from_dict({"attempts": -1})
        with self.assertRaises(ValueError):
            RecoveryStateMachine.from_dict({"attempts": True})
        with self.assertRaises(ValueError):
            RecoveryStateMachine.from_dict({"config": {"worsening_factor": float("inf")}})
        with self.assertRaises(ValueError):
            RecoveryStateMachine.from_dict({"halted": "false"})

        sm = RecoveryStateMachine()
        sm.evaluate(symptom="slow_convergence", current_residual=1e-2, proposed_changes={"urf_p": 0.2})
        restored = RecoveryStateMachine.from_dict(sm.to_dict())
        self.assertEqual(restored.attempts, 1)
        self.assertEqual(restored.best_residual, 1e-2)

    def test_config_load_validates_types_and_toml_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_type = root / "bad_type.toml"
            bad_type.write_text("schema_version = 1\nansys_root = 2025\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad_type)

            bad_schema = root / "bad_schema.toml"
            bad_schema.write_text("schema_version = true\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad_schema)

            bad_toml = root / "bad_syntax.toml"
            bad_toml.write_text("schema_version = [unclosed\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad_toml)

            valid_cfg = root / "config.toml"
            with self.assertRaises(ValueError):
                merge_update_config(config_path=valid_cfg, updates={"ansys_root": 123})  # type: ignore[dict-item]
            res = merge_update_config(config_path=valid_cfg, updates={"workspace_root": str(root)})
            self.assertEqual(res["changed_fields"], ["workspace_root"])
            loaded = load_config(valid_cfg)
            self.assertEqual(loaded.workspace_root, str(root))
            self.assertEqual(list(root.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
