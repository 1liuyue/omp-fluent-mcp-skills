"""Unit tests for Phase 2B velocity uniformity, flow-angle, and line-sampling operators."""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pyvista as pv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from section_velocity_ops import line_sample_dataset, section_velocity_metrics


class SectionVelocityMetricsTest(unittest.TestCase):
    def test_hand_calculable_unequal_areas_uniformity_and_flow_angle(self):
        # Two coplanar faces on y=5: face 0 area=1 m^2, face 1 area=3 m^2 (total area=4 m^2).
        vertices = [
            [0.0, 5.0, 0.0],
            [1.0, 5.0, 0.0],
            [1.0, 5.0, 1.0],
            [0.0, 5.0, 1.0],
            [4.0, 5.0, 0.0],
            [4.0, 5.0, 1.0],
        ]
        connectivity = [4, 0, 1, 2, 3, 4, 1, 4, 5, 2]
        # Face 0: u=(3, 4, 0) -> u_n=4, u_t=3, speed=5, angle=atan2(3,4)=36.8698976 deg
        # Face 1: u=(0, 8, 0) -> u_n=8, u_t=0, speed=8, angle=0 deg
        velocity = [[3.0, 4.0, 0.0], [0.0, 8.0, 0.0]]
        stats, per_face = section_velocity_metrics(
            vertices,
            connectivity,
            velocity,
            normal=[0.0, 1.0, 0.0],
            planarity_m=1e-7,
            angle_limit_deg=15.0,
        )
        self.assertAlmostEqual(stats["area_m2"], 4.0)
        self.assertEqual(stats["faces"], 2)
        # Area-weighted axial mean = (1*4 + 3*8)/4 = 7.0 m/s
        self.assertAlmostEqual(stats["axial_area_mean_m_s"], 7.0)
        self.assertAlmostEqual(stats["axial_equal_mean_m_s"], 6.0)
        # Area-weighted std of axial = sqrt(0.25*(4-7)^2 + 0.75*(8-7)^2) = sqrt(3)
        self.assertAlmostEqual(stats["axial_area_std_m_s"], math.sqrt(3.0))
        self.assertAlmostEqual(stats["rsd_axial_area_pct"], 100.0 * math.sqrt(3.0) / 7.0)
        # Uniformity index = 1 - (0.25*3 + 0.75*1)/(2*7) = 1 - 1.5/14 = 12.5/14
        self.assertAlmostEqual(stats["uniformity_index_axial"], 1.0 - 1.5 / 14.0)
        expected_angle0 = math.degrees(math.atan2(3.0, 4.0))
        self.assertAlmostEqual(stats["angle_area_mean_deg"], 0.25 * expected_angle0)
        self.assertAlmostEqual(stats["angle_max_valid_deg"], expected_angle0)
        self.assertAlmostEqual(stats["angle_above_limit_area_fraction"], 0.25)
        self.assertEqual(stats["backflow_area_fraction"], 0.0)
        np.testing.assert_allclose(per_face["areas_m2"], [1.0, 3.0])

    def test_near_zero_axial_and_backflow_guard(self):
        vertices = [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [2.0, 0.0, 0.0],
            [2.0, 1.0, 0.0],
        ]
        connectivity = [4, 0, 1, 2, 3, 4, 1, 4, 5, 2]
        # Equal areas with opposite axial velocities (+2 and -2) -> axial_area_mean = 0 -> near-zero guard
        velocity = [[0.0, 0.0, 2.0], [0.0, 0.0, -2.0]]
        stats, _ = section_velocity_metrics(vertices, connectivity, velocity, normal=[0.0, 0.0, 1.0])
        self.assertAlmostEqual(stats["axial_area_mean_m_s"], 0.0)
        self.assertIsNone(stats["rsd_axial_area_pct"])
        self.assertIsNone(stats["uniformity_index_axial"])
        self.assertTrue(stats["axial_near_zero_reason"])
        self.assertAlmostEqual(stats["backflow_area_fraction"], 0.5)
        self.assertAlmostEqual(stats["angle_area_mean_deg"], 90.0)

    def test_rejects_non_planar_and_non_finite(self):
        vertices = [[0, 0, 0], [1, 0, 0], [1, 1, 0.2], [0, 1, 0]]
        connectivity = [4, 0, 1, 2, 3]
        with self.assertRaisesRegex(ValueError, "not planar"):
            section_velocity_metrics(vertices, connectivity, [[0, 0, 1]], normal=[0, 0, 1], planarity_m=1e-4)
        with self.assertRaisesRegex(ValueError, "finite"):
            section_velocity_metrics([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], connectivity, [[0, float("nan"), 1]])


class LineSampleDatasetTest(unittest.TestCase):
    def test_linear_field_and_out_of_domain_nan_mask(self):
        # Uniform structured box [0, 4] x [0, 2] x [0, 2] converted to UnstructuredGrid
        grid = pv.ImageData(dimensions=(5, 3, 3), spacing=(1.0, 1.0, 1.0)).cast_to_unstructured_grid()
        pts = grid.points
        # Linear point scalar SV_P = 10*x + 5, uniform tilted velocity (3, 4, 0)
        grid.point_data["SV_P"] = 10.0 * pts[:, 0] + 5.0
        grid.point_data["SV_U"] = np.full(grid.n_points, 3.0)
        grid.point_data["SV_V"] = np.full(grid.n_points, 4.0)
        grid.point_data["SV_W"] = np.zeros(grid.n_points)

        # Sample from x=-1 (outside) to x=5 (outside) at y=1, z=1 with 7 points: x = -1,0,1,2,3,4,5
        summary, rows = line_sample_dataset(
            grid,
            [-1.0, 1.0, 1.0],
            [5.0, 1.0, 1.0],
            7,
            fields=("SV_P", "SV_U", "SV_V", "SV_W"),
            normal=[0.0, 1.0, 0.0],
        )
        self.assertEqual(summary["n_points"], 7)
        self.assertEqual(summary["valid_points"], 5)
        self.assertEqual(summary["out_of_domain_points"], 2)
        self.assertFalse(rows[0]["valid"])
        self.assertIsNone(rows[0]["SV_P"])
        self.assertIsNone(rows[-1]["SV_P"])
        for idx, x_val in zip(range(1, 6), [0.0, 1.0, 2.0, 3.0, 4.0]):
            self.assertTrue(rows[idx]["valid"])
            self.assertAlmostEqual(rows[idx]["SV_P"], 10.0 * x_val + 5.0, places=5)
            self.assertAlmostEqual(rows[idx]["speed_m_s"], 5.0, places=5)
            self.assertAlmostEqual(rows[idx]["axial_m_s"], 4.0, places=5)
            self.assertAlmostEqual(rows[idx]["flow_angle_deg"], math.degrees(math.atan2(3.0, 4.0)), places=4)

    def test_invalid_inputs_rejected(self):
        grid = pv.ImageData(dimensions=(2, 2, 2)).cast_to_unstructured_grid()
        grid.point_data["SV_P"] = np.ones(grid.n_points)
        with self.assertRaisesRegex(ValueError, "distinct"):
            line_sample_dataset(grid, [0, 0, 0], [0, 0, 0], 5, fields=("SV_P",))
        with self.assertRaisesRegex(ValueError, "n_points"):
            line_sample_dataset(grid, [0, 0, 0], [1, 0, 0], 1, fields=("SV_P",))
        with self.assertRaisesRegex(ValueError, "not found"):
            line_sample_dataset(grid, [0, 0, 0], [1, 0, 0], 3, fields=("NO_SUCH_FIELD",))


if __name__ == "__main__":
    unittest.main()
