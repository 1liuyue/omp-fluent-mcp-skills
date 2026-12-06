"""Unit tests for M1 tool dependency graph and boundary contract."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from tool_graph_validator import plan_chain, validate_tool_graph


class ToolGraphTest(unittest.TestCase):
    def test_graph_matches_expected_tools_and_scripts(self):
        report = validate_tool_graph()
        # Allow fluent_error_locator script to exist once M2 is created; test checks MCP tool exact match first
        self.assertEqual(report["missing_in_graph"], [])
        self.assertEqual(report["extra_in_graph"], [])
        self.assertEqual(report["malformed_rules"], [])
        self.assertGreaterEqual(report["prohibited_substitution_count"], 5)

    def test_plan_chain_resolves_prerequisites(self):
        chain = plan_chain("op_pressure_result")
        self.assertIn("mcp:render_case_figure", chain)
        self.assertIn("op:section_pressure", chain)
        self.assertLess(chain.index("mcp:render_case_figure"), chain.index("op:section_pressure"))

        vel_chain = plan_chain("velocity_proof")
        self.assertIn("mcp:dpf_probe_results", vel_chain)
        self.assertIn("op:probe_cff_velocity", vel_chain)


if __name__ == "__main__":
    unittest.main()
