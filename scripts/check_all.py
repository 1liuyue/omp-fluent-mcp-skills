"""Unified workspace self-check runner (--group static|unit|all)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _static_steps(py: str) -> list[tuple[str, list[str]]]:
    return [
        ("architecture", [py, "scripts/check_architecture.py"]),
        ("memory", [py, "scripts/check_memory.py"]),
        ("tool-surface", [py, "scripts/check_tool_surface.py"]),
        ("skills", [py, "scripts/check_skills.py"]),
        ("markdown-links", [py, "scripts/check_markdown_links.py"]),
        ("compileall", [py, "-m", "compileall", "-q", "src", "scripts", "tests"]),
    ]


def _unit_steps(py: str) -> list[tuple[str, list[str]]]:
    return [
        ("unit-tests", [py, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"]),
    ]


def _run_step(name: str, command: list[str]) -> dict[str, Any]:
    started = time.perf_counter()
    env = dict(os.environ)
    src_str = str(ROOT / "src")
    env["PYTHONPATH"] = src_str if not env.get("PYTHONPATH") else f"{src_str}{os.pathsep}{env['PYTHONPATH']}"
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    completed = subprocess.run(command, cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace", capture_output=True)
    elapsed_s = round(time.perf_counter() - started, 3)
    return {
        "name": name,
        "command": command,
        "status": "PASS" if completed.returncode == 0 else "FAIL",
        "returncode": completed.returncode,
        "duration_s": elapsed_s,
        "stdout_tail": completed.stdout[-1500:],
        "stderr_tail": completed.stderr[-1500:],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run omp-rebuild static and unit checks.")
    parser.add_argument("--group", choices=("static", "unit", "all"), default="all")
    args = parser.parse_args(argv)

    py = sys.executable
    steps: list[tuple[str, list[str]]] = []
    if args.group in {"static", "all"}:
        steps.extend(_static_steps(py))
    if args.group in {"unit", "all"}:
        steps.extend(_unit_steps(py))

    results = [_run_step(name, cmd) for name, cmd in steps]
    overall = "PASS" if all(item["status"] == "PASS" for item in results) else "FAIL"
    report = {
        "schema_version": 1,
        "tool": "check_all.py",
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "group": args.group,
        "status": overall,
        "checks": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
