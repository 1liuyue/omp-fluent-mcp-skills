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
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "check_architecture", ROOT / "scripts" / "check_architecture.py"
        )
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


if __name__ == "__main__":
    unittest.main()
