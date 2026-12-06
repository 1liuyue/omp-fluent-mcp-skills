"""Unit tests for the offline native face-neighbour velocity-gradient worker."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pyvista as pv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from cff_velocity_gradient import (  # noqa: E402
    CELL_ARRAY,
    DEFAULT_VELOCITY_CONTRACT,
    analytic_checks,
    curl_from_tensor,
    fit_tensor,
    q_from_tensor,
    scene_record,
    slice_source_cells,
    write_field_npz,
)


class AnalyticCapabilityTest(unittest.TestCase):
    def test_all_three_verdicts_are_qualified(self) -> None:
        result = analytic_checks()
        self.assertTrue(result["qualified"], result)
        self.assertTrue(result["vorticity_qualified"])
        self.assertTrue(result["q_qualified"])
        # Must be reproducible JSON with no NaN/Inf.
        record = json.loads(json.dumps(result, allow_nan=False))
        self.assertEqual(record["max_errors"], result["max_errors"])

    def test_rotation_strain_uniform_discrimination(self) -> None:
        cases = analytic_checks()["cases"]
        rotation = cases["rigid_rotation"]
        strain = cases["pure_strain"]
        uniform = cases["uniform_flow"]
        omega = analytic_checks()["omega_rad_s"]
        self.assertAlmostEqual(omega, 2.0)
        self.assertTrue(rotation["ok"])
        self.assertTrue(strain["ok"])
        self.assertTrue(uniform["ok"])
        # Rigid rotation: curl = 2*Omega = 4 about +z, Q = +0.5|curl|^2/2 = 4.
        self.assertAlmostEqual(rotation["analytics"]["curl_s_1"][2], 2.0 * omega)
        self.assertAlmostEqual(rotation["analytics"]["Q_s_2"], 4.0)
        # Pure strain: Q < 0; uniform flow: curl = Q = 0.
        self.assertLess(strain["analytics"]["Q_s_2"], 0.0)
        self.assertEqual(uniform["analytics"]["curl_s_1"], [0.0, 0.0, 0.0])
        self.assertEqual(uniform["analytics"]["Q_s_2"], 0.0)

    def test_one_sided_is_reported_but_not_released(self) -> None:
        side = analytic_checks()["one_sided_boundary"]
        self.assertTrue(side["ok"])
        self.assertFalse(side["released"])


class TensorCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cap = DEFAULT_VELOCITY_CONTRACT["gradient"]["stencil_condition_max"]

    def test_tensor_convention_and_q_identity(self) -> None:
        # u = (-2y, 2x, 0): G[i,j] = du_i/dx_j, curl = (0,0,4), Q = -tr(G@G)/2 = 4.
        G = np.array([[0.0, -2.0, 0.0], [2.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        np.testing.assert_allclose(curl_from_tensor(G), [0.0, 0.0, 4.0], atol=1e-12)
        self.assertAlmostEqual(q_from_tensor(G), 4.0)
        # Compressible strain: tr(G) != 0 but Q must still be -tr(G@G)/2.
        S = np.diag([1.0, -1.0, 0.0])
        self.assertAlmostEqual(q_from_tensor(S), -1.0)
        self.assertAlmostEqual(q_from_tensor(S), -0.5 * np.trace(S @ S))

    def test_rejections_never_manufacture_zeros(self) -> None:
        collinear = fit_tensor([[1, 0, 0], [2, 0, 0], [3, 0, 0]], np.zeros((3, 3)), self.cap)
        self.assertEqual(collinear["reason"], "rank_deficient")
        self.assertIsNone(collinear["G_lstsq"])
        ill = fit_tensor([[1, 0, 0], [1, 1e-4, 0], [1, 0, 1e-4]], np.zeros((3, 3)), self.cap)
        self.assertEqual(ill["reason"], "ill_conditioned")
        self.assertIsNone(ill["G_lstsq"])
        few = fit_tensor([[1, 0, 0], [0, 1, 0]], np.zeros((2, 3)), self.cap)
        self.assertEqual(few["reason"], "insufficient_neighbors")

    def test_independent_svd_crosscheck_matches_lstsq(self) -> None:
        offsets = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]], dtype=float)
        G_true = np.array([[0.5, -2.0, 0.1], [2.0, -0.5, 0.3], [0.0, 0.2, 0.7]])
        differences = offsets @ G_true.T
        fit = fit_tensor(offsets, differences, self.cap)
        self.assertIsNotNone(fit["G_lstsq"])
        np.testing.assert_allclose(fit["G_lstsq"], G_true, atol=1e-12)
        np.testing.assert_allclose(fit["G_lstsq"], fit["G_svd"], atol=1e-8)


class SliceAndPackagingTest(unittest.TestCase):
    def test_cut_carries_source_cell_ids_and_cleans_up_temporary_array(self) -> None:
        grid = pv.ImageData(dimensions=(4, 4, 4), spacing=(1, 1, 1)).cast_to_unstructured_grid()
        grid.cell_data["SV_U"] = np.arange(grid.n_cells, dtype=float)
        before = set(grid.cell_data.keys())
        contract = {**DEFAULT_VELOCITY_CONTRACT["gradient"], "origin_m": [0.0, 1.5, 0.0]}
        cut, source = slice_source_cells(grid, contract)
        self.assertEqual(set(grid.cell_data.keys()), before)
        self.assertNotIn(CELL_ARRAY, grid.cell_data)
        self.assertEqual(len(source), cut.n_cells)
        self.assertTrue(np.all((source >= 0) & (source < grid.n_cells)))
        self.assertGreater(cut.n_cells, 0)
        self.assertLessEqual(float(np.abs(cut.points[:, 1] - 1.5).max()), 1e-9)

    def test_npz_omits_non_finite_polygons_and_keeps_vtk_connectivity(self) -> None:
        grid = pv.ImageData(dimensions=(4, 4, 4), spacing=(1, 1, 1)).cast_to_unstructured_grid()
        cut, _ = slice_source_cells(grid, {**DEFAULT_VELOCITY_CONTRACT["gradient"], "origin_m": [0.0, 1.5, 0.0]})
        values = np.arange(cut.n_cells, dtype=float)
        values[1] = np.nan
        values[3] = np.inf
        expected = np.flatnonzero(np.isfinite(values))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "field.npz"
            write_field_npz(path, cut, values)
            with np.load(path) as handle:
                self.assertEqual(set(handle.files), {"vertices", "connectivity", "values"})
                self.assertEqual(len(handle["values"]), len(expected))
                np.testing.assert_allclose(handle["values"], values[expected])
                conn = handle["connectivity"]
                counts = []
                pos = 0
                while pos < len(conn):
                    n = int(conn[pos])
                    counts.append(n)
                    pos += 1 + n
                self.assertEqual(len(counts), len(expected))
                self.assertTrue(all(n >= 3 for n in counts))
                self.assertEqual(handle["vertices"].shape[1], 3)

    def test_scene_records_have_independent_ranges_and_no_clipping(self) -> None:
        vort = np.array([0.0, 2.0, np.nan, 1.0])
        q = np.array([-4.0, 9.0, 3.0])
        a = scene_record(name="v", surface="s:v", field="vorticity_magnitude", units="1/s",
                         bar_title="vort [1/s]", view="isometric", time_or_set=1, values=vort)
        b = scene_record(name="q", surface="s:q", field="Q", units="1/s^2",
                         bar_title="Q [1/s^2]", view="isometric", time_or_set=1, values=q,
                         display={"symmetric": True, "q_sign": True})
        self.assertEqual(a["range"], [0.0, 2.0])
        self.assertEqual(b["range"], [-9.0, 9.0])
        self.assertEqual([b["surfaces"][0]["min"], b["surfaces"][0]["max"]], [-4.0, 9.0])
        self.assertEqual(a["scene"]["time_or_set"], "1")
        self.assertEqual(a["scene"]["units"], "1/s")
        self.assertEqual(b["scene"]["display"]["q_sign"], True)
        self.assertEqual(a["surfaces"][0]["npz"], "vorticity_magnitude.npz")
        self.assertEqual(b["surfaces"][0]["npz"], "Q.npz")
        self.assertEqual(a["surfaces"][0]["finite"], 3)
        record = json.loads(json.dumps({"scenes": [a, b]}, allow_nan=False))
        self.assertEqual(len(record["scenes"]), 2)


if __name__ == "__main__":
    unittest.main()
