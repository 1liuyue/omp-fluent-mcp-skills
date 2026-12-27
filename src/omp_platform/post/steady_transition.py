"""Advisory routing for replayed steady stages. Never authorize or start a transient job."""
from collections import Counter
from copy import deepcopy
from math import isfinite

from ..jobs.convergence import Convergence


def _replay_interval(rows, spec):
    """Evaluate one independent block of batch endpoints with the platform's joint monitor."""
    monitor = Convergence.from_spec(spec, 0)
    limits = monitor.policy["residual_limits"]
    failures = Counter()
    warnings = Counter()
    imbalance = []
    for row in rows:
        last = row["last"]
        sample = monitor.sample(last["values"], row["fluxes"], row["age_s"], iteration=last["iter"],
                                measurements=row.get("measurements"))
        failures.update(sample["residual_failures"].keys())
        warnings.update(row["pathology"].keys())
        imbalance.append(sample["metrics"]["mass_balance_rel_err"])
    trend = sample["diagnosis"]
    if (not trend["trend_ready"] or trend["first_iteration"] != rows[0]["last"]["iter"]
            or sample["samples"] != len(rows)):
        raise ValueError("inconsistent_replay_interval")
    envelopes = {}
    for name, limit in limits.items():
        series = [r["last"]["values"][name] for r in rows]
        envelopes[name] = dict(minimum=min(series), maximum=max(series), limit=limit,
                               above_limit=failures[name])
    checks = sample["stability"]
    oscillating = trend["evidence"].get("oscillation", {})
    return dict(start=trend["first_iteration"], end=trend["iteration"], samples=len(rows),
                residuals=envelopes, stability=checks, warnings=dict(warnings),
                max_mass_imbalance=max(imbalance),
                mass_failure_batches=sum(x > spec["tolerances"]["mass_balance_rel_tol"] for x in imbalance),
                unstable=sorted(k for k, v in checks.items() if not v["stable"]),
                oscillating_observables=sorted(k for k in oscillating if k in checks),
                signals=trend["signals"])


def review_long_windows(stage, spec):
    """Supplement short stopping windows without modifying the frozen stop or inferring physical time."""
    audit = deepcopy(spec)
    cfg, = audit["solution"]["stages"]
    policy = cfg["monitor"]
    result = dict(advisory_only=True, scope="steady_batch_endpoints", windows=[],
                  recurring_observables=None)
    if policy.get("policy_version") != 3:
        return dict(**result, reason="unsupported_monitor_version")
    stride = policy["batch_iterations"]
    span = 2 * policy["min_span_iterations"]
    count = max(6, 2 * policy["window"], 1 + (span + stride - 1) // stride)
    policy["min_span_iterations"] = (count - 1) * stride
    result.update(required_samples_per_window=count, minimum_span_iterations=policy["min_span_iterations"])
    rows = []
    for row in reversed(stage["batches"]):
        if rows and rows[-1]["last"]["iter"] - row["last"]["iter"] != stride:
            return dict(**result, reason="irregular_sampling")
        rows.append(row)
        if row["window_reset"] or len(rows) == 2 * count:
            break
    if len(rows) != 2 * count:
        return dict(**result, reason="insufficient_uninterrupted_history")
    if rows[0]["last"]["iter"] != stage["last"]["iter"]:
        raise ValueError("unaligned_terminal_iteration")
    rows.reverse()
    windows = [_replay_interval(part, audit) for part in (rows[:count], rows[count:])]
    repeated = set(windows[0]["oscillating_observables"]) & set(windows[1]["oscillating_observables"])
    return dict(result, windows=windows, recurring_observables=sorted(repeated))


def review_transition(stage, observation, policy):
    """Require recurring oscillation of the same engineering quantity in disjoint trend windows."""
    result = dict(advisory_only=True, stop=observation["stop"], blockers=observation["blockers"],
                  requires_new_run_for_transition=True, transient_candidate=False)
    if policy.get("policy_version") != 3:
        return dict(**result, action="insufficient_trend_evidence")
    history = []
    for row in stage["batches"]:
        if row["window_reset"]:
            history.clear()
        history.append(row)
    if not history:
        raise ValueError("missing_transition_history")
    end = history[-1]["last"]["iter"]
    intervals = []
    for row in reversed(history):
        trend = row["diagnosis"]
        if trend["iteration"] != row["last"]["iter"]:
            raise ValueError("unaligned_transition_diagnosis")
        if trend["iteration"] > end:
            continue
        if not trend["trend_ready"]:
            break
        start = trend["first_iteration"]
        if (start < history[0]["last"]["iter"] or start >= trend["iteration"]
                or trend["iteration"] - start < policy["min_span_iterations"]):
            raise ValueError("invalid_trend_interval")
        observed = trend["evidence"].get("oscillation", {})
        names = sorted(name for name in observed if name in row["stability"] and not row["stability"][name]["stable"])
        intervals.append(dict(start=start, end=trend["iteration"], oscillating_observables=names))
        end = start - 1
        if len(intervals) == 2:
            break
    intervals.reverse()
    repeated = (sorted(set(intervals[0]["oscillating_observables"]) &
                       set(intervals[1]["oscillating_observables"])) if len(intervals) == 2 else [])
    recent = [r for r in history if not intervals or r["last"]["iter"] >= intervals[0]["start"]]
    signals = Counter(signal for r in recent for signal in r["diagnosis"]["signals"])
    warnings = Counter(k for r in recent for k in r["pathology"])
    failures = sum(r["balanced"] is not True for r in recent)
    reverse = observation["outlet_backflow_kg_s"]
    if not reverse or any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in reverse.values()):
        raise ValueError("missing_reversal_evidence")
    result.update(windows=intervals, recurring_observables=repeated, signal_batches=dict(signals),
                  warning_batches=dict(warnings), balance_failure_batches=failures,
                  final_reasons=observation["last_checks"]["reasons"])
    if signals["divergence"] or signals["false_convergence"]:
        action = "review_numerical_stability"
    elif warnings or any(reverse.values()):
        action = "review_recent_flow_warnings"
    elif failures or "mass_imbalance" in observation["blockers"]:
        action = "resolve_conservation"
    elif "wall_resolution" in observation["blockers"]:
        action = "review_wall_mesh"
    elif observation["stop"] == "converged":
        action = "retain_monitored_steady_result"
    elif len(intervals) != 2:
        action = "insufficient_trend_evidence"
    elif repeated:
        action = "review_controlled_transient_study"
        result["transient_candidate"] = True
    elif "unstable_observables" in result["final_reasons"]:
        action = "review_unstable_observables"
    else:
        action = "review_steady_iteration_budget"
    return dict(**result, action=action)
