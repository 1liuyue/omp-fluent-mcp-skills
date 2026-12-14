from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import check_verdict_literals as cvl  # noqa: E402


class TestVerdictLiterals(unittest.TestCase):
    def test_workspace_runtime_uses_canonical_names(self) -> None:
        self.assertEqual(cvl.check(ROOT), [])

    def test_past_mistake_is_reported_with_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.py"
            path.write_text('verdict = "PASS"\n', encoding="utf-8")
            problems = cvl.check_file(path)
            self.assertEqual(len(problems), 1)
            self.assertEqual(problems[0]["literal"], "PASS")
            self.assertEqual(problems[0]["replacement"], "omp_platform.verdicts.PASS")


if __name__ == "__main__":
    unittest.main()
