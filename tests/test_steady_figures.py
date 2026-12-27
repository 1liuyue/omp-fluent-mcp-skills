"""Validate input provenance, all wall faces and the iteration axis before plotting."""
import hashlib
import json
import math
import tempfile
from pathlib import Path
from unittest import TestCase

from scripts.plot_steady_diagnostics import _read, validate


class SteadyFigures(TestCase):
    def diagnostic(self):
        series = dict(step_sha256="c"*64, wall_zone="walls", face_count=3, y_plus=[0., .5, 1.],
                      continuity_limit=.001, batch_iterations=10, continuity=[[10, .06], [20, .03], [24, .01]])
        mesh = dict(mesh_sha256="a"*64, cells=100, wall_faces=3, prism_columns=dict(traced_columns=3))
        row = dict(**mesh, receipt_sha256="b"*64, requested_cores=4, stop="iteration_limit", iterations=24,
                   blockers=["steady_iteration_limit"], series=series, residuals=dict(continuity=.01),
                   y_plus=dict(min=0., max=1., mean=.5, median=.5, p95=.95))
        return dict(scope="steady_network_terminal_diagnostic", grid_independence="UNKNOWN",
                    mesh=mesh, observation=row)

    def test_wall_summary_does_not_replace_samples(self):
        incomplete = self.diagnostic()
        incomplete["mesh"]["prism_columns"]["traced_columns"] = 4
        with self.assertRaisesRegex(ValueError, "wall"):
            validate(incomplete)
        for values in ([], [.5, 1.], [-1., 0., .5], [0., .5, math.nan], [0., .25, 1.], [0., .5, True]):
            data = self.diagnostic()
            data["observation"]["series"]["y_plus"] = values
            with self.assertRaisesRegex(ValueError, "wall"):
                validate(data)

    def test_iteration_gaps_and_changed_terminal_are_rejected(self):
        self.assertEqual(validate(self.diagnostic())["continuity"][-1], [24, .01])
        for pair in ([21, .03], [20, math.inf], [20, 0.], [True, .03]):
            data = self.diagnostic()
            data["observation"]["series"]["continuity"][1] = pair
            with self.assertRaisesRegex(ValueError, "history"):
                validate(data)
        data = self.diagnostic()
        data["observation"]["residuals"]["continuity"] = .004
        with self.assertRaisesRegex(ValueError, "history"):
            validate(data)

    def test_pinned_input_and_consistent_geometry_required(self):
        with tempfile.TemporaryDirectory() as folder:
            def save(label, data):
                path = Path(folder)/label
                path.write_text(json.dumps(data), encoding="utf8")
                return label, path, hashlib.sha256(path.read_bytes()).hexdigest()

            first = save("Coarse", self.diagnostic())
            inputs, curves = _read([first])
            self.assertEqual(inputs[0]["stop"], "iteration_limit")
            self.assertEqual(curves[0]["face_count"], 3)
            changed = self.diagnostic()
            for item in (changed["mesh"], changed["observation"]):
                item.update(cells=250, mesh_sha256="d"*64)
            second = save("Medium", changed)
            self.assertEqual(len(_read([first, second])[1]), 2)
            changed["observation"]["series"]["step_sha256"] = "e"*64
            other = save("Medium", changed)
            with self.assertRaisesRegex(ValueError, "changed"):
                _read([first, second])
            with self.assertRaisesRegex(ValueError, "incompatible"):
                _read([first, other])
