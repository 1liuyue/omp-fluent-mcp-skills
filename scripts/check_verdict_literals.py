"""Fail when runtime gate code repeats the canonical verdict vocabulary."""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform import verdicts  # noqa: E402

CRITICAL_FILES = (
    "omp_platform/gate_evaluator.py",
    "omp_platform/human_summary.py",
    "omp_platform/l4a_gate_plan.py",
    "omp_platform/guarded_run.py",
    "omp_platform/step_audit.py",
)
NAMES = {
    verdicts.PASS: "PASS",
    verdicts.EVIDENCE_COMPLETE: "EVIDENCE_COMPLETE",
    verdicts.FAIL: "FAIL",
    verdicts.FAIL_ACCEPTED: "FAIL_ACCEPTED",
    verdicts.UNKNOWN: "UNKNOWN",
    verdicts.NOT_APPLICABLE: "NOT_APPLICABLE",
    verdicts.BLOCKED: "BLOCKED",
}


def check_file(path: Path) -> list[dict[str, object]]:
    problems: list[dict[str, object]] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in NAMES:
            problems.append(
                {
                    "file": str(path),
                    "line": node.lineno,
                    "literal": node.value,
                    "replacement": f"omp_platform.verdicts.{NAMES[node.value]}",
                }
            )
    return problems


def check(root: Path = ROOT) -> list[dict[str, object]]:
    problems = []
    for relative in CRITICAL_FILES:
        problems.extend(check_file(root / relative))
    return problems


def main() -> int:
    problems = check()
    print(json.dumps({"status": "FAIL" if problems else "PASS", "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
