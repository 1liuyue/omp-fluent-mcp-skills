"""Dual-suite release verification runner (Suite A: Open-Source CI Gate | Suite B: Licensed Host Gate)."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
for _p in (str(ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from demo.pyfluent_cases import AERO_CATEGORY, AERO_INPUTS, CASE_ORDER, CASE_REL_PATHS, CATEGORY_SLUG

# CI on Windows uses cp1252 by default; reports intentionally contain Chinese
# documentation excerpts. Reconfigure at the process boundary rather than
# stripping evidence from the report.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PYFLUENT_DEMO_CASES: tuple[str, ...] = CASE_REL_PATHS


def _env_with_src(isolated_config: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    s = str(SRC_DIR)
    env["PYTHONPATH"] = s if not env.get("PYTHONPATH") else f"{s}{os.pathsep}{env['PYTHONPATH']}"
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if isolated_config and not env.get("OMP_FLUENT_CONFIG"):
        env["OMP_FLUENT_CONFIG"] = isolated_config
    return env


def _run_cmd(name: str, cmd: list[str], *, env: dict[str, str]) -> dict[str, Any]:
    started = time.perf_counter()
    proc = subprocess.run(cmd, cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace", capture_output=True)
    tail_limit = 600 if proc.returncode == 0 else 4000
    return {
        "gate": name,
        "status": "PASS" if proc.returncode == 0 else "FAIL",
        "returncode": proc.returncode,
        "duration_s": round(time.perf_counter() - started, 3),
        "stdout_tail": proc.stdout[-tail_limit:],
        "stderr_tail": proc.stderr[-tail_limit:],
    }


def run_suite_a(*, workers: int = 0) -> dict[str, Any]:
    """Gate Suite A: PyFluent Demo Open-Source Release Gate (hermetic, parallel, zero Fluent / zero license)."""
    from scripts.check_all import offline_env
    started = time.perf_counter()
    py = sys.executable
    check_cmd = [py, "scripts/check_all.py", "--group", "all"]
    if workers > 0:
        check_cmd.extend(["--workers", str(workers)])

    # Windows redirected temp directories can resolve to a different drive,
    # breaking atomic sibling writes and path confinement in the child gates.
    temp_root = ROOT / "build" if os.name == "nt" else None
    if temp_root:
        temp_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="omp-suite-a-", dir=temp_root) as tmp:
        tmp_path = Path(tmp)
        isolated_cfg = str(tmp_path / "isolated-config.toml")
        walk_dir = tmp_path / "m0-walk"
        env = _env_with_src(isolated_cfg)
        if temp_root:
            env.update(TEMP=tmp, TMP=tmp, TMPDIR=tmp)

        gate_specs: list[tuple[str, list[str]]] = [
            ("git_diff_check", ["git", "diff", "--check"]),
            ("check_all_static_and_unit", check_cmd),
            ("pyfluent_demos_offline_governance", [py, "demo/run_pyfluent_demos.py", "--offline"]),
            ("pyfluent_live_smoke_preflight", [py, "scripts/verify_live_smoke.py"]),
            ("walk_m0_vertical_slice", [py, "-m", "omp_fluent_mcp.cli", "walk-m0", str(walk_dir)]),
        ]
        # The demo unittest and standalone gate both publish the same offline summary.
        # Run those two checks sequentially so their figure manifests cannot collide.
        def run(spec):
            name, command = spec
            with tempfile.TemporaryDirectory(dir=tmp_path, prefix='account-') as home:
                return _run_cmd(name, command, env=offline_env(env, Path(home)))

        with ThreadPoolExecutor(max_workers=len(gate_specs)) as pool:
            gates = list(pool.map(run, [gate_specs[i] for i in (0, 1, 3, 4)]))
        gates.insert(2, run(gate_specs[2]))

    overall = "PASS" if all(g["status"] == "PASS" for g in gates) else "FAIL"
    return {
        "schema_version": 3,
        "suite": "A (PyFluent Demo Open-Source Zero-License Release Gate)",
        "category": CATEGORY_SLUG,
        "categories": [CATEGORY_SLUG, AERO_CATEGORY],
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_s": round(time.perf_counter() - started, 3),
        "status": overall,
        "demo_cases": [*PYFLUENT_DEMO_CASES, *(f"demo/{AERO_CATEGORY}/{case}" for case in AERO_INPUTS)],
        "gates": gates,
    }


def run_suite_b() -> dict[str, Any]:
    """Gate Suite B: Licensed Host Qualification Gate (Fluent 24.2 SP0)."""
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
            "schema_version": 2,
            "suite": "B (Licensed Host Qualification Gate)",
            "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "status": "SKIPPED_HOST_UNAVAILABLE",
            "reason": "Host interpreter lacks ansys-fluent-core or AWP_ROOT242; does not block Suite A open-source release.",
            "doctor_overall": doc["overall"],
            "ansys_v242_root": checks.get("ansys_v242_root"),
            "ansys_fluent_core": checks.get("ansys_fluent_core"),
            "host_profile_lock_exists": prof["exists"],
            "license_policy": "PROBE_PASS governs license readiness; no HashMismatch blocking gate.",
            "pyfluent_demo_cases": list(PYFLUENT_DEMO_CASES),
        }

    return {
        "schema_version": 2,
        "suite": "B (Licensed Host Qualification Gate)",
        "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "READY_FOR_LICENSED_RUN",
        "doctor_overall": doc["overall"],
        "host_profile_lock": prof,
        "license_policy": "PROBE_PASS governs license readiness; no HashMismatch blocking gate.",
        "pyfluent_demo_cases": list(PYFLUENT_DEMO_CASES),
    }


def verify_existing_run(path: Path) -> dict:
    """Replay one explicitly selected, anchored Run without creating or updating it."""
    import sqlite3
    from omp_platform.post.solve_evidence import evidence_check
    from omp_platform.spec_identity import identity_fields
    from omp_platform.store import RunStore, RunStoreError

    row = dict(run=path.as_posix(), verdict="UNKNOWN")
    if not (path / '.evidence' / 'state.db').is_file():
        return dict(row, reason='run_not_found')
    try:
        store = RunStore(path)
        anchor = store.verify_spec_snapshot_integrity()
        if not anchor['ok'] or not anchor['anchored']:
            return dict(row, reason=anchor.get('error_code') or 'unanchored_spec')
        if not (anchor['spec'].get('solution') or {}).get('stages'):
            return dict(row, reason='no_solve_schedule')
        check = evidence_check(store, anchor['spec'])
        balance = check.get('balance', {})
        row.update(verdict=check['verdict'], flux=balance.get('overall_verdict'),
                   reason=check.get('reason') or balance.get('reason'),
                   snapshot_sha256=anchor['snapshot_file_sha256'], **identity_fields(anchor),
                   stages=[{k: s[k] for k in ('stop', 'completed', 'convergence', 'limiter', 'last_checks',
                                               'conservation_scope', 'step_balance_counts') if k in s}
                           for s in check.get('stages', [])])
        if row['verdict'] == 'EVIDENCE-COMPLETE' and not row['stages']:
            row.update(verdict='UNKNOWN', reason='no_replayed_stages')
    except (ValueError, TypeError, LookupError, OSError, ArithmeticError, sqlite3.Error, RunStoreError) as exc:
        row.update(verdict='UNKNOWN', reason=type(exc).__name__)
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run P8 dual-suite release verification gates.")
    parser.add_argument("--suite", choices=("A", "B", "both"), default="A")
    parser.add_argument("--mode", choices=("probe", "verify-existing", "live"), default="probe")
    parser.add_argument("--workers", type=int, default=0, help="Parallel unittest workers for Suite A (0 = auto).")
    parser.add_argument("--run-dir", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    if args.run_dir and (args.mode != 'verify-existing' or args.suite == 'A'):
        parser.error('--run-dir requires --suite B or both with --mode verify-existing')
    if len({p.resolve() for p in args.run_dir}) != len(args.run_dir):
        parser.error('duplicate --run-dir')

    out: dict[str, Any] = {}
    exit_code = 0
    if args.suite in {"A", "both"}:
        out["suite_a"] = run_suite_a(workers=args.workers)
        if out["suite_a"]["status"] != "PASS":
            exit_code = 1
    if args.suite in {"B", "both"}:
        if args.mode == "probe":
            out["suite_b"] = {**run_suite_b(), "mode": "probe", "live_solve": False}
        elif args.run_dir:
            reports = [verify_existing_run(path) for path in args.run_dir]
            complete = all(r['verdict'] == 'EVIDENCE-COMPLETE' for r in reports)
            if not complete:
                exit_code = 1
            out["suite_b"] = dict(mode=args.mode, live_solve=False, results=reports, complete=complete)
        else:
            driver = str(ROOT / "demo" / "run_pyfluent_demos.py")
            jobs = [["--prepare", "all"]] if args.mode == "live" else [["--verify-existing"]]
            reports = []
            for flags in jobs:
                completed = subprocess.run([sys.executable, driver, *flags], cwd=ROOT, env=_env_with_src(),
                                           capture_output=True, text=True)
                if completed.returncode:
                    exit_code = 1
                    failure = {"status": "blocked", "returncode": completed.returncode}
                    if completed.stdout.strip().startswith("{"):
                        failure["result"] = json.loads(completed.stdout)
                    reports.append(failure)
                else:
                    reports.append(json.loads(completed.stdout))
            if args.mode == "live":
                prepared_cases = {r.get("case_id") for rep in reports for r in (rep.get("runs") or [])}
                if len(prepared_cases) != len(CASE_ORDER):
                    exit_code = 1
            out["suite_b"] = {"mode": args.mode, "results": reports}

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
