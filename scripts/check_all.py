"""One-command full workspace self-check runner (lint, audit, tests, verify_workspace)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


STATIC_STEPS = frozenset(
    {
        "fluent-sim-flow-lint",
        "agent-docs",
        "verdict-literals",
        "architecture-contracts",
        "runs-audit",
        "layout-audit",
        "config-check",
        "tool-graph",
        "contract-mirrors",
        "compileall",
    }
)


def _check_specs(fast: bool) -> list[tuple[str, list[str]]]:
    py = sys.executable
    verify_cmd = [py, "scripts/verify_workspace.py", "--skip-test-suites"]
    if not fast:
        verify_cmd.append("--mcp-handshake")
    return [
        ("fluent-sim-flow-lint", [py, ".omp/skills/fluent-sim-flow/scripts/lint.py"]),
        ("agent-docs", [py, "scripts/check_agent_docs.py"]),
        ("verdict-literals", [py, "scripts/check_verdict_literals.py"]),
        ("architecture-contracts", [py, "scripts/check_architecture_contracts.py"]),
        ("runs-audit", [py, "scripts/audit_runs.py", "--strict", "--tracked-only"]),
        ("layout-audit", [py, "scripts/audit_runs.py", "layout", "--strict", "--tracked-only"]),
        ("config-check", [py, "scripts/verify_workspace.py", "--structure-only", "--no-input-hashes"]),
        ("contract-mirrors", [py, "scripts/sync_contracts.py"]),
        ("tool-graph", [py, "scripts/tool_graph_validator.py"]),
        (
            "compileall",
            [
                py,
                "-m",
                "compileall",
                "-q",
                "packages/omp-fluent-mcp/src",
                "scripts",
                "tests",
                ".omp/skills/fluent-sim-flow/scripts",
            ],
        ),
        ("skill-tests", [py, "-m", "unittest", "discover", "-s", ".omp/skills/fluent-sim-flow/tests", "-p", "test_*.py"]),
        ("mcp-compat-tests", [py, "-m", "unittest", "discover", "-s", "packages/omp-fluent-mcp/tests", "-p", "test_*.py"]),
        ("root-tests", [py, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"]),
        ("verify-workspace", verify_cmd),
    ]


def _run_step(name: str, command: list[str], cwd: Path) -> dict[str, Any]:
    started = time.perf_counter()
    completed = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    elapsed_s = round(time.perf_counter() - started, 3)
    return {
        "name": name,
        "command": command,
        "status": "PASS" if completed.returncode == 0 else "FAIL",
        "returncode": completed.returncode,
        "duration_s": elapsed_s,
        "stdout_tail": completed.stdout[-2000:],
        "stderr_tail": completed.stderr[-2000:],
    }


def run_all_checks(*, fast: bool = False, group: str = "all", cwd: Path = ROOT) -> dict[str, Any]:
    specs = _check_specs(fast)
    if group == "static":
        specs = [spec for spec in specs if spec[0] in STATIC_STEPS]
    results = [_run_step(name, cmd, cwd) for name, cmd in specs]
    overall = "PASS" if all(item["status"] == "PASS" for item in results) else "FAIL"
    return {
        "schema_version": 1,
        "tool": "check_all.py",
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "fast" if fast else "full",
        "group": group,
        "status": overall,
        "checks": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run all workspace lint, audit, test, and verification checks.")
    parser.add_argument("--fast", action="store_true", help="Skip --mcp-handshake inside verify_workspace.py.")
    parser.add_argument(
        "--group",
        choices=("all", "static"),
        default="all",
        help="'static' runs only the dependency-free checks the pre-commit hook and CI use.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit full JSON report to stdout.")
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON report output path.")
    args = parser.parse_args(argv)

    report = run_all_checks(fast=args.fast, group=args.group, cwd=ROOT)
    if args.out is not None:
        out_path = args.out.expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for item in report["checks"]:
            print(f"[{item['status']}] {item['name']} ({item['duration_s']:.2f}s)")
            if item["status"] != "PASS":
                tail = (item["stderr_tail"] or item["stdout_tail"]).strip()
                if tail:
                    print(tail)
        print(f"OVERALL: {report['status']}")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
