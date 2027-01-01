"""The Fluent ASCII node grammar is narrower than Python float syntax."""
from pathlib import Path
import tempfile
import unittest

from omp_platform.meshing.domain_ascii import parse


_MESH = """(2 3)
(10 (0 1 5 0 3))
(12 (0 1 2 0 0))
(13 (0 1 7 0 0))
(10 (1 1 5 1 3) (
0 0 0
+1 0 0
0 1.0 0
0 0 +1.e+00
0 .0 -0.125E+01
))
(12 (10 1 2 1 0) (
2 2
))
(13 (11 1 1 2 0) (
3 1 2 3 1 2
))
(13 (12 2 7 3 0) (
3 1 4 2 1 0
3 2 4 3 1 0
3 3 4 1 1 0
3 1 5 3 2 0
3 3 5 2 2 0
3 2 5 1 2 0
))
(45 (16 fluid water)())
(45 (17 interior interior)())
(45 (18 wall skin)())
"""


class NodeRecords(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"volume.msh"
            path.write_bytes(text.encode("ascii"))
            selection = dict(fluid="water", wall="skin", ports={}, obstacles={})
            return parse(path, selection, 2)[0].tolist()

    def test_decimal_scientific_and_line_endings(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.assertEqual(self.read(_MESH.replace("\n", newline)),
                                 [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, -1.25]])

    def test_only_three_complete_finite_numbers(self):
        for token in ("-0_1.25", "-1.2_5", "-1.25e0_0", "-1.25e+", "-1.25x", "-1.25 0",
                      "NaN", "Inf", "-1e999", ".", "+", ""):
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.read(_MESH.replace("-0.125E+01", token))

    def test_control_characters_cannot_separate_coordinates_or_records(self):
        for sep in "\v\f\x1c\x1d\x1e\x1f\r\x00":
            for old, new in (("0 1.0", "0"+sep+"1.0"), ("1.0 0\n0", "1.0 0"+sep+"0")):
                with self.subTest(sep=sep, boundary=old), self.assertRaises(ValueError):
                    self.read(_MESH.replace(old, new))
