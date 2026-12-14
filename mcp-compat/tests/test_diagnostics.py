from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from pyfluent_mcp_compat.diagnostics import parse_solver_output
from pyfluent_mcp_compat.operations import SessionLifecycle
from test_diagnostics_sync import DiagnosticsParserTest  # noqa: F401


class OperationReceiptDiagnosticsTest(unittest.IsolatedAsyncioTestCase):
    async def test_finish_writes_diagnostics_and_optional_handoff_provenance(self):
        lifecycle = SessionLifecycle()
        with tempfile.TemporaryDirectory() as directory:
            env = {
                "OMP_ACTOR_ROLE": "cfd-runner",
                "OMP_ACTIVE_HANDOFF_ID": "02-proposal-handoff",
                "OMP_EPHEMERAL_RECEIPT_DIR": str(Path(directory) / "receipts"),
            }
            with patch.dict(os.environ, env):
                async with lifecycle.track("run_code", cwd=directory) as finish:
                    finish(
                        SimpleNamespace(
                            status="error",
                            error_code="runtime_error",
                            stdout="Error: eval: unbound variable\nError Object: pm/boundaries\n",
                            stderr="",
                        )
                    )
            notes = " ".join(lifecycle.notes())
            self.assertIn("diag=v242_d1_pm_boundaries", notes)
            receipts = list((Path(directory) / "receipts").glob("*.json"))
            self.assertEqual(len(receipts), 1)
            payload = json.loads(receipts[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["actor_role"], "cfd-runner")
            self.assertEqual(payload["handoff_id"], "02-proposal-handoff")
            self.assertEqual(payload["diagnostics"]["signatures"][0]["code"], "v242_d1_pm_boundaries")


if __name__ == "__main__":
    unittest.main()
