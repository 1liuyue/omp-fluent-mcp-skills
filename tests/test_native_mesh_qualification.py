"""Rejection tests for independently measured native fields and observed process trees."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

import numpy as np

from omp_platform.meshing.native_qualification import (
    check_exit, compare_sessions, independent, measure_fields, validate_volume,
)


class Volumes(unittest.TestCase):
    def setUp(self):
        self.v = dict(source="fields.field_data.scalar_fields.range", field="cell-volume", node_value=False,
                      coord_unit="m", volume_unit="m3", precision="double", coverage="all_fluid_cells",
                      cell_count=2, minimum=1.23456749e-10, maximum=2e-10)
        self.q = dict(metrics=dict(min_cell_volume=1.2345675e-10), cell_count=2, non_positive_cell_count=0)

    def read(self, text="1.234567e-10"):
        return validate_volume(self.v, self.q, "minimum volume (m3): "+text)

    def test_valid_last_digit(self):
        self.assertLess(self.read(), 1e-6)
        self.assertLess(self.read("1.23457e-10"), 1e-6)

    def test_outside_rounding_interval(self):
        with self.assertRaises(ValueError):
            self.read("1.234568e-10")

    def test_drift_from_cff(self):
        self.q["metrics"]["min_cell_volume"] *= 1.000002
        with self.assertRaises(ValueError):
            self.read()

    def test_nonpositive_cells(self):
        self.q["non_positive_cell_count"] = 1
        with self.assertRaises(ValueError):
            self.read()

    def test_missing_reading(self):
        del self.v["minimum"]
        with self.assertRaises(KeyError):
            self.read()

    def test_false_sources(self):
        for key, value in (("source", "cff"), ("field", "volume"), ("precision", "single"),
                           ("node_value", True), ("coord_unit", "mm"), ("volume_unit", "mm3"),
                           ("coverage", "subset"), ("cell_count", 1), ("minimum", 0),
                           ("maximum", float("inf")), ("minimum", float("nan"))):
            old = self.v[key]
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.v[key] = value
                self.read()
            self.v[key] = old

    def test_full_cell_coverage(self):
        for data in (np.array([1.]), np.array([1., 2.], dtype=np.float32), np.array([1., 3.]),
                     np.array([1., np.nan]), np.array([-1., 2.])):
            with self.subTest(data=data), self.assertRaises(ValueError):
                measure_fields(SimpleNamespace(get_data=lambda **kw: {"fluid": data}),
                               dict(cells=dict(fluid=dict(count=2))), 1., 2.)

    def test_cold_drift(self):
        baseline = dict(host={}, mesh_sha256="d", topology={}, native_volume=self.v,
                        native_quality=dict(min_orthogonal_quality=.1, max_skewness=.9, max_aspect_ratio=5.),
                        inventory=dict(total_volume_m3=1., cells=dict(f=dict(volume_m3=1.)), faces=dict(port=dict(area_m2=1.))),
                        boundary_areas=dict(port=1.))
        for path in ("native_volume.minimum", "native_quality.min_orthogonal_quality",
                     "native_quality.max_skewness", "native_quality.max_aspect_ratio",
                     "inventory.total_volume_m3", "inventory.faces.port.area_m2"):
            after = dict(deepcopy(baseline), initialized=False, iterations=0)
            self.assertEqual(max(compare_sessions(baseline, after).values()), 0.)
            obj = after
            *keys, last = path.split(".")
            for key in keys:
                obj = obj[key]
            obj[last] *= 1.00002
            with self.subTest(path=path), self.assertRaises(ValueError):
                compare_sessions(baseline, after)


class ProcessProof(unittest.TestCase):
    def setUp(self):
        proof = dict(host="host", boot="boot", processes=[dict(pid=92, process_start=12.2)])
        self.close = dict(exited=True, exit_requested=True, exit_acknowledged=True, launch_id="launch",
                          process_state="exited", exit_proof=deepcopy(proof))
        self.row = dict(run_id="run", attempt_id="attempt", operation="mesh", state="settled", outcome="completed",
                        external=dict(**proof, launch_id="launch", state="exited",
                                      acknowledged=True, proof="observed_tree_gone"))

    def check(self):
        return check_exit(self.row, "run", "attempt", self.close, self.row["operation"])

    def test_valid(self):
        self.assertEqual(self.check()["processes"][0]["pid"], 92)

    def test_closure_negative(self):
        self.close.update(exited=False)
        with self.assertRaises(ValueError):
            self.check()

    def test_tree_still_alive(self):
        self.row["external"]["state"] = "alive"
        with self.assertRaises(ValueError):
            self.check()

    def test_missing_proof(self):
        del self.row["external"]["proof"]
        with self.assertRaises(KeyError):
            self.check()

    def test_borrowed_attempt(self):
        for key in ("attempt_id", "run_id"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_exit(dict(self.row, **{key: "foreign"}), "run", "attempt", self.close, "mesh")

    def test_pid_birth_mismatch(self):
        self.close["exit_proof"]["processes"][0]["process_start"] += 1
        with self.assertRaises(ValueError):
            self.check()

    def test_no_overlap_or_reuse(self):
        stamp = dict(host="host", boot="boot", source="qpc", ns=20)
        first = dict(run_id="run", tx_id="tx", attempt_id="attempt", finish=stamp, external=self.check())
        cold = dict(deepcopy(first), start=dict(stamp, ns=21), attempt_id="next")
        cold["external"]["launch_id"] = "cold"
        with self.assertRaises(ValueError):
            independent(first, cold)
        cold["external"]["processes"][0]["process_start"] += 5
        independent(first, cold)
        cold["start"]["ns"] = 19
        with self.assertRaises(ValueError):
            independent(first, cold)

    def test_readback_without_exit(self):
        self.row.update(operation="reopen-check", outcome="ok", state="uncertain")
        with self.assertRaises(ValueError):
            self.check()

    def test_no_acknowledgement(self):
        self.close.update(exit_acknowledged=False)
        with self.assertRaises(ValueError):
            self.check()
