from __future__ import annotations

import sys
from pathlib import Path
import unittest

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
_STACK_SCRIPTS = ROOT / "projects" / "stack-legacy" / "scripts"
if not _STACK_SCRIPTS.is_dir():
    raise unittest.SkipTest("local stack-legacy scripts are excluded from portable repo")
sys.path.insert(0, str(_STACK_SCRIPTS))

import local80_flux  # noqa: E402
import local80_post  # noqa: E402
import local80_setup_audit  # noqa: E402

PARSERS = (local80_post.face_arrays, local80_flux.face_arrays, local80_setup_audit.face_arrays)


class FaceConnectivityTests(unittest.TestCase):
    def test_parses_flat_connectivity_into_per_face_arrays(self):
        flat = np.array([4, 4, 5, 12, 11, 3, 1, 2, 3], dtype=np.int32)
        expected = [[4, 5, 12, 11], [1, 2, 3]]
        for parser in PARSERS:
            with self.subTest(parser=parser.__module__):
                self.assertEqual([face.tolist() for face in parser(flat, "plane")], expected)

    def test_rejects_empty_truncated_and_short_faces(self):
        bad = (
            np.array([], dtype=np.int32),
            np.array([4, 1, 2], dtype=np.int32),
            np.array([2, 1, 2], dtype=np.int32),
        )
        for parser in PARSERS:
            for flat in bad:
                with self.subTest(parser=parser.__module__, flat=flat.tolist()):
                    with self.assertRaises(ValueError):
                        parser(flat, "plane")

    def test_rejects_non_integer_connectivity(self):
        for parser in PARSERS:
            with self.subTest(parser=parser.__module__):
                with self.assertRaises(ValueError):
                    parser(np.array([3.0, 1.0, 2.0, 3.0]), "plane")


if __name__ == "__main__":
    unittest.main()
