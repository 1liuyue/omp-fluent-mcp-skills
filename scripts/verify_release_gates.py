"""Dual-suite release verification runner (Suite A: Open-Source CI Gate | Suite B: Licensed Host Gate)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"

# CI on Windows uses cp1252 by default; reports intentionally contain Chinese
# documentation excerpts. Reconfigure at the process boundary rather than
# stripping evidence from the report.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _env_with_src() -> dict[str, str]:
    env = dict(os.environ)
    s = str(SRC_DIR)
    env["PYTHONPATH"] = s if not env.get("PYTHONPATH") else f"{s}{os.pathsep}{env['PYTHONPATH']}"
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _run_cmd(name: str, cmd: list[str]) -> dict[str, Any]:
    proc = subprocess.run(cmd, cwd=ROOT, env=_env_with_src(), text=True, encoding="utf-8", errors="replace", capture_output=True)
    return {
        "gate": name,
        "status": "PASS" if proc.returncode == 0 else "FAIL",
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-600:],
        "stderr_tail": proc.stderr[-600:],
    }


def run_suite_a() -> dict[str, Any]:
    """Gate Suite A: Open-Source Release Gate (zero Fluent / zero license required)."""
    py = sys.executable
    gates: list[dict[str, Any]] = [
        _run_cmd("git_diff_check", ["git", "diff", "--check"]),
        _run_cmd("check_all_static_and_unit", [py, "scripts/check_all.py", "--group", "all"]),
        _run_cmd("demo_tier_a_offline_6_cases", [py, "demo/run_tier_a.py"]),
    ]

    with tempfile.TemporaryDirectory() as tmp:
        walk_dir = Path(tmp) / "m0-walk"
        gates.append(
            _run_cmd(
                "walk_m0_vertical_slice",
                [py, "-m", "omp_fluent_mcp.cli", "walk-m0", str(walk_dir)],
            )
        )

    overall = "PASS" if all(g["status"] == "PASS" for g in gates) else "FAIL"
    return {
        "schema_version": 1,
        "suite": "A (Open-Source Zero-License Release Gate)",
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": overall,
        "gates": gates,
    }


def run_suite_b() -> dict[str, Any]:
    """Gate Suite B: Licensed Host Qualification Gate (Fluent 24.2 SP0)."""
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    from omp_fluent_mcp.cli import run_doctor
    from pyfluent_mcp_compat.profile import profile_status

    doc = run_doctor()
    checks = {c["name"]: c["status"] for c in doc["checks"]}  # type: ignore[index]
    lock_path = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "profile-lock.json"
    prof = profile_status(lock_path)

    has_fluent_pkg = checks.get("ansys_fluent_core") == "available"
    has_ansys_root = checks.get("ansys_v242_root") == "available"

    if not (has_fluent_pkg and has_ansys_root):
        return {
            "schema_version": 1,
            "suite": "B (Licensed Host Qualification Gate)",
            "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "status": "SKIPPED_HOST_UNAVAILABLE",
            "reason": "Host interpreter lacks ansys-fluent-core or AWP_ROOT242; does not block Suite A open-source release.",
            "doctor_overall": doc["overall"],
            "ansys_v242_root": checks.get("ansys_v242_root"),
            "ansys_fluent_core": checks.get("ansys_fluent_core"),
            "host_profile_lock_exists": prof["exists"],
            "license_policy": "PROBE_PASS governs license readiness; no HashMismatch blocking gate.",
            "tier_b_cases": [
                "demo/tier-b/01-laminar-channel-exact",
                "demo/tier-b/02-mixing-elbow-species",
                "demo/tier-b/03-figures-suite",
            ],
        }

    return {
        "schema_version": 1,
        "suite": "B (Licensed Host Qualification Gate)",
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "READY_FOR_LICENSED_RUN",
        "doctor_overall": doc["overall"],
        "host_profile_lock": prof,
        "license_policy": "PROBE_PASS governs license readiness; no HashMismatch blocking gate.",
        "tier_b_cases": [
            "demo/tier-b/01-laminar-channel-exact",
            "demo/tier-b/02-mixing-elbow-species",
            "demo/tier-b/03-figures-suite",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run P8 dual-suite release verification gates.")
    parser.add_argument("--suite", choices=("A", "B", "both"), default="A")
    parser.add_argument('--mode', choices=('probe', 'verify-existing', 'live'), default='probe')
    parser.add_argument('--run-dir', type=Path, action='append', default=[])
    args = parser.parse_args(argv)

    out: dict[str, Any] = {}
    exit_code = 0
    if args.suite in {"A", "both"}:
        out["suite_a"] = run_suite_a()
        if out["suite_a"]["status"] != "PASS":
            exit_code = 1
    if args.suite in {"B", "both"}:
        if args.mode == 'probe':
            out['suite_b'] = {**run_suite_b(), 'mode': 'probe', 'live_solve': False}
        else:
            driver = str(ROOT / 'demo' / 'run_tier_b.py')
            if args.mode == 'live' and len(set(args.run_dir)) != 2:
                parser.error('Live qualification requires two distinct --run-dir values')
            jobs = [['--live', str(run)] for run in args.run_dir] if args.mode == 'live' else [['--verify-existing']]
            reports = []
            for flags in jobs:
                completed = subprocess.run([sys.executable, driver, *flags], cwd=ROOT, env=_env_with_src(),
                                           capture_output=True, text=True)
                if completed.returncode:
                    exit_code = 1
                    failure = {'status': 'blocked', 'returncode': completed.returncode}
                    if completed.stdout.strip().startswith('{'):
                        failure['result'] = json.loads(completed.stdout)
                    reports.append(failure)
                else:
                    reports.append(json.loads(completed.stdout))
            if args.mode == 'live' and len({r.get('case') for r in reports if r.get('live_solve')}) != 2:
                exit_code = 1
            out['suite_b'] = {'mode': args.mode, 'results': reports}

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
