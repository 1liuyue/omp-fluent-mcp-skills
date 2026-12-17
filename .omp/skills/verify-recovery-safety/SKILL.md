---
name: verify-recovery-safety
description: Formally check the bounded recovery state machine in omp_platform.recovery_state_machine. Use after changes to recovery decisions, hard-boundary classification, checkpoint handling, attempt budgets, residual-worsening halts, or recovery event ordering.
---

# Verify recovery safety

## Property and harm

**Property:** automatic numeric recovery never starts without a stable checkpoint, never runs through a hard blocker, never exceeds its attempt budget, and never continues after residual worsening.

**Harm if broken:** the agent can tune relaxation factors or time steps while the real problem is a license failure, invalid mesh, invalid wall resolution, or missing checkpoint, hiding the root cause and corrupting the run record.

## Tool and scope

The check uses a Python standard-library bounded exhaustive verifier that executes the real `evaluate_recovery_step` function. TLA+, Z3, and Hypothesis are not installed in this repository; the target is a small finite decision matrix, so generated execution of the real code is cheaper and more faithful than a hand-written model.

The verifier covers 864 cases:

- transcript classes: healthy, stalled, oscillating, AMG/FPE divergence, license failure, negative cell volume, non-finite continuity;
- wall audit: absent or invalid `y*`;
- checkpoint: absent or `ckpt-100`;
- `max_attempts`: 1, 2, or 3;
- prior attempts: every reachable value from 0 through `max_attempts`;
- checkpoint continuity: absent or `1.0e-3`;
- execution: dry-run, committed without callback, committed with callback.

Assumptions:

- the prior plan is reachable under a fixed budget (`attempts_used <= max_attempts`);
- callbacks are synchronous and return a readback value;
- no concurrent process writes the same run directory;
- the filesystem and event logger succeed.

Not covered: live Fluent behavior, real license checkout, concurrent writers, filesystem failures, physical correctness, unbounded attempt budgets, or lowering `max_attempts` below an already larger stale prior plan.

## Coverage record

- `omp_platform/recovery_state_machine.py`
  - `evaluate_recovery_step`
  - `_next_single_variable_trial`
  - `_record_events`
- `omp_platform/fluent_error_locator.py`
  - `locate_errors`
- `omp_platform/solver_event_logger.py`
  - event records observed through `events.jsonl`
- Last confirmed sync commit: `12d4ed920095960613359080aa4bb25a6d21bc06`
- Covered module SHA-256 at sync: `55a704dd76c1fae2ee0322ad8a52841fd5e99dcc972124192aa11022b497b4a7`

If any covered file changes after the sync commit, treat the verification as stale until it is rerun. Move the sync commit forward only after the verifier and mutation check both describe the new code.

## Run

From the repository root:

```powershell
.venv\Scripts\python.exe .omp\skills\verify-recovery-safety\scripts\verify_recovery.py
```

A passing run prints `status: "PASS"`, `case_count: 864`, and no failures. Runtime is about seven seconds on the recorded workstation.

To prove the check can fail, run:

```powershell
.venv\Scripts\python.exe .omp\skills\verify-recovery-safety\scripts\verify_recovery.py --mutation-check
```

The mutation check removes the no-checkpoint escalation guard in a temporary copy, requires the verifier to reject it with `numeric trial started without a checkpoint`, and deletes the temporary copy.

## Read a failure

- `case` names the exact transcript, checkpoint, budget, baseline, and execution mode.
- `problems` states the violated invariant in the code's nouns.
- A counterexample such as `oscillating/checkpoint=None/...` means the real function allowed a numeric trial without `last_checkpoint`.
- If the failure is a modeling error, fix the verifier's case generation or observation. If it is a product defect, report the counterexample; do not weaken the property or change product code unless asked.

## Update after an intended change

1. Change the covered code.
2. Rerun the normal verifier and inspect every failure.
3. Rerun `--mutation-check`; update its mutation anchor if the guarded code moved.
4. If the state semantics changed intentionally, update the bounded case matrix and invariants explicitly.
5. Only after both checks describe the new code, record the new sync commit and module SHA-256 above.

Use `/maintain-formal-verification-skill` when covered code changed without a corresponding verification update.
