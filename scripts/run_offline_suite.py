"""One-command offline regression & governance health suite (P1-3).

Runs all offline unit test suites plus repository governance gates
(``lint.py``, ``audit_runs.py``, ``tool_graph_validator.py``) without requiring
an Ansys Fluent session or license.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

FAST_OFFLINE_TEST_MODULES = [
    "tests.test_caption_pipeline",
    "tests.test_fluent_error_locator",
    "tests.test_phase_ab_publication_and_gci",
    "tests.test_section_velocity_ops",
    "tests.test_sim_dashboard",
    "tests.test_tool_graph",
    "tests.test_runs_hygiene",
    "tests.test_viz_distribution",
    "tests.test_viz_scene",
    "tests.test_figure_composer",
    "tests.test_journal_figure_audit",
    "tests.test_animation_worker",
]


def _run_step(name: str, cmd: list[str], timeout_s: int = 90) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=False, timeout=timeout_s)
        rc = proc.returncode
        out = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-4:]
    except subprocess.TimeoutExpired:
        rc = 124
        out = [f"TIMEOUT after {timeout_s}s"]
    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "name": name,
        "ok": rc == 0,
        "returncode": rc,
        "elapsed_s": elapsed,
        "tail": out,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline regression and repository governance suite.")
    parser.add_argument("--all", action="store_true", help="Discover all tests under tests/ (may include slow/stdio tests)")
    args = parser.parse_args()

    py = sys.executable
    unit_cmd = (
        [py, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"]
        if args.all
        else [py, "-m", "unittest", *FAST_OFFLINE_TEST_MODULES]
    )
    steps = [
        ("offline_unit_tests", unit_cmd),
        (
            "mcp_sync_tests",
            [py, "-m", "unittest", "discover", "-s", "packages/omp-fluent-mcp/tests", "-t", "packages/omp-fluent-mcp/tests", "-p", "test_*runner*.py"],
        ),
        (
            "mcp_diagnostics_sync_tests",
            [py, "-m", "unittest", "discover", "-s", "packages/omp-fluent-mcp/tests", "-t", "packages/omp-fluent-mcp/tests", "-p", "test_diagnostics_sync.py"],
        ),
        ("skill_lint", [py, ".omp/skills/fluent-sim-flow/scripts/lint.py"]),
        ("runs_audit", [py, "scripts/audit_runs.py"]),
        ("tool_graph_validator", [py, "scripts/tool_graph_validator.py"]),
    ]
    results = [_run_step(name, cmd) for name, cmd in steps]
    all_ok = all(r["ok"] for r in results)
    summary = {
        "status": "PASS" if all_ok else "FAIL",
        "passed": sum(1 for r in results if r["ok"]),
        "total": len(results),
        "steps": results,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
