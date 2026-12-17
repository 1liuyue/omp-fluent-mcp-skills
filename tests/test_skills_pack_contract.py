"""Contract checks for the distributable ``skills/`` reference pack.

The pack must stay pure Markdown/JSON, self-contained (no repo paths or packages),
with valid frontmatter, resolving relative links, and parseable JSON templates.
"""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"

_ALLOWED_SUFFIXES = {".md", ".json"}
_FORBIDDEN_PATTERNS = (
    re.compile(r"\.omp/"),
    re.compile(r"mcp-compat"),
    re.compile(r"packages/omp-fluent-mcp"),
    re.compile(r"(?<![\w.-])scripts/"),
    re.compile(r"\.venv"),
    re.compile(r"e:\\case", re.IGNORECASE),
)
_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_FRONTMATTER_RE = re.compile(
    r"^---\s*\n(?P<body>.*?)\n---\s*(?:\n|$)", re.DOTALL
)


def _field(block: str, key: str) -> str:
    match = re.search(rf"^{re.escape(key)}:\s*(.+)$", block, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _skill_docs() -> list[Path]:
    return sorted(SKILLS.rglob("SKILL.md"))


class SkillsPackContractTests(unittest.TestCase):
    def test_pack_is_pure_markdown_and_json(self) -> None:
        files = [path for path in SKILLS.rglob("*") if path.is_file()]
        self.assertGreater(len(files), 0)
        bad = [str(path.relative_to(ROOT)) for path in files if path.suffix.lower() not in _ALLOWED_SUFFIXES]
        self.assertEqual(bad, [])
        scripts_dirs = [path for path in SKILLS.rglob("scripts") if path.is_dir()]
        self.assertEqual(scripts_dirs, [])

    def test_skill_frontmatter_and_names(self) -> None:
        docs = _skill_docs()
        self.assertGreaterEqual(len(docs), 4)
        for path in docs:
            text = path.read_text(encoding="utf-8")
            match = _FRONTMATTER_RE.match(text)
            self.assertIsNotNone(match, f"missing frontmatter: {path.relative_to(ROOT)}")
            body = match.group("body")
            name = _field(body, "name")
            description = _field(body, "description")
            self.assertTrue(name, f"missing name: {path.relative_to(ROOT)}")
            self.assertTrue(description, f"missing description: {path.relative_to(ROOT)}")
            self.assertGreaterEqual(len(description), 20, f"description too short: {path}")
            rel_parts = path.relative_to(SKILLS).parts
            if len(rel_parts) == 2 and rel_parts[0] not in {"examples", "templates"}:
                self.assertEqual(
                    name,
                    rel_parts[0],
                    f"top-level skill name must match folder: {path.relative_to(ROOT)}",
                )

    def test_relative_markdown_links_resolve(self) -> None:
        for path in sorted(SKILLS.rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            for match in _LINK_RE.finditer(text):
                raw_target = match.group(1).strip()
                if raw_target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                if any(ch.isspace() for ch in raw_target) or any(
                    token in raw_target for token in ("$", "'", '"', "(")
                ):
                    continue
                target = raw_target.split("#", 1)[0].split(" ", 1)[0]
                if not target:
                    continue
                resolved = (path.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"broken relative link {raw_target!r} in {path.relative_to(ROOT)}",
                )

    def test_pack_has_no_repo_path_coupling(self) -> None:
        for path in sorted(SKILLS.rglob("*")):
            if not path.is_file() or path.suffix.lower() != ".md":
                continue
            text = path.read_text(encoding="utf-8")
            for pattern in _FORBIDDEN_PATTERNS:
                match = pattern.search(text)
                self.assertIsNone(
                    match,
                    f"repo coupling {match.group(0)!r} in {path.relative_to(ROOT)}"
                    if match
                    else "",
                )

    def test_templates_and_example_are_valid(self) -> None:
        template_json = sorted((SKILLS / "journal-figure" / "templates").glob("*.json"))
        self.assertGreaterEqual(len(template_json), 1)
        for path in template_json:
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(payload, dict, str(path))
            self.assertTrue(payload, f"empty template: {path}")
        self.assertTrue((SKILLS / "examples" / "quick-check" / "SKILL.md").is_file())
        self.assertTrue((SKILLS / "templates" / "my-fluent-workflow" / "SKILL.md").is_file())
        authoring = (SKILLS / "AUTHORING.md").read_text(encoding="utf-8")
        self.assertIn("omp-fluent-mcp", authoring)
        self.assertIn("SKILL.md", authoring)


if __name__ == "__main__":
    unittest.main()
