import asyncio
import json
import runpy
from pathlib import Path
import unittest

DEMO = runpy.run_path(str(Path(__file__).resolve().parents[1]/"demo/verify.py"))


class ReferenceExamples(unittest.TestCase):
    def test_real_kernels(self):
        rows = asyncio.run(DEMO["run"]())
        self.assertEqual(len(rows), 6)
        json.dumps(rows, allow_nan=False)

    def test_fv_order_and_symmetry(self):
        errors = []
        for n in (8, 16, 32):
            velocity = DEMO["solve_channel"](n, .02, 3, .001)
            self.assertAlmostEqual(velocity[0],velocity[-1])
            self.assertLess(velocity[0], velocity[n//2])
            errors.append(abs(sum(velocity)/n - .1))
        self.assertAlmostEqual(errors[0]/errors[1],4)
        self.assertAlmostEqual(errors[1]/errors[2],4)

    def test_reference_mismatch_and_missing(self):
        for invalid in (None, float("nan"), .9):
            with self.assertRaises(ValueError):
                DEMO["verify"]({"expected":{"x":1.0},"type":"trial"},
                               {"status":"ok","x":invalid},{})

    def test_oscillatory_study_does_not_extrapolate(self):
        path, case, _, action, params, metrics = next(DEMO["jobs"]())
        params["runs"][1]["metrics"]["mean"]["value"] = .5
        self.assertIsNone(DEMO["AUDIT"][action](**params)["gci"])
