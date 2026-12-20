"""P0 baseline smoke tests (package importability and static guardrail sanity)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class P0BaselineSmokeTests(unittest.TestCase):
    def test_expected_top_level_directories_exist(self) -> None:
        required = [
            "src/omp_platform",
            "src/pyfluent_mcp_compat",
            "src/omp_fluent_mcp",
            "skills",
            "memory",
            "docs/architecture",
            "docs/rebuild",
            "demo/cases/tier-a-offline",
            "demo/cases/tier-b-live-viz",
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
            "README.zh-CN.md",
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


if __name__ == "__main__":
    unittest.main()
