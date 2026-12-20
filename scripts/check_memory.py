"""Static validator for canonical `memory/` cards, regex patterns, and wheel bundling exclusions."""
from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MEMORY_ROOT = ROOT / "memory"
PYPROJECT = ROOT / "pyproject.toml"


def main() -> int:
    from omp_platform.memory import MemoryError, MemoryStore

    violations: list[dict[str, str]] = []

    # 1. Forbid committed static index.json (L0 index must be built dynamically in memory)
    if (MEMORY_ROOT / "index.json").exists():
        violations.append(
            {
                "rule": "M1_no_static_index_json",
                "file": "memory/index.json",
                "detail": "Committed memory/index.json is forbidden; MemoryStore builds L0 dynamically.",
            }
        )

    # 2. Verify pyproject.toml force-include excludes memory/candidates
    if PYPROJECT.is_file():
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
        force_inc = (
            data.get("tool", {})
            .get("hatch", {})
            .get("build", {})
            .get("targets", {})
            .get("wheel", {})
            .get("force-include", {})
        )
        for src_key in force_inc:
            norm = str(src_key).replace("\\", "/")
            if "candidates" in norm:
                violations.append(
                    {
                        "rule": "M2_exclude_candidates_from_wheel",
                        "file": "pyproject.toml",
                        "detail": f"Quarantine folder must not be bundled in wheel: {src_key!r}",
                    }
                )
            elif not (ROOT / norm).exists():
                violations.append(
                    {
                        "rule": "M3_missing_bundled_memory_source",
                        "file": "pyproject.toml",
                        "detail": f"force-include source does not exist: {src_key!r}",
                    }
                )

    # 3. Parse and validate all canonical cards via MemoryStore
    card_count = 0
    pitfall_count = 0
    try:
        store = MemoryStore(MEMORY_ROOT)
        index = store.build_l0_index()
        card_count = len(index)
        for item in index:
            full = store.read_l2(item["id"])
            if full["kind"] == "pitfall":
                pitfall_count += 1
            for field_name in ("symptom_patterns", "code_patterns"):
                for pat in full.get(field_name) or []:
                    try:
                        re.compile(pat)
                    except re.error as exc:
                        violations.append(
                            {
                                "rule": "M4_invalid_regex",
                                "file": item["id"],
                                "detail": f"Invalid regex in {field_name}: {pat!r} ({exc})",
                            }
                        )
    except MemoryError as exc:
        violations.append(
            {
                "rule": f"M0_{exc.code}",
                "file": "memory/",
                "detail": str(exc),
            }
        )

    report = {
        "schema_version": 1,
        "tool": "check_memory.py",
        "status": "PASS" if not violations else "FAIL",
        "canonical_cards": card_count,
        "pitfall_cards": pitfall_count,
        "violation_count": len(violations),
        "violations": violations,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
