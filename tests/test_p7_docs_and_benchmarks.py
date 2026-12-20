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
                for block in (
                    "### 1. 目的",
                    "### 2. 给 AI 的 Prompt",
                    "### 3. 预期现象与回执",
                    "### 4. 常见排障",
                    "### 5. 进入下一步前提",
                ):
                    self.assertIn(block, text, msg=f"Missing {block!r} block in {name}")

    def test_omp_config_example_enforces_heterogeneous_review_policy(self) -> None:
        cfg = yaml.safe_load((ROOT / ".omp" / "config.example.yml").read_text(encoding="utf-8"))
        roles = cfg["modelRoles"]
        self.assertIn("cfd_planner", roles)
        self.assertIn("cfd_runner", roles)
        self.assertIn("cfd_review", roles)
        runner_family = str(roles["cfd_runner"]).split("/", 1)[0]
        review_family = str(roles["cfd_review"]).split("/", 1)[0]
        self.assertNotEqual(runner_family, review_family)
        self.assertTrue(cfg["policy"]["require_fresh_context_final_review"])
        self.assertTrue(cfg["policy"]["require_heterogeneous_final_review"])

    def test_20_plus_copy_paste_prompts_with_placeholders_and_memory_prompts(self) -> None:
        prompts_md = (ROOT / "docs" / "prompts" / "README.md").read_text(encoding="utf-8")
        numbered = re.findall(r"^### (\d+)\.\s+", prompts_md, flags=re.MULTILINE)
        self.assertGreaterEqual(len(numbered), 20)
        self.assertEqual([int(n) for n in numbered], list(range(1, len(numbered) + 1)))
        # Every prompt must be inside a copyable ```text block
        code_blocks = re.findall(r"```text\r?\n[\s\S]*?```", prompts_md)
        self.assertGreaterEqual(len(code_blocks), len(numbered))
        # Must include fill-in-the-blank placeholders and memory-addition prompts
        self.assertIn("【请填写", prompts_md)
        self.assertIn("添加进全局记忆库", prompts_md)
        self.assertIn("项目添加私有记忆", prompts_md)
        self.assertIn("踩坑免疫记忆库", prompts_md)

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
