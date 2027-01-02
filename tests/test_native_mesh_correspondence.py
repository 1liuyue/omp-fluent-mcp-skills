"""Spatial identity must survive renumbering but reject changed ownership."""
import unittest

import numpy as np

from omp_platform.meshing.native_correspondence import compare_faces, node_map


class Correspondence(unittest.TestCase):
    def setUp(self):
        self.xyz = np.vstack((np.zeros(3), np.eye(3), [0, 0, -1]))
        self.rows = np.array([[0, 1, 2, 0, 1], [0, 2, 3, 0, -1], [1, 3, 2, 0, -1],
                              [0, 3, 1, 0, -1], [0, 2, 4, 1, -1], [1, 2, 4, 1, -1], [0, 4, 1, 1, -1]])
        self.zones = dict(interior=slice(0, 1), inlet=slice(1, 2), walls=slice(2, 7))

    def test_renumber(self):
        self.assertEqual(node_map(self.xyz, self.xyz[::-1], 1e-9).tolist(), [4, 3, 2, 1, 0])
        other = self.rows.copy()
        other[:, 3] = 1-other[:, 3]
        other[0, 4] = 0
        other[2:] = other[2:][::-1]
        compare_faces(self.rows, other, self.zones, 2)

    def test_double_scale(self):
        with self.assertRaises(ValueError):
            node_map(self.xyz, self.xyz*.001, 1e-9)

    def test_missing_node(self):
        with self.assertRaises(ValueError):
            node_map(self.xyz, self.xyz[:-1], 1e-9)

    def test_duplicate_node(self):
        other = self.xyz.copy()
        other[0] = other[1]
        with self.assertRaises(ValueError):
            node_map(self.xyz, other, 1e-9)

    def test_equal_area_wrong_zone(self):
        other = self.rows.copy()
        other[[1, 4]] = other[[4, 1]]
        with self.assertRaises(ValueError):
            compare_faces(self.rows, other, self.zones, 2)

    def test_wrong_adjacent_cell(self):
        other = self.rows.copy()
        other[[1, 4], 3] = [1, 0]
        with self.assertRaises(ValueError):
            compare_faces(self.rows, other, self.zones, 2)

    def test_duplicate_face(self):
        other = self.rows.copy()
        other[2] = other[1]
        with self.assertRaises(ValueError):
            compare_faces(self.rows, other, self.zones, 2)
