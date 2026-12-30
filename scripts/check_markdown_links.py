"""Check relative Markdown links across the repository."""
from __future__ import annotations

import json
import re
import hashlib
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


# Preserve exact historical references in immutable design documents only.
# Any edit to a document or any other missing target still fails the check.
_ARCHIVE_LINKS = {
 'phase1-generality-review.md': ('d6be11d9b68ba05da0fbfce04f26e94f3e6b0a1c257c351b53d7247769cbabc4', ['tests/test_phase1_generality.py']),
 'fluent-generality-review-08ab35a.md': ('419db2599816935cfb8f1a9348c5faa09377fe97e87bf8a47946f4ae9279d08d',
                                         ['src/pyfluent_mcp_compat/operation_qualification.py',
                                          'src/omp_platform/tx/regional_spec.py',
                                          'src/omp_platform/tx/simulation_spec.py',
                                          'src/omp_platform/tx/single_fluid.py',
                                          'src/omp_platform/tx/udf.py']),
 'phase8-iteration-study.md': ('81c01fe42174776b4096f8c83172d39c9ef30be7dbc2e21bb8bd679ef0ffc91e',
                               ['src/pyfluent_mcp_compat/backends/steady.py']),
 'phase8-monitor-audit.md': ('fc53fcd5a406b69d6ba6df6aeea24e16112c64b3f06b9091192d82fb8e6a5678',
                             ['src/pyfluent_mcp_compat/backends/steady.py']),
 'v5-universal-architecture-plan.md': ('ce758efad2b1c37a3d047536b68f6fdcb7c765ea94ab72096a493944e7edcc5c',
                                       ['src/omp_platform/tx/simulation_spec.py',
                                        'src/omp_platform/tx/regional_spec.py',
                                        'src/omp_platform/tx/udf.py'])}


def _verified_archive_target(document: Path, text: str, target: Path) -> bool:
    archive = ROOT / "docs/rebuild"
    if not document.is_relative_to(archive) or not target.is_relative_to(ROOT):
        return False
    digest, targets = _ARCHIVE_LINKS.get(document.relative_to(archive).as_posix(), (None, ()))
    return (target.relative_to(ROOT).as_posix() in targets
            and hashlib.sha256(text.encode("utf-8")).hexdigest() == digest)


def main() -> int:
    broken: list[dict[str, str]] = []
    checked = 0
    archive_links = []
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
            if not resolved.exists() and _verified_archive_target(md_file, text, resolved):
                archive_links.append(dict(file=md_file.relative_to(ROOT).as_posix(), target=raw_target,
                                          document_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest()))
            elif not resolved.exists():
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
        "verified_archive_links": archive_links,
        "broken_count": len(broken),
        "broken": broken,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not broken else 1


if __name__ == "__main__":
    raise SystemExit(main())
