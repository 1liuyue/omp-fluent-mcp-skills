"""Advisory routing for replayed steady stages. Never authorize or start a transient job."""
from collections import Counter
from math import isfinite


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
