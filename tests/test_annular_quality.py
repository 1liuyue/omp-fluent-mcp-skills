"""Small geometric regressions for protected core moves, without a CAD backend."""
import unittest

import numpy as np

from omp_platform.meshing.tetra_quality import improve_annular_core


class Core:
    """In-memory linear cells with one planar cap and a fixed rim."""

    def __init__(self, points, cells, faces, interior=()):
        self.mesh = self
        self.points = np.array(points, dtype=float)
        self.cells = np.array(cells)
        self.faces = np.array(faces)
        self.interior = np.array(interior, dtype=int)

    def getNodes(self, *entity, includeBoundary=False, **kwargs):
        ids = np.arange(len(self.points))
        if entity:
            ids = np.unique(self.faces) if includeBoundary else self.interior
        return ids, self.points[ids].flatten(), None

    def getElementsByType(self, kind, *entity):
        elements = {2: self.faces, 4: self.cells}.get(kind, np.empty(0, dtype=int))
        return None, elements.flatten()

    def setNode(self, node, point, params):
        self.points[node] = point

    def scores(self):
        # Compute circumradii independently using the cross-product formula.
        p = self.points[self.cells]
        edge = p[:, 1:] - p[:, :1]
        det = np.linalg.det(edge)
        cross = np.cross(edge[:, [1, 2, 0]], edge[:, [2, 0, 1]])
        radius = np.linalg.norm((cross * (edge**2).sum(2)[:, :, None]).sum(1), axis=1) / (2*det)
        return det * 3*np.sqrt(3) / (16*radius**3)

    def face_scores(self):
        p = self.points[self.faces]
        double_area = np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0])[:, 2]
        return 2*np.sqrt(3)*double_area / ((p-np.roll(p, 1, axis=1))**2).sum((1, 2))


class AnnularQuality(unittest.TestCase):
    def test_one_move_can_resolve_a_flat_tet_without_harming_its_neighbour(self):
        h = np.sqrt(3)/2
        core = Core([(0, 0, 0), (1, 0, 0), (.5, h, 0), (.5, h/3, .1),
                     (0, 0, -1), (1, 0, -1), (.5, h, -1)],
                    [[0, 1, 2, 3], [4, 5, 6, 0]], [[4, 5, 6]])
        before = core.points.copy()
        self.assertLess(core.scores()[0], .16)
        report = improve_annular_core(core, {1: [0., 0., 1.]}, {'caps': [1]}, max_moves=1)
        self.assertEqual(report['moves'], 1)
        self.assertEqual(np.count_nonzero(np.any(core.points != before, axis=1)), 1)
        self.assertGreaterEqual(core.scores().min(), .16)
        np.testing.assert_array_equal(core.points[4:], before[4:])

    def test_cap_slide_preserves_rim_orientation_shape_and_plane(self):
        faces = [[i, (i+1) % 4, 4] for i in range(4)]
        core = Core([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0), (.87, 0, 0), (0, 0, 1)],
                    [[*face, 5] for face in faces], faces, [4])
        before = core.points.copy()
        quality = core.face_scores()
        floor = np.minimum(quality, .9*np.quantile(quality, .01, method='higher'))
        scores = core.scores()
        improve_annular_core(core, {1: [0., 0., 1.]}, {'caps': [1]}, max_moves=1)
        np.testing.assert_array_equal(core.points[:4], before[:4])
        self.assertEqual(core.points[4, 2], 0.)
        self.assertFalse(np.array_equal(core.points[4], before[4]))
        self.assertTrue(np.all(core.face_scores() >= floor-1.e-12))
        self.assertGreater(core.scores().min(), scores.min())
        self.assertGreaterEqual(np.median(core.scores()), np.median(scores)-.001)
