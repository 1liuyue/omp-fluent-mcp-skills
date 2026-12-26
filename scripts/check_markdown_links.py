"""Check relative Markdown links across the repository."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".runs"}


def _iter_markdown_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(ROOT.rglob("*.md")):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        rel_parts = path.relative_to(ROOT).parts
        # Build output includes short-lived, concurrently removed test directories.
        if rel_parts[0] == "build":
            continue
        if len(rel_parts) >= 2 and rel_parts[0] == "projects" and rel_parts[1] != "_template":
            continue
        files.append(path)
    return files


def main() -> int:
    broken: list[dict[str, str]] = []
    checked = 0
    for md_file in _iter_markdown_files():
        text = md_file.read_text(encoding="utf-8")
        # Strip YAML frontmatter, fenced code blocks, and inline code spans before scanning links
        stripped = re.sub(r"\A---\r?\n[\s\S]*?\r?\n---\r?\n", "", text)
        stripped = re.sub(r"```[\s\S]*?```", "", stripped)
        stripped = re.sub(r"`[^`\n]+`", "", stripped)
        for match in _LINK_RE.finditer(stripped):
            raw_target = match.group(1).strip().split()[0]
            if (
                not raw_target
                or raw_target.startswith(("#", "http://", "https://", "mailto:", "omp://", "fluent://"))
                or "<" in raw_target
            ):
                continue
            target_no_anchor = unquote(raw_target.split("#", 1)[0])
            if not target_no_anchor:
                continue
            checked += 1
            resolved = (md_file.parent / target_no_anchor).resolve()
            if not resolved.exists():
                broken.append(
                    {
                        "file": md_file.relative_to(ROOT).as_posix(),
                        "target": raw_target,
                    }
                )
    report = {
        "schema_version": 1,
        "tool": "check_markdown_links.py",
        "status": "PASS" if not broken else "FAIL",
        "checked_links": checked,
        "broken_count": len(broken),
        "broken": broken,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not broken else 1


if __name__ == "__main__":
    raise SystemExit(main())
