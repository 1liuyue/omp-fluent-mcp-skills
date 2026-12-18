"""Check relative Markdown links in an extracted distribution directory."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote

LINK = re.compile(r"(?:!\[[^\]]*\]|\[[^\]]+\])\(\s*(<[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
FENCE = re.compile(r"^\s*(```|~~~)")
WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")
URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _without_fences(text: str) -> str:
    """Blank fenced lines while preserving line numbers."""
    inside = False
    kept = []
    for line in text.splitlines():
        if FENCE.match(line):
            inside = not inside
            kept.append("")
        else:
            kept.append("" if inside else line)
    return "\n".join(kept)


def _target(raw: str) -> str:
    value = raw.strip()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1]
    return unquote(value.split("#", 1)[0].split("?", 1)[0]).strip()


def find_broken_links(root: Path) -> list[str]:
    root = root.resolve()
    broken: list[str] = []
    for page in sorted(root.rglob("*.md")):
        parts = page.relative_to(root).parts
        if any(part in {".venv", "site-packages", "__pycache__"} for part in parts):
            continue
        text = _without_fences(page.read_text(encoding="utf-8"))
        for match in LINK.finditer(text):
            target = _target(match.group(1))
            if not target or target.startswith("#"):
                continue
            if WINDOWS_ABSOLUTE.match(target):
                broken.append(f"{page.relative_to(root)}:{text.count(chr(10), 0, match.start()) + 1}: absolute path {target}")
                continue
            if URI.match(target):
                continue
            destination = (page.parent / target).resolve()
            try:
                destination.relative_to(root)
            except ValueError:
                broken.append(f"{page.relative_to(root)}:{text.count(chr(10), 0, match.start()) + 1}: escapes root {target}")
                continue
            if not destination.exists():
                broken.append(f"{page.relative_to(root)}:{text.count(chr(10), 0, match.start()) + 1}: missing {target}")
    return broken


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="extracted distribution directory")
    args = parser.parse_args(argv)
    broken = find_broken_links(args.root)
    for item in broken:
        print("BROKEN " + item)
    if broken:
        print(f"FAILED: {len(broken)} missing relative Markdown target(s)", file=sys.stderr)
        return 1
    print(f"OK: relative Markdown links resolve under {args.root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
