"""Check agent-facing documentation against the structures it describes."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.render import figure_acceptance as fa  # noqa: E402
from omp_platform.render import journal_figure_audit as jfa  # noqa: E402


def check_links(root: Path) -> list[str]:
    problems: list[str] = []
    agents = root / "AGENTS.md"
    if agents.is_file():
        for raw in re.findall(r"`(\.omp/skills/[^`]+/SKILL\.md)`", agents.read_text(encoding="utf-8")):
            if not (root / raw).is_file():
                problems.append(f"AGENTS.md -> missing {raw}")
    for skill in sorted((root / ".omp" / "skills").glob("*/SKILL.md")):
        text = skill.read_text(encoding="utf-8")
        for raw in re.findall(r"\[[^]]*\]\(([^)]+)\)", text):
            if "://" in raw or raw.startswith("#"):
                continue
            target = raw.split("#", 1)[0]
            if target and not (skill.parent / target).exists():
                problems.append(f"{skill.relative_to(root)} -> missing {raw}")
    return problems


def check_journal_templates(root: Path) -> list[str]:
    directory = root / ".omp" / "skills" / "journal-figure" / "templates"
    actual: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        try:
            actual.add(str(json.loads(path.read_text(encoding="utf-8"))["archetype"]))
        except (OSError, ValueError, KeyError, TypeError) as error:
            problems = [f"{path.relative_to(root)}: {error}"]
            return problems
    expected = set(fa.ARCHETYPE_ITEMS)
    problems = []
    if actual != expected:
        problems.append(f"journal templates mismatch: missing={sorted(expected - actual)}, extra={sorted(actual - expected)}")
    return problems


def check_journal_standards(root: Path) -> list[str]:
    path = root / ".omp" / "skills" / "journal-figure" / "references" / "journal-standards.md"
    text = path.read_text(encoding="utf-8")
    problems = []
    for archetype, items in fa.ARCHETYPE_ITEMS.items():
        if archetype not in text:
            problems.append(f"journal-standards.md missing archetype {archetype}")
        for item in items:
            if item not in text:
                problems.append(f"journal-standards.md missing acceptance item {item}")
    presets = {"nature": "nature-*", "science": "science-*", "elsevier": "elsevier-*", "asme": "asme-*", "thesis-cn": "thesis-cn"}
    for publisher, prefix in presets.items():
        row = next((line for line in text.splitlines() if line.startswith(f"| `{prefix}`")), "")
        if not row:
            problems.append(f"journal-standards.md missing publisher row {prefix}")
            continue
        numbers = {float(value) for value in re.findall(r"\d+(?:\.\d+)?", row)}
        for key, value in jfa.PUBLISHER_SPECS[publisher].items():
            if float(value) not in numbers:
                problems.append(f"journal-standards.md {prefix} missing {key}={value}")
    for artwork, dpi in jfa.ARTWORK_DPI_FLOORS.items():
        if f">= {int(dpi)} DPI" not in text:
            problems.append(f"journal-standards.md missing {artwork} DPI floor {int(dpi)}")
    return problems


def check_agent_models(root: Path) -> list[str]:
    readme = (root / ".omp" / "agents" / "README.md").read_text(encoding="utf-8")
    table = {
        match.group(1): match.group(2)
        for match in re.finditer(r"^\| `(cfd-[^`]+)` \| `(@[^`]+)`", readme, re.MULTILINE)
    }
    problems = []
    for path in sorted((root / ".omp" / "agents").glob("cfd-*.md")):
        text = path.read_text(encoding="utf-8")
        match = re.search(r"^model:\s*\"?([^\"\n]+)\"?$", text, re.MULTILINE)
        model = match.group(1).strip() if match else None
        if model is None:
            problems.append(f"{path.name} missing model role")
        elif table.get(path.stem) != model:
            problems.append(f"{path.name} model {model!r} != README {table.get(path.stem)!r}")
    return problems


def check_stale_paths(root: Path) -> list[str]:
    problems = []
    path = root / "projects" / "_template" / "runs" / "README.md"
    if path.is_file() and "scripts/run_init.py" in path.read_text(encoding="utf-8"):
        problems.append("projects/_template/runs/README.md references removed scripts/run_init.py")
    return problems


def check_reference_budget(root: Path) -> list[str]:
    path = root / ".omp/skills/fluent-sim-flow/budget.json"
    limits = json.loads(path.read_text(encoding="utf-8"))["limits"]
    references = list((root / ".omp/skills/fluent-sim-flow/references").glob("*.md"))
    lines = sum(len(item.read_text(encoding="utf-8").splitlines()) for item in references)
    size = sum(item.stat().st_size for item in references)
    problems = []
    if lines > limits["max_reference_lines_total"]:
        problems.append(f"workflow references exceed line budget: {lines} > {limits['max_reference_lines_total']}")
    if size > limits["max_reference_bytes_total"]:
        problems.append(f"workflow references exceed byte budget: {size} > {limits['max_reference_bytes_total']}")
    return problems


def check_duplicate_headings(root: Path) -> list[str]:
    path = root / "docs" / "current-flow-sop.md"
    if not path.is_file():
        return []
    headings = re.findall(r"^##[ \t]+(.+?)\r?$", path.read_text(encoding="utf-8"), re.MULTILINE)
    duplicates = sorted({heading for heading in headings if headings.count(heading) > 1})
    return [f"docs/current-flow-sop.md duplicate heading: {heading}" for heading in duplicates]


def check(root: Path = ROOT) -> list[str]:
    problems = []
    for check_fn in (
        check_links,
        check_journal_templates,
        check_journal_standards,
        check_agent_models,
        check_stale_paths,
        check_reference_budget,
        check_duplicate_headings,
    ):
        problems.extend(check_fn(root))
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    problems = check(args.root.resolve())
    print(json.dumps({"status": "FAIL" if problems else "PASS", "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
