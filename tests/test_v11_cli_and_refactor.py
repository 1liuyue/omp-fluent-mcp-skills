"""Regression tests for v11 CLI entrypoints (check-cad, eval-benchmark) and L5 handler extraction."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.store import RunStore
from pyfluent_mcp_compat.handlers_deliver import DELIVER_TOOL_NAMES
from pyfluent_mcp_compat.server import OmpMcpServer


class V11CliAndRefactorTests(unittest.TestCase):
    def test_cli_check_cad_accepts_safe_and_blocks_unsafe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.py"
            good.write_text("import FreeCAD\nimport Part\nb = Part.makeBox(1, 2, 3)\n", encoding="utf-8")
            bad = root / "bad.py"
            bad.write_text("import os\nos.remove('x')\n", encoding="utf-8")
            self.assertEqual(cli_main(["check-cad", str(good)]), 0)
            self.assertEqual(cli_main(["check-cad", str(bad)]), 1)

    def test_cli_eval_benchmark_scores_chained_events_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt = root / "p.yml"
            prompt.write_text(
                "id: 'demo_eval'\n"
                "title: 'Demo'\n"
                "expected_tools:\n"
                "  - init_run\n"
                "forbidden_tools:\n"
                "  - solve_control\n"
                "required_outputs:\n"
                "  - summary\n",
                encoding="utf-8",
            )
            run_dir = root / "run-1"
            store = RunStore(run_dir)
            store.init_run(decision="eval test", run_id="ev-1")
            ev_path = run_dir / ".evidence" / "events.jsonl"
            self.assertEqual(cli_main(["eval-benchmark", str(prompt), str(ev_path), "--output", "summary"]), 0)
            # Missing required output -> fails with exit code 1
            self.assertEqual(cli_main(["eval-benchmark", str(prompt), str(ev_path)]), 1)

    def test_extracted_l5_deliver_handlers_preserve_mcp_behavior(self) -> None:
        self.assertEqual(
            DELIVER_TOOL_NAMES,
            {"figure_render", "figure_audit", "report_build", "approve_gate", "cleanup_run", "distill_pitfall"},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-l5"
            store = RunStore(run_dir)
            store.init_run(decision="l5 handler test", run_id="l5-1")
            srv = OmpMcpServer(backend_mode="fake", allowed_roots=[Path(tmp)])
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
            # Self-approval of Physical PASS must remain blocked
            res = srv.call_tool(
                "approve_gate",
                {"run_dir": str(run_dir), "gate_id": "delivery", "verdict": "PASS", "reason": "try"},
            )
            self.assertEqual(res["error_code"], "self_approval_forbidden")
            # Report build still works end-to-end
            rep = srv.call_tool("report_build", {"run_dir": str(run_dir)})
            self.assertEqual(rep["status"], "ok")


if __name__ == "__main__":
    unittest.main()
