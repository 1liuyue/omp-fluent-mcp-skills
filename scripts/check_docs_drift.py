"""Static guardrail: detect doc/skill/metadata drift, dead test refs, and orphan src assets."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pyfluent_mcp_compat.catalog import TOOL_CATALOG  # noqa: E402

RETIRED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("retired_simulation_schema", re.compile(r"\b(?:SimulationSpec|RegionalSpec|legacy_spec\.json)\b")),
    ("retired_upgrade_spec", re.compile(r"\bupgrade-spec\b")),
    ("retired_grant_manage", re.compile(r"\bgrant_manage\b")),
    ("retired_admit_task", re.compile(r"\badmit-task\b")),
    ("retired_grant_approve", re.compile(r"\bgrant approve\b")),
    ("retired_oob_env", re.compile(r"\b(?:OMP_FLUENT_REQUIRE_TTY|OMP_FLUENT_APPROVAL_SECRET)\b")),
    ("retired_oob_method", re.compile(r"\b(?:oob-tty|oob-hmac(?:-token)?)\b")),
    ("retired_campaign_symbol", re.compile(r"\b(?:worker_campaign_check|campaign_target|bind_campaign_target)\b")),
    ("retired_test_name", re.compile(r"\btest_p4_mcp_29_tools\b")),
)

TEST_REF_RE = re.compile(r"\btests\.(test_[a-zA-Z0-9_]+)\b")
DOC_EXTENSIONS = {".md", ".json", ".yml", ".yaml"}
ASSET_EXTENSIONS = {".json", ".yaml", ".yml", ".toml"}


def _active_doc_files() -> list[Path]:
    files: list[Path] = []
    for rel in (
        "AGENTS.md",
        "README.md",
        "GLOSSARY.md",
        "benchmarks/prompts/README.md",
        ".omp/runtime/pyfluent-profiles/v242-sp0/official-parity-matrix.json",
    ):
        p = ROOT / rel
        if p.is_file():
            files.append(p)
    for base, dirs, names in (ROOT / "demo").walk():
        if ".runs" in dirs:
            dirs.remove(".runs")
        files.extend(base / name for name in sorted(names) if name.endswith(".md"))
    for directory in ("docs", "skills", ".omp/skills", ".omp/agents"):
        base = ROOT / directory
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix not in DOC_EXTENSIONS:
                continue
            rel_parts = p.relative_to(ROOT).parts
            # Historical phase/rebuild logs are archival, not active user/agent contracts.
            if len(rel_parts) >= 2 and rel_parts[0] == "docs" and rel_parts[1] == "rebuild":
                continue
            files.append(p)
    return files


def check_docs_drift() -> dict[str, object]:
    tool_count = len(TOOL_CATALOG)
    stale_count_re = re.compile(
        r"(?<!\d)(28|29)\s*(?:个\s*(?:专业)?工具|工具|项调用契约|[- ]?(?:flat-)?tools?\b)",
        re.IGNORECASE,
    )
    violations: list[dict[str, object]] = []
    checked_docs = _active_doc_files()

    for path in checked_docs:
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            for rule, pat in RETIRED_PATTERNS:
                if pat.search(line):
                    violations.append({"rule": rule, "file": rel, "line": lineno, "excerpt": line.strip()[:120]})
            if any(int(match[1]) != tool_count for match in stale_count_re.finditer(line)):
                violations.append(
                    {
                        "rule": "stale_tool_count",
                        "file": rel,
                        "line": lineno,
                        "expected_tool_count": tool_count,
                        "excerpt": line.strip()[:120],
                    }
                )
            for match in TEST_REF_RE.finditer(line):
                mod = match.group(1)
                if not (ROOT / "tests" / f"{mod}.py").is_file():
                    violations.append(
                        {"rule": "missing_test_module_ref", "file": rel, "line": lineno, "module": f"tests.{mod}"}
                    )

    # Ensure every non-Python data asset inside src/ is referenced by src/ or scripts/ Python code.
    py_corpus = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for base in (SRC, ROOT / "scripts")
        for p in sorted(base.rglob("*.py"))
        if "__pycache__" not in p.parts
    )
    checked_assets = 0
    for asset in sorted(SRC.rglob("*")):
        if not asset.is_file() or asset.suffix not in ASSET_EXTENSIONS or "__pycache__" in asset.parts:
            continue
        checked_assets += 1
        if asset.name not in py_corpus:
            violations.append(
                {
                    "rule": "orphan_src_asset",
                    "file": asset.relative_to(ROOT).as_posix(),
                    "detail": f"{asset.name} is not referenced by any Python file under src/ or scripts/",
                }
            )

    return {
        "schema_version": 1,
        "tool": "check_docs_drift.py",
        "status": "PASS" if not violations else "FAIL",
        "tool_count": tool_count,
        "checked_docs": len(checked_docs),
        "checked_src_assets": checked_assets,
        "violation_count": len(violations),
        "violations": violations,
    }


def main() -> int:
    report = check_docs_drift()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
