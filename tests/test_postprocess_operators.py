from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from cff_pressure_geometry import analytic_checks
from comparison_error import comparison_error
from section_pressure import section_pressure


class ComparisonErrorTest(unittest.TestCase):
    def test_zero_near_zero_and_normal_reference(self):
        for reference in (0.0, -0.0005, 0.001):
            result = comparison_error(reference + 0.002, reference, 'Pa', 0.001)
            self.assertAlmostEqual(result['absolute_error'], 0.002)
            self.assertEqual(result['absolute_error_units'], 'Pa')
            self.assertIsNone(result['relative_error'])
            self.assertTrue(result['relative_error_reason'])
        result = comparison_error(-10, -8, 'Pa', 0.001)
        self.assertEqual(result['absolute_error'], 2)
        self.assertEqual(result['relative_error'], 0.25)
        self.assertIsNone(result['relative_error_reason'])


class SectionPressureTest(unittest.TestCase):
    def test_unequal_areas_and_opposite_winding(self):
        # Coplanar 1x1 and 3x1 faces, pressures 1 and 9 Pa; 28/4 = 7 Pa.
        vertices = [[0, 0, 3], [1, 0, 3], [1, 1, 3], [0, 1, 3], [4, 0, 3], [4, 1, 3]]
        faces = [4, 0, 1, 2, 3, 4, 1, 2, 5, 4]
        result, radii, areas = section_pressure(vertices, faces, [1, 9], planarity_m=1e-7)
        self.assertEqual(result['value_pa'], 7)
        self.assertEqual(result['area_m2'], 4)
        self.assertEqual(result['normal_axis'], 'z')
        np.testing.assert_allclose(radii, [1.5, 0.5])
        np.testing.assert_allclose(areas, [1, 3])
        with self.assertRaisesRegex(ValueError, 'more geometric faces'):
            section_pressure(vertices, faces, [1], planarity_m=1e-7)
        with self.assertRaisesRegex(ValueError, 'finite'):
            section_pressure(vertices, faces, [1, float('nan')], planarity_m=1e-7)


class PressureGeometryTest(unittest.TestCase):
    def test_linear_slice_and_in_range_and_empty_isosurfaces(self):
        result = analytic_checks()
        self.assertTrue(result['slice']['ok'], result['slice'])
        self.assertTrue(result['isosurface']['ok'], result['isosurface'])


if __name__ == '__main__':
    unittest.main()
