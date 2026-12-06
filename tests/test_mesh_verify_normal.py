"""Offline regression for the outward-normal convention in thesis_mesh_verify.

The solver's ``SurfaceDataType.FacesNormal`` rows are already outward from the
fluid zone, so the verification dot product must compare outward with outward.
These tests exercise the pure geometry seam only; no Fluent session is started.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
_STACK_SCRIPTS = ROOT / "projects" / "stack-legacy" / "scripts"
if not _STACK_SCRIPTS.is_dir():
    raise unittest.SkipTest("local stack-legacy scripts are excluded from portable repo")
sys.path.insert(0, str(_STACK_SCRIPTS))

import thesis_mesh_verify as mv  # noqa: E402


def newell(vertices):
    """Face area vector A_f = 1/2 * sum_i (p_i x p_{i+1})."""
    p = np.asarray(vertices, float)
    return 0.5 * np.cross(p, np.roll(p, -1, axis=0)).sum(axis=0)


def rectangular_face(z=13.0, width=12.7, height=8.0):
    """Planar rectangle 12.7 x 8.0 m in the z=const plane, CCW seen from +z."""
    return [
        (0.0, 0.0, z),
        (width, 0.0, z),
        (width, height, z),
        (0.0, height, z),
    ]


class OutwardNormalConventionTest(unittest.TestCase):
    def test_newell_construction_gives_known_outward_normal(self):
        a_f = newell(rectangular_face())
        self.assertAlmostEqual(np.linalg.norm(a_f), 101.6, places=12)
        self.assertTrue(np.allclose(a_f / np.linalg.norm(a_f), [0.0, 0.0, 1.0], atol=1e-12))

    def test_outward_face_normals_pass(self):
        # Two equal triangles of the rectangle, each normal already outward (+z).
        face_normals = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0]])
        detail = mv.boundary_geometry_detail("inlet", 101.6, face_normals, 101.6, [0.0, 0.0, 1.0])
        self.assertEqual(detail["area_m2"], 101.6)
        self.assertEqual(detail["area_relative_error"], 0.0)
        self.assertTrue(np.allclose(detail["mean_normal"], [0.0, 0.0, 1.0], atol=1e-12))
        self.assertAlmostEqual(detail["normal_dot_expected"], 1.0, places=12)
        mv.check_boundary_geometry("inlet", detail)  # must not raise

    def test_old_sign_convention_is_rejected(self):
        # The previous script negated the solver normals before the dot product.
        outward = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0]])
        old_mean = -mv._mean_outward_normal("inlet", outward)
        self.assertAlmostEqual(float(old_mean @ np.array([0.0, 0.0, 1.0])), -1.0, places=12)
        detail = mv.boundary_geometry_detail("inlet", 101.6, -outward, 101.6, [0.0, 0.0, 1.0])
        self.assertAlmostEqual(detail["normal_dot_expected"], -1.0, places=12)
        with self.assertRaisesRegex(ValueError, "inlet: area or outward normal verification failed"):
            mv.check_boundary_geometry("inlet", detail)

    def test_outlet_axis_is_independent(self):
        face_normals = np.array([[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]])
        detail = mv.boundary_geometry_detail("outlet", np.pi * 3.9 ** 2, face_normals,
                                             np.pi * 3.9 ** 2, [0.0, 1.0, 0.0])
        mv.check_boundary_geometry("outlet", detail)
        with self.assertRaises(ValueError):
            mv.check_boundary_geometry("outlet", {**detail, "normal_dot_expected": -1.0})

    def test_area_tolerance_is_unchanged(self):
        face_normals = np.array([[0.0, 0.0, 1.0]])
        detail = mv.boundary_geometry_detail("inlet", 101.6 * 1.002, face_normals, 101.6, [0.0, 0.0, 1.0])
        self.assertGreater(detail["area_relative_error"], 1e-3)
        with self.assertRaises(ValueError):
            mv.check_boundary_geometry("inlet", detail)

    def test_docstring_documents_outward_convention(self):
        self.assertIn("outward", mv.__doc__.lower())
        self.assertIn("out of the fluid domain", mv.__doc__)


if __name__ == "__main__":
    unittest.main()
