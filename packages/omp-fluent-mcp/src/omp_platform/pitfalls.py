"""Single-source-of-truth CFD/PyFluent pitfalls registry, matcher, and doc renderer."""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent / "data" / "pitfalls.json"


@dataclass(frozen=True)
class Pitfall:
    id: str
    category: str
    severity: str
    applies_to: tuple[str, ...]
    symptom_patterns: tuple[str, ...]
    code_patterns: tuple[str, ...]
    summary: str
    fix: str
    auto_action: str


def load_pitfalls(path: Path = DEFAULT_REGISTRY_PATH) -> list[Pitfall]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("pitfalls")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"pitfalls registry at {path} must contain a non-empty 'pitfalls' list")
    seen: set[str] = set()
    items: list[Pitfall] = []
    for row in entries:
        pid = str(row["id"])
        if pid in seen:
            raise ValueError(f"duplicate pitfall id: {pid}")
        seen.add(pid)
        items.append(
            Pitfall(
                id=pid,
                category=str(row["category"]),
                severity=str(row["severity"]),
                applies_to=tuple(row.get("applies_to") or ("all",)),
                symptom_patterns=tuple(row.get("symptom_patterns") or ()),
                code_patterns=tuple(row.get("code_patterns") or ()),
                summary=str(row["summary"]),
                fix=str(row["fix"]),
                auto_action=str(row.get("auto_action") or ""),
            )
        )
    return items


def _version_matches(pitfall: Pitfall, version: str | None) -> bool:
    if not version or "all" in pitfall.applies_to:
        return True
    return version.lower() in {v.lower() for v in pitfall.applies_to}


def match_text(
    text: str,
    *,
    mode: str = "symptom",
    version: str | None = None,
    pitfalls: list[Pitfall] | None = None,
) -> list[dict[str, Any]]:
    """Match transcript/error text (mode='symptom') or Python code (mode='code')."""
    registry = pitfalls if pitfalls is not None else load_pitfalls()
    hits: list[dict[str, Any]] = []
    for item in registry:
        if not _version_matches(item, version):
            continue
        patterns = item.symptom_patterns if mode == "symptom" else item.code_patterns
        matched = [pat for pat in patterns if re.search(pat, text, flags=re.IGNORECASE)]
        if matched:
            hits.append(
                {
                    "id": item.id,
                    "category": item.category,
                    "severity": item.severity,
                    "matched_patterns": matched,
                    "summary": item.summary,
                    "fix": item.fix,
                    "auto_action": item.auto_action,
                }
            )
    return hits


def render_markdown_table(pitfalls: list[Pitfall] | None = None) -> str:
    """Render a compact agent-readable Markdown reference table from the single source."""
    registry = pitfalls if pitfalls is not None else load_pitfalls()
    lines = [
        "| ID | Category | Severity | Scope | Summary & Fix |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in registry:
        scope = ", ".join(item.applies_to)
        lines.append(f"| `{item.id}` | {item.category} | {item.severity} | {scope} | {item.summary} **Fix:** {item.fix} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Query or render the CFD pitfalls registry.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    diag = sub.add_parser("diagnose", help="Match transcript or code against known pitfalls")
    diag.add_argument("--file", type=Path, required=True)
    diag.add_argument("--mode", choices=("symptom", "code"), default="symptom")
    diag.add_argument("--version", default=None)
    sub.add_parser("render-doc", help="Render Markdown summary table")
    args = parser.parse_args(argv)
    if args.cmd == "render-doc":
        print(render_markdown_table(), end="")
        return 0
    text = args.file.read_text(encoding="utf-8", errors="replace")
    print(json.dumps({"hits": match_text(text, mode=args.mode, version=args.version)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
