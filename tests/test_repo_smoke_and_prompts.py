"""Repository layout smoke tests, architecture guard patterns, onboarding examples, and 28-tool prompt checks."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import unittest

import yaml

from pyfluent_mcp_compat.catalog import CATALOG_BY_NAME

ROOT = Path(__file__).resolve().parents[1]


class RepoBaselineSmokeTests(unittest.TestCase):
    def test_expected_top_level_directories_exist(self) -> None:
        required = [
            "src/omp_platform",
            "src/pyfluent_mcp_compat",
            "src/omp_fluent_mcp",
            "skills",
            "memory",
            "docs/architecture",
            "docs/rebuild",
            "demo/basic-flow-heat-mixing/01-mixing-elbow",
            "demo/basic-flow-heat-mixing/02-conjugate-heat-transfer",
            "demo/basic-flow-heat-mixing/03-parametric-static-mixer",
            "demo/basic-flow-heat-mixing/04-species-transport",
            "demo/basic-flow-heat-mixing/05-catalytic-converter",
            "demo/basic-flow-heat-mixing/06-exhaust-system-ftm",
            "demo/prompts",
            "projects/_template/inputs/geometry",
            "projects/_template/inputs/drawings",
            "projects/_template/inputs/prompts",
            "projects/_template/inputs/reference",
            "projects/_template/work/geometry",
            "projects/_template/memory",
            "projects/_template/runs",
            "projects/_template/reports",
            "projects/_template/scripts",
            "scripts",
            "benchmarks/prompts",
            "tests",
        ]
        for rel in required:
            self.assertTrue((ROOT / rel).is_dir(), f"missing directory: {rel}")

    def test_core_files_exist(self) -> None:
        required = [
            "pyproject.toml",
            "AGENTS.md",
            "GLOSSARY.md",
            "README.md",
            "LICENSE",
            "CITATION.cff",
            ".gitignore",
            ".gitattributes",
            ".mcp.example.json",
            ".vscode/mcp.example.json",
            ".agents/skills.json",
            ".omp/config.example.yml",
            ".github/workflows/guardrails.yml",
        ]
        for rel in required:
            self.assertTrue((ROOT / rel).is_file(), f"missing file: {rel}")

    def test_architecture_guard_patterns_catch_forbidden_inputs(self) -> None:
        spec = importlib.util.spec_from_file_location("check_architecture", ROOT / "scripts" / "check_architecture.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        patterns = dict(mod._FORBIDDEN_UNIVERSALITY_PATTERNS)

        self.assertIsNotNone(patterns["windows_abs_path"].search(r"path = 'C:\Users\alice\case.cas.h5'"))
        self.assertIsNotNone(patterns["unc_path"].search(r"path = '\\fileserver\share\mesh.msh.h5'"))
        self.assertIsNotNone(patterns["project_slug_ref"].search("projects/real-case/inputs/a.step"))
        self.assertIsNone(patterns["project_slug_ref"].search("projects/_template/project.json"))
        self.assertIsNone(patterns["project_slug_ref"].search("projects/<slug>/inputs/"))
        self.assertIsNotNone(patterns["license_endpoint"].search("1055@lic.example.com"))
        self.assertIsNotNone(patterns["server_info_ref"].search("read server-info.txt"))


class DocsPromptsAndAgentsTests(unittest.TestCase):
    def test_onboarding_client_examples_launch_the_same_mcp_server(self) -> None:
        guide = (ROOT / "docs/getting-started/README.md").read_text(encoding="utf-8")
        examples = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", guide, re.S)]
        for key in ("mcpServers", "servers"):
            with self.subTest(client=key):
                entries = [example[key]["omp-fluent"] for example in examples if key in example]
                self.assertTrue(entries)
                for entry in entries:
                    self.assertEqual(entry["args"], ["-m", "pyfluent_mcp_compat.server"])
                    self.assertTrue(entry["env"]["OMP_FLUENT_ALLOWED_ROOTS"])

    def test_omp_config_example_enforces_heterogeneous_review_policy(self) -> None:
        cfg = yaml.safe_load((ROOT / ".omp" / "config.example.yml").read_text(encoding="utf-8"))
        roles = cfg["modelRoles"]
        self.assertIn("cfd_planner", roles)
        self.assertIn("cfd_runner", roles)
        self.assertIn("cfd_review", roles)
        self.assertNotEqual(str(roles["cfd_runner"]).split("/", 1)[0], str(roles["cfd_review"]).split("/", 1)[0])
        self.assertTrue(cfg["policy"]["require_fresh_context_final_review"])
        self.assertTrue(cfg["policy"]["require_heterogeneous_final_review"])

    def test_each_scenario_link_leads_to_a_self_contained_prompt(self) -> None:
        prompts_dir = ROOT / "docs/prompts"
        index = (prompts_dir / "README.md").read_text(encoding="utf-8")
        links = re.findall(r"^\| \[.*?\]\(([\w.-]+\.md)#([\w-]+)\)", index, re.M)
        self.assertGreaterEqual(len(links), 10)
        page_cache: dict[str, dict[str, str]] = {}
        for filename, anchor in links:
            if filename not in page_cache:
                text = (prompts_dir / filename).read_text(encoding="utf-8")
                parts = re.split(r'^<a id="([\w-]+)"></a>', text, flags=re.M)
                page_cache[filename] = {a: body.split("\n---\n", 1)[0] for a, body in zip(parts[1::2], parts[2::2], strict=True)}
            with self.subTest(target=f"{filename}#{anchor}"):
                self.assertIn(anchor, page_cache[filename])
                blocks = re.findall(r"^```text\n(.*?)^```$", page_cache[filename][anchor], re.M | re.S)
                self.assertEqual(len(blocks), 1)
                self.assertRegex(blocks[0], r"【[^【】\n]+】")
                self.assertNotRegex(blocks[0], r"(?:见|沿用|同)上一(?:条|份|个)")

    def test_three_role_agents_defined(self) -> None:
        agents_dir = ROOT / ".omp" / "agents"
        for role_file in ("cfd-planner.md", "cfd-runner.md", "cfd-reviewer.md"):
            p = agents_dir / role_file
            self.assertTrue(p.is_file(), msg=f"Missing agent definition {role_file}")
            self.assertTrue(p.read_text(encoding="utf-8").startswith("---"))

    def test_prompt_benchmarks_reference_valid_28_tools(self) -> None:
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
            self.assertEqual(set(data["expected_tools"]) & set(data["forbidden_tools"]), set())


if __name__ == "__main__":
    unittest.main()
