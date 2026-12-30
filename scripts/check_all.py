"""Unified workspace self-check runner (--group static|unit|all) with parallel execution and hermetic config."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# Empirical runtime weights (seconds) for LPT bucket packing of unittest modules.
_HEAVY_TEST_WEIGHTS: dict[str, float] = {
    "test_execution_closure": 95.0,
    "test_execution_races": 75.0,
    "test_pub_checkpoints": 65.0,
    "test_e_workstation": 55.0,
    "test_pub_reports": 45.0,
    "test_usage_bounds": 45.0,
    "test_e_transactions": 40.0,
    "test_e_bounded": 40.0,
    "test_b6_advance": 40.0,
    "test_member_publication": 35.0,
    "test_cad_domains": 35.0,
    "test_e_control": 35.0,
    "test_e_recovery": 35.0,
    "test_e_windows": 35.0,
    "test_pub_import": 30.0,
    "test_pub_projections": 30.0,
    "test_d_runtime_traces": 30.0,
    "test_c_protocol": 30.0,
    "test_skill_tool_examples": 28.0,
    "test_p6_viz_and_demos": 28.0,
    "test_memory_recall": 26.0,
    "test_d_distribution": 25.0,
    "test_pub_core": 22.0,
    "test_regional_meshing": 21.0,
    "test_mcp_surface_and_hardening": 18.0,
    "test_publication": 16.0,
    "test_c_skills": 15.0,
    "test_memory_feedback": 12.5,
    "test_m0_vertical_slice": 11.5,
    "test_project_transactions": 8.0,
    "test_m1_steady": 7.0,
}

_RAN_RE = re.compile(r"Ran (\d+) tests? in")
_SKIP_RE = re.compile(r"skipped=(\d+)")


def _static_steps(py: str) -> list[tuple[str, list[str]]]:
    return [
        ("architecture", [py, "scripts/check_architecture.py"]),
        ("memory", [py, "scripts/check_memory.py"]),
        ("tool-surface", [py, "scripts/check_tool_surface.py"]),
        ("docs-drift", [py, "scripts/check_docs_drift.py"]),
        ("skills", [py, "scripts/check_skills.py"]),
        ("markdown-links", [py, "scripts/check_markdown_links.py"]),
        ("compileall", [py, "-m", "compileall", "-q", "src", "scripts", "tests"]),
    ]


def _auto_workers() -> int:
    # Windows spawn imports the entire SDK in each child. Leave capacity
    # for the subprocesses used by the integration and recovery tests.
    cpu_cap = min(2 if sys.platform == "win32" else 4, os.cpu_count() or 1)
    try:
        import psutil

        avail_gb = psutil.virtual_memory().available / 1e9
        if avail_gb < 4.5:
            return min(cpu_cap, 2)
        if avail_gb < 6.0:
            return min(cpu_cap, 3)
    except Exception:  # noqa: BLE001
        pass
    return cpu_cap


def _make_env(isolated_config: str | None, *, skip_demo_subtest: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    src_str = str(ROOT / "src")
    env["PYTHONPATH"] = src_str if not env.get("PYTHONPATH") else f"{src_str}{os.pathsep}{env['PYTHONPATH']}"
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if isolated_config and not env.get("OMP_FLUENT_CONFIG"):
        env["OMP_FLUENT_CONFIG"] = isolated_config
    if skip_demo_subtest:
        env["OMP_SKIP_DEMO_SUBTEST"] = "1"
    return env


def offline_env(env: dict[str, str], account: Path) -> dict[str, str]:
    """Give each offline process group a test-only account, shared by its children."""
    bootstrap = ROOT / 'tests' / '_offline'
    if not (bootstrap / 'sitecustomize.py').is_file():
        raise RuntimeError('missing offline workstation fixture')
    path = os.pathsep.join((str(bootstrap), str(ROOT), env['PYTHONPATH']))
    return dict(env, PYTHONPATH=path, OMP_OFFLINE_TEST_ACCOUNT=str(account.resolve(strict=True)))


def _run_step(name: str, command: list[str], env: dict[str, str]) -> dict[str, Any]:
    started = time.perf_counter()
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
        **({"failed_tests": re.findall(r"^(?:ERROR|FAIL): (\w+)", completed.stderr, re.MULTILINE)}
           if completed.returncode else {}),
    }


def _partition_test_modules(workers: int) -> list[list[str]]:
    modules = sorted(p.stem for p in (ROOT / "tests").glob("test_*.py"))
    if workers <= 1 or len(modules) <= 1:
        return [[f"tests.{m}" for m in modules]] if modules else []
    n_buckets = min(workers, len(modules))
    buckets: list[list[str]] = [[] for _ in range(n_buckets)]
    loads = [0.0] * n_buckets
    weighted = sorted(modules, key=lambda m: (-_HEAVY_TEST_WEIGHTS.get(m, 2.5), m))
    for mod in weighted:
        idx = min(range(n_buckets), key=lambda i: loads[i])
        buckets[idx].append(f"tests.{mod}")
        loads[idx] += _HEAVY_TEST_WEIGHTS.get(mod, 2.5)
    return [b for b in buckets if b]


def _run_unit_tests(py: str, env: dict[str, str], workers: int) -> dict[str, Any]:
    started = time.perf_counter()
    buckets = _partition_test_modules(workers)
    def run(name, args):
        with tempfile.TemporaryDirectory(prefix='omp-unit-') as home:
            return _run_step(name, [py, '-m', 'unittest', *args], offline_env(env, Path(home)))

    if len(buckets) <= 1:
        return run('unit-tests', ['discover', '-s', 'tests', '-p', 'test_*.py'])

    def _run_bucket(idx_and_mods: tuple[int, list[str]]) -> dict[str, Any]:
        idx, mods = idx_and_mods
        return run(f'unit-bucket-{idx}', mods)

    # Gmsh reserves host memory. Stdio and worker handshakes have hard
    # handshake deadlines. Run them outside the competing worker pool, keeping
    # the same environment, deadlines, assertions and return-code aggregation.
    exclusive = {
        "tests.test_regional_meshing", "tests.test_c_skills", "tests.test_c_protocol",
        "tests.test_d_runtime_traces", "tests.test_e_control", "tests.test_e_recovery",
        "tests.test_e_windows", "tests.test_member_publication",
    }
    isolated = sorted(mod for group in buckets for mod in group if mod in exclusive)
    concurrent = [[mod for mod in group if mod not in exclusive] for group in buckets]
    bucket_results = [run("unit-subprocesses", isolated)] if isolated else []
    with ThreadPoolExecutor(max_workers=len(buckets)) as pool:
        groups = (group for group in concurrent if group)
        bucket_results.extend(pool.map(_run_bucket, enumerate(groups, 1)))

    total_tests = 0
    total_skipped = 0
    for br in bucket_results:
        combined = f"{br['stdout_tail']}\n{br['stderr_tail']}"
        m_ran = _RAN_RE.search(combined)
        if m_ran:
            total_tests += int(m_ran.group(1))
        m_skip = _SKIP_RE.search(combined)
        if m_skip:
            total_skipped += int(m_skip.group(1))

    failed = [br for br in bucket_results if br["status"] != "PASS"]
    elapsed_s = round(time.perf_counter() - started, 3)
    tail = (
        f"Parallel unittest ({len(buckets)} workers): Ran {total_tests} tests in {elapsed_s:.3f}s"
        + (f" (skipped={total_skipped})" if total_skipped else "")
    )
    if failed:
        fail_snippets = "\n".join(f"[{br['name']} rc={br['returncode']}]\n{br['stderr_tail'][-1500:]}" for br in failed)
        cases = sorted({case for br in failed for case in br.get("failed_tests", [])})
        stderr_tail = (fail_snippets + "\nFailed tests: " + ", ".join(cases))[-4000:]
    else:
        stderr_tail = ""
    return {
        "name": "unit-tests",
        "status": "PASS" if not failed else "FAIL",
        "returncode": 0 if not failed else failed[0]["returncode"],
        "duration_s": elapsed_s,
        "workers": len(buckets),
        "tests_run": total_tests,
        "skipped": total_skipped,
        "buckets": [{"name": br["name"], "status": br["status"], "duration_s": br["duration_s"]} for br in bucket_results],
        "stdout_tail": tail,
        "stderr_tail": stderr_tail,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run omp-rebuild static and unit checks.")
    parser.add_argument("--group", choices=("static", "unit", "all"), default="all")
    parser.add_argument("--workers", type=int, default=0, help="Parallel unittest workers (0 = automatic, capped at 2 on Windows and 4 elsewhere).")
    parser.add_argument(
        "--skip-demo-subtest",
        action="store_true",
        help="Skip test_p6_viz_and_demos subprocess demo rerun when Suite A runs it as a dedicated gate.",
    )
    args = parser.parse_args(argv)

    py = sys.executable
    workers = args.workers if args.workers > 0 else _auto_workers()
    started_all = time.perf_counter()
    results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="omp-check-") as tmp:
        isolated_cfg = str(Path(tmp) / "isolated-config.toml")
        env = _make_env(isolated_cfg, skip_demo_subtest=args.skip_demo_subtest)

        if args.group in {"static", "all"}:
            static_specs = _static_steps(py)
            with ThreadPoolExecutor(max_workers=len(static_specs)) as pool:
                results.extend(pool.map(lambda item: _run_step(item[0], item[1], env), static_specs))
        if args.group in {"unit", "all"}:
            results.append(_run_unit_tests(py, env, workers))

    overall = "PASS" if all(item["status"] == "PASS" for item in results) else "FAIL"
    report = {
        "schema_version": 2,
        "tool": "check_all.py",
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "group": args.group,
        "workers": workers,
        "duration_s": round(time.perf_counter() - started_all, 3),
        "status": overall,
        "checks": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
