from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import check_architecture_contracts as contracts  # noqa: E402


class TestArchitectureContracts(unittest.TestCase):
    def test_workspace_contracts_pass(self) -> None:
        self.assertEqual(contracts.check(ROOT), [])

    def test_guarded_run_direct_artifact_write_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guarded_run.py"
            path.write_text('path.write_text("x")\n', encoding="utf-8")
            self.assertEqual(contracts.check_guarded_run(path)[0]["rule"], "artifact-write-seam")

    def test_tool_flux_private_surface_import_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tool_flux.py"
            path.write_text("from .tool_surface import _parse\n", encoding="utf-8")
            self.assertEqual(contracts.check_tool_flux(path)[0]["rule"], "report-executor-seam")

    def test_duplicate_side_effect_table_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotations.py"
            path.write_text("COMPANION_TOOL_SIDE_EFFECTS = {}\n", encoding="utf-8")
            self.assertEqual(contracts.check_package_names(Path(tmp))[0]["rule"], "catalog-single-source")

    def test_duplicate_transcript_parser_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transcript_core.py"
            path.write_text("RESIDUAL_ROW_RE = None\n", encoding="utf-8")
            self.assertEqual(contracts.check_transcript_core(path)[0]["rule"], "portable-kernel-seam")


if __name__ == "__main__":
    unittest.main()
