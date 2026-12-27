"""Signed velocity probes must belong to exactly one explicit polyhedron."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from omp_platform.post.connectivity import volume_grid
from omp_platform.post.sections import probes
from omp_platform.post.velocity_probes import ProbePlan, observe_velocity, sample_components


def _grid(overlap=False):
    # Two tetrahedra share a sloped face and their axis-aligned bounds overlap.
    points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 1.], [1., 1., 1.]])
    left = [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]]
    right = [[3, 2, 1], [1, 2, 4], [2, 3, 4], [3, 1, 4]]
    g = volume_grid(points, [left, left if overlap else right])
    g.cell_data["velocity"] = np.array([[4., -2., 1.], [-3., 2., 5.]])
    return g


def _point(*, position=None, **changes):
    spec = dict(station_sha256="f"*64, direction=[1., 0., 0.], unit="m/s",
                xyz_m=position or [.15, .15, .15], clearance_m=1.e-8, reduction="cell_constant_component")
    return {**spec, **changes}


def _plan(**points):
    return ProbePlan(snapshot_sha256="a"*64, points=points)


class ProbeTests(TestCase):
    def test_overlapping_bounds_preserve_cell_and_sign(self):
        grid = _grid()
        plan = _plan(left=_point(), right=_point(position=[.5, .5, .5]), reverse=_point(direction=[-1., 0., 0.]))
        out = sample_components(grid, plan)
        self.assertEqual([v["value"] for v in out.values()], [4., -3., -4.])
        self.assertEqual(out["right"]["cell_index_zero_based"], 1)
        self.assertAlmostEqual(out["left"]["face_clearance_m"], .15)
        self.assertNotEqual(out["left"]["definition_sha256"], out["reverse"]["definition_sha256"])
        self.assertEqual(out["left"]["station_sha256s"], ["f"*64])

    def test_boundary_outside_and_ambiguous_membership_never_snap(self):
        grid = _grid()
        for pos in ([.5, .25, .25], [1., 0., 0.], [-.1, .1, .1], [.99, .99, .01], [0., 0., np.nan]):
            with self.assertRaises(ValueError):
                probes(grid, pos, "velocity")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            sample_components(_grid(overlap=True), _plan(p=_point()))
        with self.assertRaisesRegex(ValueError, "clearance"):
            sample_components(grid, _plan(p=_point(clearance_m=.2)))

    def test_invalid_components_units_and_duplicate_identity(self):
        for bad in (dict(direction=[0., 0., 0.]), dict(direction=[1., 1., 0.]), dict(clearance_m=0.),
                    dict(unit="mm/s"), dict(position=[0., True, 1.]), dict(reduction="speed")):
            with self.assertRaises(ValueError):
                _plan(p=_point(**bad))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            _plan(p=_point(), q=_point(station_sha256="b"*64))
        grid = _grid()
        grid.cell_data["velocity"][0, 1] = np.nan
        with self.assertRaisesRegex(ValueError, "Invalid probe field"):
            sample_components(grid, _plan(p=_point()))

    def test_plan_and_solution_must_be_pinned_and_qualified(self):
        with TemporaryDirectory() as folder, patch("omp_platform.post.velocity_probes.network_seed") as seed:
            path = Path(folder)/"plan.json"
            raw = json.dumps(_plan(p=_point()).model_dump()).encode()
            path.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "commitment"):
                observe_velocity(folder, "native", path, "0"*64)
            seed.assert_not_called()
            pin = sha256(raw).hexdigest()
            row = dict(snapshot_sha256="b"*64, stop="iteration_limit", blockers=[])
            seed.return_value = dict(observation=row)
            with self.assertRaisesRegex(ValueError, "snapshot"):
                observe_velocity(folder, "native", path, pin)
            row.update(snapshot_sha256="a"*64)
            with self.assertRaisesRegex(ValueError, "unqualified"):
                observe_velocity(folder, "native", path, pin)
            row.update(stop="converged", blockers=["mass_imbalance"])
            with self.assertRaisesRegex(ValueError, "unqualified"):
                observe_velocity(folder, "native", path, pin)
