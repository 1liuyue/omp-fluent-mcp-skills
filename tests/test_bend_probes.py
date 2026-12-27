"""The bend survey preserves signs, station identity and the separation of inlet data."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from omp_platform.geometry.bend import BendFrame
from omp_platform.post.bend_probes import BendSurvey
from omp_platform.post.velocity_probes import observe_velocity, sample_components
from tests.test_velocity_probes import _grid


def _frame(**updates):
    return BendFrame.model_validate(dict(start_center_m=[.15,.15,.15], initial_tangent=[1.,0.,0.],
        initial_outward=[0.,1.,0.], positive_span=[0.,0.,1.], center_radius_m=.1, turn_deg=90.,
        depth_m=.04, width_m=.02, upstream_m=.2, downstream_m=.3) | updates)


def _survey():
    points = {k:dict(radial_fraction=.75, span_half_widths=-.5, component=k)
              for k in ("axial","radial","span")}
    return dict(snapshot_sha256="c"*64, frame=_frame().model_dump(), clearance_m=1.e-7, stations={
        "a"*64:dict(role="input", angle_deg=0., tangent_offset_m=-.2, points={}),
        "b"*64:dict(role="evaluation", angle_deg=90., tangent_offset_m=0., points=points)})


class BendSurveys(TestCase):
    def test_projection_and_signed_offsets(self):
        plan = BendSurvey.model_validate(_survey()).compile()
        for point in plan.points.values():
            np.testing.assert_allclose(point.xyz_m, [.26,.05,.145])
            self.assertEqual(point.station_sha256,"b"*64)
        rows = sample_components(_grid(), plan)
        np.testing.assert_allclose([rows[k]["value"] for k in ("axial","radial","span")], [2.,4.,1.])
        frame = _frame(positive_span=[0.,0.,-1.])
        np.testing.assert_allclose(frame.section(0,-.1)[0],[.05,.15,.15])
        np.testing.assert_allclose(frame.section(90,.1)[0],[.25,-.05,.15])
        data = _survey()
        data["frame"] = frame.model_dump()
        plan = BendSurvey.model_validate(data).compile()
        self.assertAlmostEqual(plan.points["span"].xyz_m[-1], .155)
        self.assertEqual(sample_components(_grid(),plan)["span"]["value"],-1.)

    def test_invalid_frame_or_tangent(self):
        for change in (dict(initial_outward=[1.,0.,0.]),dict(positive_span=[0.,0.,2.]),
                       dict(turn_deg=181.),dict(depth_m=.2),dict(width_m=float("nan"))):
            with self.assertRaises(ValueError):
                _frame(**change)
        for station in [(30.,.01),(1.,-.01),(-1.,0.),(91.,0.),(0.,-.3),(90.,.5)]:
            with self.assertRaises(ValueError):
                _frame().section(*station)

    def test_no_input_leakage_aliases_or_outside_points(self):
        for change in (dict(role="input"),dict(angle_deg=0.,tangent_offset_m=-.2),
                       dict(tangent_offset_m=.3),dict(points={})):
            raw = _survey()
            raw["stations"]["b"*64].update(change)
            with self.assertRaises(ValueError):
                BendSurvey.model_validate(raw).compile()
        for change in (dict(radial_fraction=.99999999),dict(span_half_widths=-1.),dict(component="rms"),
                       dict(component="span"),dict(measured=2.)):
            raw = _survey()
            raw["stations"]["b"*64]["points"]["axial"].update(change)
            with self.assertRaises(ValueError):
                BendSurvey.model_validate(raw).compile()
        raw = _survey()
        raw["stations"]["d"*64] = dict(raw["stations"]["b"*64], angle_deg=45.)
        with self.assertRaisesRegex(ValueError,"duplicate_probe_key"):
            BendSurvey.model_validate(raw).compile()

    def test_source_mesh_snapshot_and_wall_evidence_required(self):
        with TemporaryDirectory() as folder, patch("omp_platform.post.bend_grid.bend_level") as level, \
                patch("omp_platform.post.internal_flow.observe_internal_flow") as flow:
            p = Path(folder)/"survey.json"
            data = json.dumps(_survey()).encode()
            p.write_bytes(data)
            pin = sha256(data).hexdigest()

            def check(**kw):
                return observe_velocity(folder, "unused", p, pin, bend=True, **kw)
            with self.assertRaisesRegex(ValueError,"original_run"):
                check(solution=folder)
            level.return_value = (({},{}),{})
            with self.assertRaisesRegex(ValueError,"wrong_bend_frame"):
                check()
            source = dict(snapshot_sha256="c"*64, mesh_sha256="e"*64, cells=2)
            level.return_value = (({},_frame().model_dump()),source)
            for change in [dict(mass_error=np.nan),dict(mass_error=.002),dict(wall_resolved=False),
                           dict(mesh_sha256="f"*64),dict(cells=4),dict(snapshot_sha256="d"*64)]:
                flow.return_value = dict(source, wall_resolved=True, mass_error=.0001) | change
                with self.assertRaisesRegex(ValueError,"unqualified_bend_source"):
                    check()
