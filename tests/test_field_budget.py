import json
import unittest
from unittest.mock import patch

import numpy as np

from pyfluent_mcp_compat.serialization import finite_stats, sample_rows
from omp_platform.convergence_verdict import _read_transcript


class FieldBudget(unittest.TestCase):
    def test_rows_preserve_component_count(self):
        for cols in (2, 3):
            a = np.arange(24.).reshape(-1, cols)[::2]
            for count in (0, 1, 2, 99):
                for values in (a, a.tolist()):
                    result = sample_rows(values, count)
                    self.assertEqual(result["sample"], a[:count].tolist())
                    self.assertEqual(result["total"], len(a))
        self.assertEqual(sample_rows(np.empty((0, 3)), 1)["sample"], [])

    def test_chunk_and_json_safety(self):
        a = np.arange(200000.)
        a[[0, 65536, -1]] = [np.nan, np.inf, -np.inf]
        summary = finite_stats(a)
        self.assertEqual(summary["finite_count"], 199997)
        self.assertEqual(summary["inf_count"], 2)
        self.assertAlmostEqual(summary["mean"], a[np.isfinite(a)].mean())
        self.assertIsNone(finite_stats(a[:1])["mean"])
        json.dumps(sample_rows(a.reshape(-1, 2), 2), allow_nan=False)

    def test_transcript_decoding_is_independent_of_windows_ansi_page(self):
        from omp_platform.transcript_core import decode_transcript_bytes

        class WesternBytes(bytes):
            def decode(self, encoding="utf-8", errors="strict"):
                return super().decode("cp1252" if encoding == "mbcs" else encoding, errors)

        for encoding in ("utf-8", "gbk"):
            with self.subTest(encoding=encoding):
                raw = WesternBytes("迭代".encode(encoding))
                self.assertNotEqual(raw.decode("mbcs"), "迭代")
                self.assertEqual(decode_transcript_bytes(raw), ("迭代", encoding))

    def test_transcript_offset_gbk(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "测试 1.trn"
            path.write_bytes(b"ignore" + "迭代".encode("gbk"))
            with patch.object(Path, "read_bytes", side_effect=AssertionError):
                text, evidence = _read_transcript(path, 6)
            self.assertEqual(text, "迭代")
            self.assertEqual(evidence["end_byte"], 10)
            with self.assertRaises(ValueError):
                _read_transcript(path, 11)
