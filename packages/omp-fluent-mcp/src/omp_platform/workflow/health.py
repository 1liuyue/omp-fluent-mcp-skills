"""Steady-state evidence checks on caller-supplied, consecutive samples."""
from __future__ import annotations

import math
from statistics import fmean


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def positive(value, key):
    if not number(value) or value <= 0:
        raise ValueError(f"{key} must be positive and finite")
    return value


def integer(value, key, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    return value


def validate_criteria(criteria):
    for group in ("residuals", "monitors"):
        limits = criteria.get(group)
        if not isinstance(limits, dict) or not limits:
            raise ValueError(f"declare all active {group} and their limits")
        for key, value in limits.items():
            if not key.strip():
                raise ValueError("empty metric name")
            positive(value, key)
    for key in ("mass_relative_error", "energy_relative_error"):
        if key in criteria or key.startswith("mass"):
            positive(criteria.get(key), key)
    integer(criteria.get("window"), "window", 2)
    integer(criteria.get("windows"), "windows")
    integer(criteria.get("stride", 1), "stride")


def balance(inlet, outlet):
    """Signed in/out, with positive inflow. Undefined at zero throughput."""
    if inlet is None or outlet is None:
        return "UNKNOWN", None
    if not number(inlet) or not number(outlet) or inlet <= 0 or outlet >= 0:
        return "INVALID", None
    return "MEASURED", abs(inlet + outlet) / (0.5 * inlet - 0.5 * outlet)


def simulation_health(*, criteria, samples, iteration, time_model="steady"):
    validate_criteria(criteria)
    integer(iteration, "iteration", 0)
    width, count = criteria["window"], criteria["windows"]
    stride = criteria.get("stride", 1)
    if not isinstance(samples, list):
        raise ValueError("samples must be an ordered list")
    result = dict(status="ok", overall="UNKNOWN", iteration=iteration, checks={},
                  source="supplied-samples", required_samples=width * count,
                  recommended_next_action="collect_fresh_evidence")
    if time_model != "steady":
        return {**result, "reason": "transient requires a separate statistical and time-step audit"}
    tail = samples[-width * count:]
    if len(tail) < width * count:
        return {**result, "reason": "short_history"}
    for idx, row in enumerate(reversed(tail)):
        seq = row.get("iteration")
        if type(seq) is not int or seq < 0 or seq != iteration - idx * stride:
            return {**result, "reason": "stale_or_discontinuous_history"}
    checks = result["checks"]
    for group in ("residuals", "monitors"):
        for key, limit in criteria[group].items():
            values = [row.get(group, {}).get(key) for row in tail]
            metric = None
            if any(v is not None and not number(v) for v in values):
                state = "INVALID"
            elif group == "residuals" and any(v is not None and v < 0 for v in values):
                state = "INVALID"
            elif None in values:
                state = "UNKNOWN"
            elif group == "residuals":
                metric = max(values)
                state = "MET" if metric <= limit else "UNMET"
            else:
                # Test both within-window variation and drift across all windows.
                windows = [values[i:i+width] for i in range(0, len(values), width)]
                windows.append(values)
                ratios = [(max(w) - min(w)) / abs(fmean(w)) for w in windows if fmean(w)]
                state = "UNKNOWN"
                if len(ratios) == len(windows):
                    metric = max(ratios)
                    state = "MET" if metric <= limit else "UNMET"
            if metric is not None and not number(metric):
                state, metric = "INVALID", None
            checks[f"{group}.{key}"] = dict(status=state, value=metric, limit=limit)
    for kind, unit in (("mass", "kg_s"), ("energy", "W")):
        limit = criteria.get(kind + "_relative_error")
        if limit is None:
            continue
        pairs = [balance(r.get(f"{kind}_in_{unit}"), r.get(f"{kind}_out_{unit}")) for r in tail]
        missing = {s for s, v in pairs if v is None}
        worst = None
        if missing:
            state = "INVALID" if "INVALID" in missing else "UNKNOWN"
        else:
            worst = max(v for _, v in pairs)
            state = "MET" if worst <= limit else "UNMET"
        checks[kind] = dict(status=state, value=worst, limit=limit)
    states = {c["status"] for c in checks.values()}
    for state, action in (("INVALID", "stop_and_diagnose"), ("UNKNOWN", "collect_fresh_evidence"),
                          ("UNMET", "review_budget_and_trend"), ("MET", "verify_independently")):
        if state in states:
            return {**result, "overall": state, "recommended_next_action": action}


def convergence_report(**kwargs):
    health = simulation_health(**kwargs)
    return {**health, "outstanding": [name for name, check in health["checks"].items()
                                     if check["status"] != "MET"],
            "definition": "max residual, relative peak-to-peak / |mean|, signed net / mean absolute flux",
            "scope": "provided steady history only, no physical signoff"}
