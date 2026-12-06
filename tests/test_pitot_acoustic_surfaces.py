"""Contract tests for the geometric surface generator."""
from __future__ import annotations

import csv
import math
import tempfile
import unittest
from pathlib import Path

from scripts.pitot_acoustic_surfaces import (
    azimuth_of_max,
    chord,
    equal_area_radii,
    pitot_points,
    rakes,
)


class GeometryContractTests(unittest.TestCase):
    def test_equal_area_radii_are_band_midpoints_and_in_bounds(self):
        self.assertEqual(len(equal_area_radii(8)), 4)
        self.assertAlmostEqual(equal_area_radii(8)[0], math.sqrt(1 / 8))
        self.assertAlmostEqual(equal_area_radii(8)[-1], math.sqrt(7 / 8))
        self.assertEqual(equal_area_radii(4), [0.5, math.sqrt(3 / 4)])

    def test_main_and_secondary_points_stay_on_the_declared_diameters(self):
        rows = pitot_points(3.9, 40.0, 228.944)
        self.assertEqual(len(rows), 24)
        for row in rows:
            rho = float(row["rho"])
            x, z = float(row["x0"]), float(row["z0"])
            self.assertAlmostEqual(math.hypot(x, z), rho * 3.9, places=3)
            self.assertAlmostEqual(float(row["y0"]), 40.0)
            self.assertLessEqual(rho, 1.0)
        self.assertEqual([r["name"] for r in rows if r["name"].startswith("m")], [f"m{i:02d}" for i in range(1, 9)])
        self.assertEqual([r["name"] for r in rows if r["name"].startswith("c")], [f"c{i:02d}" for i in range(1, 9)])

    def test_chord_geometry_matches_the_declared_inclination_and_offset(self):
        p0, p1, length = chord(3.9, 40.0, 0.0, 0.0)
        self.assertEqual(p0, [3.9, 36.1, 0.0])
        self.assertEqual(p1, [-3.9, 43.9, 0.0])
        self.assertAlmostEqual(length, 2 * math.sqrt(2) * 3.9)
        p0, p1, length = chord(3.9, 40.0, 0.0, 1.95)
        self.assertAlmostEqual(length, 9.553010, places=5)
        self.assertAlmostEqual(p0[2], 1.95)
        self.assertAlmostEqual(p0[0], math.sqrt(3.9**2 - 1.95**2))

    def test_rake_families_have_offsets_and_length_metadata(self):
        rows = rakes(3.9, 40.0, 228.944)
        self.assertEqual(len(rows), 28)
        self.assertEqual(len({row["name"] for row in rows}), 28)
        for row in rows:
            offset = float(row["offset_m"])
            expected = math.sqrt(3.9**2 - offset**2)
            self.assertAlmostEqual(float(row["chord_half_length_m"]), expected, places=5)
            self.assertAlmostEqual(float(row["length_m"]), 2 * math.sqrt(2) * expected, places=5)
            self.assertEqual(row["inclination_deg"], "45.000")

    def test_rake_offsets_scale_with_custom_bore_radius(self):
        rows = rakes(2.0, 10.0, 0.0)
        by_name = {row["name"]: float(row["offset_m"]) for row in rows}
        self.assertAlmostEqual(by_name["u1_d_000_a"], 1.0, places=6)
        self.assertAlmostEqual(by_name["u1_q_000_1"], 2.0 * math.sin(math.radians(18.0)), places=5)
        self.assertAlmostEqual(by_name["u1_q_000_3"], 2.0 * math.sin(math.radians(54.0)), places=5)

    def test_peak_derivation_filters_outside_nodes_and_reports_a_robust_azimuth(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plane.csv"
            path.write_text(
                "x_m,y_m,z_m,uy_m_s\n"
                "100,40,0,100\n"
                "1,40,1,10\n"
                "-1,40,-2,20\n"
                "-2,40,-1,19\n"
                "0,40,0,1\n",
                encoding="utf-8",
            )
            result = azimuth_of_max(path, radius=3.9)
        self.assertEqual(result["samples_inside_bore"], 4)
        self.assertEqual(result["max_uy_m_s"], 20.0)
        self.assertEqual(result["max_at_m"], [-1.0, -2.0])
        self.assertAlmostEqual(result["main_azimuth_deg"], math.degrees(math.atan2(-2, -1)) % 360, places=2)
        self.assertIn("top_1_percent_azimuth_deg", result)


if __name__ == "__main__":
    unittest.main()
