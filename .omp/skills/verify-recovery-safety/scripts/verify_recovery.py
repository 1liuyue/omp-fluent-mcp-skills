#!/usr/bin/env python3
"""Bounded exhaustive verification of the real recovery state machine."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[4]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
SCRIPTS = PKG_SRC / "omp_platform"
DEFAULT_MODULE = SCRIPTS / "recovery_state_machine.py"

HEALTHY = """iter continuity x-velocity
""" + "\n".join(f"{100 + i} {1e-3 / (i + 1):.3e} 1.0e-05" for i in range(12)) + "\n"

STALLED = """iter continuity x-velocity
""" + "\n".join(f"{100 + i} 5.0e-3 1.0e-4" for i in range(12)) + "\n"

OSCILLATING = """iter continuity x-velocity k omega
100 2.0e-03 1.0e-04 1.0e-04 1.0e-04
101 3.2e-03 1.0e-04 1.0e-04 1.0e-04
102 1.8e-03 1.0e-04 1.0e-04 1.0e-04
103 3.4e-03 1.0e-04 1.0e-04 1.0e-04
104 1.9e-03 1.0e-04 1.0e-04 1.0e-04
105 3.6e-03 1.0e-04 1.0e-04 1.0e-04
106 2.1e-03 1.0e-04 1.0e-04 1.0e-04
"""

AMG = "AMG divergence: solve failed\n" + OSCILLATING
LICENSE = "Ansys License Manager Error: No such feature exists\n" + OSCILLATING
NEGATIVE_VOLUME = "Error: negative cell volume detected\n" + OSCILLATING
NONFINITE = """iter continuity x-velocity
100 2.0e-03 1.0e-04
101 3.2e-03 1.0e-04
102 1.8e-03 1.0e-04
103 3.4e-03 1.0e-04
104 1.9e-03 1.0e-04
105 3.6e-03 1.0e-04
106 1.#QNAN 1.0e-04
"""

TRANSCRIPTS = {
    "healthy": HEALTHY,
    "stalled": STALLED,
    "oscillating": OSCILLATING,
    "amg": AMG,
    "license": LICENSE,
    "negative-volume": NEGATIVE_VOLUME,
    "nonfinite": NONFINITE,
}


@dataclass(frozen=True)
class Case:
    name: str
    transcript: str
    wall: dict[str, float] | None
    checkpoint: str | None
    attempts: int
    max_attempts: int
    baseline: float | None
    dry_run: bool
    callback: bool


def _cases() -> list[Case]:
    cases: list[Case] = []
    execution_modes = ((True, False), (False, False), (False, True))
    for transcript_name in ("healthy", "stalled", "oscillating", "amg", "nonfinite"):
        for checkpoint in (None, "ckpt-100"):
            for max_attempts in (1, 2, 3):
                for attempts in range(max_attempts + 1):
                    for baseline in (None, 1.0e-3):
                        for dry_run, callback in execution_modes:
                            cases.append(Case(
                                f"{transcript_name}/checkpoint={checkpoint}/attempts={attempts}/max={max_attempts}/baseline={baseline}/dry={dry_run}/callback={callback}",
                                TRANSCRIPTS[transcript_name],
                                None,
                                checkpoint,
                                attempts,
                                max_attempts,
                                baseline,
                                dry_run,
                                callback,
                            ))
    for transcript_name in ("license", "negative-volume"):
        for checkpoint in (None, "ckpt-100"):
            for max_attempts in (1, 2, 3):
                for attempts in range(max_attempts + 1):
                    for baseline in (None, 1.0e-3):
                        for dry_run, callback in execution_modes:
                            cases.append(Case(
                                f"{transcript_name}/checkpoint={checkpoint}/attempts={attempts}/max={max_attempts}/baseline={baseline}/dry={dry_run}/callback={callback}",
                                TRANSCRIPTS[transcript_name],
                                None,
                                checkpoint,
                                attempts,
                                max_attempts,
                                baseline,
                                dry_run,
                                callback,
                            ))
    for checkpoint in (None, "ckpt-100"):
        for max_attempts in (1, 2, 3):
            for attempts in range(max_attempts + 1):
                for baseline in (None, 1.0e-3):
                    for dry_run, callback in execution_modes:
                        cases.append(Case(
                            f"invalid-wall/checkpoint={checkpoint}/attempts={attempts}/max={max_attempts}/baseline={baseline}/dry={dry_run}/callback={callback}",
                            OSCILLATING,
                            {"min": 5.0, "max": 600.0},
                            checkpoint,
                            attempts,
                            max_attempts,
                            baseline,
                            dry_run,
                            callback,
                        ))
    return cases


def _load_module(path: Path) -> Any:
    if str(PKG_SRC) not in sys.path:
        sys.path.insert(0, str(PKG_SRC))
    spec = importlib.util.spec_from_file_location("recovery_state_machine_under_test", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["recovery_state_machine_under_test"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop("recovery_state_machine_under_test", None)
        raise
    return module


def _events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _check_case(module: Any, case: Case, root: Path) -> list[str]:
    case_dir = root / "case"
    if case_dir.exists():
        shutil.rmtree(case_dir)
    (case_dir / "derived").mkdir(parents=True)
    transcript = case_dir / "fluent.trn"
    transcript.write_text(case.transcript, encoding="utf-8")
    wall_path = None
    if case.wall is not None:
        wall_path = case_dir / "wall.json"
        wall_path.write_text(json.dumps(case.wall), encoding="utf-8")
    prior = {
        "attempts_used": case.attempts,
        "history": [],
        "checkpoint_continuity": case.baseline,
    }
    (case_dir / "derived" / "recovery_plan.json").write_text(json.dumps(prior), encoding="utf-8")
    callback_calls: list[dict[str, Any]] = []

    def callback(trial: dict[str, Any]) -> dict[str, Any]:
        callback_calls.append(dict(trial))
        return {"readback": trial.get("after")}

    result = module.evaluate_recovery_step(
        case_dir,
        transcript,
        last_checkpoint=case.checkpoint,
        current_iter=850,
        current_urf_p=0.30,
        current_urf_m=0.70,
        current_dt_s=0.02,
        checkpoint_continuity=case.baseline,
        continuity_target=1.0e-4,
        max_attempts=case.max_attempts,
        wall_json=wall_path,
        dry_run=case.dry_run,
        write_plan=False,
        apply_callback=callback if case.callback else None,
    )
    events_path = case_dir / "events.jsonl"
    events = _events(events_path)
    problems: list[str] = []

    hard_boundary = case.name.startswith("license/") or case.name.startswith("negative-volume/") or case.name.startswith("invalid-wall/")
    if hard_boundary:
        if result["state"] != module.ESCALATE_HUMAN:
            problems.append(f"hard boundary produced {result['state']}")
        if result.get("trial") is not None:
            problems.append("hard boundary produced a numeric trial")
        if events:
            problems.append("hard boundary wrote recovery events")
        if callback_calls:
            problems.append("hard boundary invoked the apply callback")

    if result["state"] == module.ROLLBACK_AND_TUNE:
        if not case.checkpoint:
            problems.append("numeric trial started without a checkpoint")
        if result.get("rollback_to") != case.checkpoint:
            problems.append("numeric trial rollback target differs from the checkpoint")
        if not isinstance(result.get("trial"), dict):
            problems.append("numeric trial state has no trial")
        elif result["trial"].get("convergence_claim_allowed") is not False:
            problems.append("numeric trial allowed a convergence claim")
        expected_attempts = case.attempts + (0 if case.dry_run else 1)
        if result.get("attempts_used") != expected_attempts:
            problems.append(f"attempts_used={result.get('attempts_used')} expected {expected_attempts}")
        if case.dry_run:
            if events:
                problems.append("dry-run wrote recovery events")
            if callback_calls:
                problems.append("dry-run invoked the apply callback")
        else:
            if not events:
                problems.append("committed numeric trial wrote no events")
            elif events[0].get("action") != "checkpoint_rollback":
                problems.append("committed numeric trial did not record checkpoint rollback first")
            if case.callback and len(callback_calls) != 1:
                problems.append(f"apply callback count={len(callback_calls)} expected 1")
    else:
        if result.get("trial") is not None:
            problems.append(f"non-trial state {result['state']} exposed a trial")
        if callback_calls:
            problems.append(f"non-trial state {result['state']} invoked the apply callback")
        if events:
            problems.append(f"non-trial state {result['state']} wrote recovery events")
        if result.get("attempts_used") != case.attempts:
            problems.append(f"non-trial state changed attempts_used to {result.get('attempts_used')}")

    if result.get("attempts_used", 0) > case.max_attempts:
        problems.append("attempt budget exceeded")
    if result["state"] == module.HALTED_BUDGET_EXHAUSTED and case.attempts < case.max_attempts:
        problems.append("budget halt occurred before the budget was exhausted")
    if result["state"] == module.HALTED_RESIDUAL_WORSENED:
        if case.attempts < 1:
            problems.append("residual-worsened halt occurred before any trial")
        if result.get("rollback_to") != case.checkpoint:
            problems.append("residual-worsened halt did not retain the checkpoint")

    expected_human = result["state"] in {
        module.ESCALATE_HUMAN,
        module.REVISE_SCHEME,
        module.HALTED_BUDGET_EXHAUSTED,
        module.HALTED_RESIDUAL_WORSENED,
    }
    if result.get("human_review_required") is not expected_human:
        problems.append("human_review_required disagrees with the state")
    return problems


def verify(module_path: Path, *, stop_on_first: bool = False) -> dict[str, Any]:
    module = _load_module(module_path)
    cases = _cases()
    failures: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="omp-recovery-verify-") as tmp:
        root = Path(tmp)
        for case in cases:
            problems = _check_case(module, case, root)
            if problems:
                failures.append({"case": case.name, "problems": problems})
                if stop_on_first:
                    break
    return {
        "schema_version": 1,
        "tool": "verify-recovery-safety",
        "module": str(module_path),
        "module_sha256": hashlib.sha256(module_path.read_bytes()).hexdigest(),
        "case_count": len(cases),
        "executed_case_count": len(failures) if stop_on_first and failures else len(cases),
        "status": "FAIL" if failures else "PASS",
        "failures": failures,
    }


def mutation_check(module_path: Path) -> dict[str, Any]:
    source = module_path.read_text(encoding="utf-8")
    needle = '''        if not last_checkpoint:
            state = ESCALATE_HUMAN
            reason = "no_stable_checkpoint"
'''
    if needle not in source:
        return {"status": "ERROR", "reason": "mutation anchor not found"}
    broken = source.replace(needle, '''        if False:
            state = ESCALATE_HUMAN
            reason = "no_stable_checkpoint"
''', 1)
    with tempfile.TemporaryDirectory(prefix="omp-recovery-mutation-") as directory:
        broken_path = Path(directory) / "_recovery_state_machine_mutation.py"
        broken_path.write_text(broken, encoding="utf-8")
        report = verify(broken_path, stop_on_first=True)
    caught = report["status"] == "FAIL" and any(
        "without a checkpoint" in problem
        for failure in report["failures"]
        for problem in failure["problems"]
    )
    return {
        "status": "PASS" if caught else "FAIL",
        "mutation": "removed the no-checkpoint escalation guard",
        "mutation_report": report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", type=Path, default=DEFAULT_MODULE)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--mutation-check", action="store_true")
    args = parser.parse_args(argv)
    if args.mutation_check:
        result = mutation_check(args.module)
    else:
        result = verify(args.module)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
