"""P7 tests validating 3-part onboarding docs, 20 Prompts, 3-role agents, and benchmarks/prompts/ tool alignment."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

from pyfluent_mcp_compat.catalog import CATALOG_BY_NAME

ROOT = Path(__file__).resolve().parents[1]


class TestP7DocsPromptsAndBenchmarks(unittest.TestCase):
    def test_three_part_getting_started_docs_exist_with_prompts(self) -> None:
        gs_dir = ROOT / "docs" / "getting-started"
        for name in ("README.md", "01-project-config.md", "02-omp-agent.md", "03-model-connect.md"):
            p = gs_dir / name
            self.assertTrue(p.is_file(), msg=f"Missing {p}")
            if name != "README.md":
                text = p.read_text(encoding="utf-8")
                self.assertIn("给 AI 的 Prompt", text, msg=f"Missing AI Prompt block in {name}")
                self.assertIn("预期现象与回执", text, msg=f"Missing receipt block in {name}")
                self.assertIn("常见排障", text, msg=f"Missing troubleshooting block in {name}")

    def test_20_copy_paste_prompts_present(self) -> None:
        prompts_md = (ROOT / "docs" / "prompts" / "README.md").read_text(encoding="utf-8")
        numbered = re.findall(r"^### (\d+)\.\s+", prompts_md, flags=re.MULTILINE)
        self.assertEqual([int(n) for n in numbered], list(range(1, 21)))

    def test_three_role_agents_defined(self) -> None:
        agents_dir = ROOT / ".omp" / "agents"
        for role_file in ("cfd-planner.md", "cfd-runner.md", "cfd-reviewer.md"):
            p = agents_dir / role_file
            self.assertTrue(p.is_file(), msg=f"Missing agent definition {role_file}")
            text = p.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---"))

    def test_prompt_benchmarks_reference_valid_29_tools(self) -> None:
        bench_dir = ROOT / "benchmarks" / "prompts"
        yml_files = sorted(bench_dir.glob("*.yml"))
        self.assertEqual(len(yml_files), 8)
        for yml in yml_files:
            data = yaml.safe_load(yml.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            for key in ("id", "title", "prompt", "expected_tools", "forbidden_tools", "required_outputs"):
                self.assertIn(key, data, msg=f"Missing {key} in {yml.name}")
            for tool in data["expected_tools"] + data["forbidden_tools"]:
                self.assertIn(tool, CATALOG_BY_NAME, msg=f"Unknown tool {tool!r} in {yml.name}")
            overlap = set(data["expected_tools"]) & set(data["forbidden_tools"])
            self.assertEqual(overlap, set(), msg=f"Contradictory expected/forbidden tools in {yml.name}: {overlap}")


if __name__ == "__main__":
    unittest.main()
