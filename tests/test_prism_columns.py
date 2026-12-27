"""A global prism count cannot prove continuous wall coverage."""
import unittest

import numpy as np

from omp_platform.meshing.prism_columns import PrismColumns


class TestPrismColumns(unittest.TestCase):
    def fixture(self, *, gap=False, flipped=False, growth=1.25, top=3):
        columns = PrismColumns(["6", "6", "2"])
        base = [1, 2, 3]
        mid = [4, 5, 6]
        end = [7, 8, 9]
        columns.face(3, base[::-1] if flipped else base, 1, 0)
        columns.face(2, mid, 2, 1)
        columns.face(2, end[::-1], 2, top)
        for i in range(3):
            j = (i+1)%3
            columns.face(5, [base[i], base[j], mid[j], mid[i]], 1, 0)
            if not (gap and i == 2):
                columns.face(5, [mid[i], mid[j], end[j], end[i]], 2, 0)
        xyz = np.array([[x, y, z] for z in (0., .1, .1*(1+growth)) for x,y in ((0,0),(1,0),(0,1))])
        return columns, xyz

    def test_projection_uses_facet_normal_and_is_rigid_motion_invariant(self):
        columns, xyz = self.fixture()
        xyz[3:, :2] += .05
        for points in (xyz, xyz[:, (1, 2, 0)] + 2):
            report = columns.measure(points, [.1, .225])
            self.assertEqual(report["coverage"], 1.)
            self.assertEqual(report["traced_prisms"], 2)
            self.assertAlmostEqual(report["first_height_m"]["median"], .1)
            self.assertAlmostEqual(report["total_depth_m"]["max"], .225)
            self.assertAlmostEqual(report["growth"]["min"], 1.25)

    def test_missing_side_reversal_and_wrong_growth(self):
        for options, reason in ((dict(gap=True), "faces"), (dict(flipped=True), "nonpositive"),
                                (dict(growth=1.5), "growth"), (dict(top=0), "coverage")):
            columns, xyz = self.fixture(**options)
            with self.assertRaisesRegex(ValueError, reason):
                columns.measure(xyz, [.1,.225])

    def test_reject_shared_owner_and_early_core(self):
        columns, xyz = self.fixture()
        with self.assertRaisesRegex(ValueError, "coverage"):
            columns.measure(xyz, [.1])
        columns.roots.append(1)
        with self.assertRaisesRegex(ValueError, "broken"):
            columns.measure(xyz, [.1, .225])

    def test_missing_and_collapsed_layer(self):
        columns, xyz = self.fixture()
        for offsets in ([], [0.1, 0.1], [float("nan")], [0.1, None]):
            with self.assertRaisesRegex(ValueError, "depth"):
                columns.measure(xyz, offsets)
        xyz[0] = xyz[1]
        with self.assertRaisesRegex(ValueError, "degenerate"):
            columns.measure(xyz, [.1, .225])
