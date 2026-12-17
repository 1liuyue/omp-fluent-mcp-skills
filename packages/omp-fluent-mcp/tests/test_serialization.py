import json
import math
import unittest
from dataclasses import dataclass
from enum import Enum

import numpy as np

from pyfluent_mcp_compat.serialization import finite_stats, jsonable, sample_rows


class _Kind(Enum):
    ALPHA = "alpha"


@dataclass
class _Record:
    name: str
    values: list[float]


class JsonableTests(unittest.TestCase):
    def test_numpy_array_and_scalar_are_json_safe(self):
        payload = jsonable({"array": np.array([1.0, 2.0, 3.0]), "scalar": np.float64(4.5)})
        self.assertEqual(payload, {"array": [1.0, 2.0, 3.0], "scalar": 4.5})
        json.dumps(payload, allow_nan=False)

    def test_nan_and_infinity_become_null(self):
        payload = jsonable([math.nan, math.inf, -math.inf, 1.0])
        self.assertEqual(payload, [None, None, None, 1.0])
        json.dumps(payload, allow_nan=False)

    def test_dataclass_enum_and_path_are_converted(self):
        payload = jsonable({"record": _Record("r", [1.0]), "kind": _Kind.ALPHA, "path": __import__("pathlib").Path("x")})
        self.assertEqual(payload["record"], {"name": "r", "values": [1.0]})
        self.assertEqual(payload["kind"], "alpha")
        self.assertEqual(payload["path"], "x")

    def test_unknown_object_is_a_bounded_repr(self):
        class _Opaque:
            def __repr__(self):
                return "opaque-object"

        self.assertEqual(jsonable(_Opaque()), {"repr": "opaque-object"})

    def test_sequence_is_bounded(self):
        self.assertEqual(jsonable(list(range(10)), max_items=3), [0, 1, 2])


class FiniteStatsTests(unittest.TestCase):
    def test_counts_nan_inf_and_finite(self):
        stats = finite_stats([1.0, math.nan, math.inf, 3.0])
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["finite_count"], 2)
        self.assertEqual(stats["nan_count"], 1)
        self.assertEqual(stats["inf_count"], 1)
        self.assertEqual(stats["min"], 1.0)
        self.assertEqual(stats["max"], 3.0)
        self.assertEqual(stats["mean"], 2.0)

    def test_all_non_finite_has_no_numeric_summary(self):
        stats = finite_stats([math.nan, math.inf])
        self.assertIsNone(stats["min"])
        self.assertIsNone(stats["max"])
        self.assertIsNone(stats["mean"])

    def test_non_numeric_is_counted_not_zero(self):
        stats = finite_stats(["a", 1.0])
        self.assertEqual(stats["non_numeric_count"], 1)
        self.assertEqual(stats["finite_count"], 1)
        self.assertEqual(stats["mean"], 1.0)


class SampleRowsTests(unittest.TestCase):
    def test_limits_rows_and_reports_total(self):
        payload = sample_rows([1, 2, 3, 4], 2)
        self.assertEqual(payload["sample"], [1, 2])
        self.assertEqual(payload["sample_indices"], [0, 1])
        self.assertEqual(payload["total"], 4)


if __name__ == "__main__":
    unittest.main()
