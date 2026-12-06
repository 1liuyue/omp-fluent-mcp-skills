from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from cff_velocity_streamlines import GEOMETRIC_CAP, _geometric_prefix, analytic_checks, line_geometry, velocity_contract


def _contract_document() -> dict:
    return {
        "run_id": "velocity-contract-test",
        "inputs": [
            {"role": "case", "path": "stack.cas.h5", "sha256": "a" * 64},
            {"role": "data", "path": "stack.dat.h5", "sha256": "b" * 64},
        ],
        "velocity_contract": {
            "scope": {
                "zone_id": 68,
                "zone_name": "stack",
                "cell_id_first": 1,
                "cell_id_last": 1790755,
                "set_id": 1,
                "phase": "phase-1",
                "velocity_units": "m/s",
                "length_units": "m",
            },
            "streamline": {
                "seeds_m": [
                    [0, 30, 0],
                    [1.5, 30, 0],
                    [-1.5, 30, 0],
                    [0, 30, 1.5],
                    [0, 30, -1.5],
                ],
                "direction": "forward",
                "integrator_type": 45,
                "max_length_m": 45.0,
                "initial_step_m": 0.10,
                "min_step_m": 0.025,
                "max_step_m": 0.25,
                "max_steps": 4000,
                "max_error": 1e-6,
                "terminal_speed_m_s": 1e-3,
                "seed_atol_m": 5e-5,
                "min_tangent_cos": 0.98,
                "node_atol_m_s": 2e-6,
                "node_rtol": 2e-7,
            },
        },
    }


class VelocityContractTest(unittest.TestCase):
    def test_frozen_contract_parses_and_derives_cell_count(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "run.json").write_text(json.dumps(_contract_document()), encoding="utf-8")
            contract = velocity_contract(run)
        self.assertEqual(contract["expected_cell_count"], 1790755)
        self.assertEqual(contract["scope"]["zone_id"], 68)
        self.assertEqual(len(contract["seeds_m"]), 5)
        self.assertEqual([row[1] for row in contract["seeds_m"]], [30.0] * 5)
        self.assertEqual(contract["node_check_count"], 16)

    def test_contract_rejects_direction_and_seed_drift(self):
        document = _contract_document()
        document["velocity_contract"]["streamline"]["direction"] = "backward"
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "forward"):
                velocity_contract(run)

        document = _contract_document()
        document["velocity_contract"]["streamline"]["seeds_m"][0][1] = 30.001
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "seeds"):
                velocity_contract(run)


class LineGeometryTest(unittest.TestCase):
    def test_segments_share_points_and_keep_node_values(self):
        points = np.arange(15, dtype=float).reshape(5, 3)
        values = np.array([10.0, 11.0, 12.0, 20.0, 21.0])
        vertices, connectivity, scalars = line_geometry([[0, 1, 2], [3, 4]], points, values)
        self.assertEqual(connectivity.tolist(), [[2, 0, 1], [2, 1, 2], [2, 3, 4]])
        self.assertEqual(scalars.tolist(), [10.0, 11.0, 12.0, 20.0, 21.0])
        np.testing.assert_allclose(vertices, points)

    def test_geometric_cap_keeps_raw_termination_and_interpolates_final_segment(self):
        import pyvista as pv

        raw = pv.PolyData(np.array([[0., 0., 0.], [2., 0., 0.], [2., 2., 0.]]), lines=[3, 0, 1, 2])
        raw.point_data["v"] = [[1., 0., 0.], [1., 0., 0.], [3., 0., 0.]]
        raw.point_data["IntegrationTime"] = [0., 1., 5.]
        raw.cell_data["SeedIds"] = [0]
        raw.cell_data["ReasonForTermination"] = [3]
        prefix, receipt = _geometric_prefix(raw, 3, "v")
        np.testing.assert_allclose(prefix.points[-1], [2., 1., 0.])
        np.testing.assert_allclose(prefix.point_data["v"][-1], [2., 0., 0.])
        self.assertEqual(prefix.point_data["IntegrationTime"][-1], 3.)
        self.assertEqual(prefix.cell_data["ReasonForTermination"][0], GEOMETRIC_CAP)
        self.assertEqual(receipt[0]["raw_reason_code"], 3)
        self.assertEqual(receipt[0]["raw_exported_length_m"], 4.)
        short, receipt = _geometric_prefix(raw, 5, "v")
        self.assertFalse(receipt[0]["reached_geometric_cap"])
        self.assertEqual(short.cell_data["ReasonForTermination"][0], 3)


class AnalyticStreamlineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checks = analytic_checks()

    def test_top_level_qualified_and_declared_shape(self):
        self.assertTrue(self.checks["qualified"], self.checks)
        self.assertEqual(
            self.checks["shape"],
            "dict with qualified, shape, tolerance, cell_to_point, forward, backward, outside",
        )

    def test_cell_to_point_counts_and_mean_are_recomputable(self):
        cell_to_point = self.checks["cell_to_point"]
        self.assertTrue(cell_to_point["ok"], cell_to_point)
        self.assertEqual(cell_to_point["incident_cell_counts"], [1, 2, 1])
        np.testing.assert_allclose(
            np.asarray(cell_to_point["explicit_means_m_s"])[:, 0], [0.5, 1.0, 1.5], atol=1e-6
        )
        self.assertLessEqual(cell_to_point["max_abs_error_m_s"], self.checks["tolerance"])

    def test_uniform_forward_and_backward_directions(self):
        forward = self.checks["forward"]
        backward = self.checks["backward"]
        self.assertTrue(forward["ok"], forward)
        self.assertTrue(backward["ok"], backward)
        self.assertGreater(forward["end_x_m"], 0)
        self.assertLess(backward["end_x_m"], 0)
        self.assertLessEqual(abs(forward["end_x_m"] - 4.0), 0.25)
        self.assertLessEqual(abs(backward["end_x_m"] + 4.0), 0.25)
        self.assertLessEqual(abs(forward["integration_time_s"] - 2.0), 0.2)
        self.assertLessEqual(abs(backward["integration_time_s"] - 2.0), 0.2)
        self.assertEqual(forward["vtk_rk45_enum"], 2)

    def test_outside_seed_is_not_reported_as_success(self):
        outside = self.checks["outside"]
        self.assertTrue(outside["ok"], outside)
        self.assertFalse(outside["qualified"])


if __name__ == "__main__":
    unittest.main()
