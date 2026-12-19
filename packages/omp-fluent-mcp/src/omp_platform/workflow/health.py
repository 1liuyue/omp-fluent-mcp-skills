"""Steady-state evidence checks on caller-supplied, consecutive samples."""
from __future__ import annotations

import math
from statistics import fmean

_MONITOR_SPEC_KEYS = frozenset({"rel_tol", "abs_tol", "reference_scale", "unit"})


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


def _normalize_monitor_spec(key, value):
    if isinstance(value, dict):
        unknown = set(value) - _MONITOR_SPEC_KEYS
        if unknown:
            raise ValueError(
                f"monitor {key} has unknown criteria keys: {sorted(unknown)}"
            )
        rel_tol = value.get("rel_tol")
        abs_tol = value.get("abs_tol")
        reference_scale = value.get("reference_scale")
        unit = value.get("unit")
        if rel_tol is not None:
            positive(rel_tol, f"{key}.rel_tol")
        if abs_tol is not None and (not number(abs_tol) or abs_tol < 0):
            raise ValueError(f"{key}.abs_tol must be finite and >= 0")
        if reference_scale is not None:
            positive(reference_scale, f"{key}.reference_scale")
        if rel_tol is None and abs_tol is None:
            raise ValueError(f"monitor {key} must declare rel_tol or abs_tol")
        if unit is not None and not isinstance(unit, str):
            raise ValueError(f"{key}.unit must be a string when provided")
        return {
            "rel_tol": rel_tol,
            "abs_tol": abs_tol,
            "reference_scale": reference_scale,
            "unit": unit,
        }
    positive(value, key)
    return {
        "rel_tol": value,
        "abs_tol": None,
        "reference_scale": None,
        "unit": None,
    }


def monitor_spec(key, value):
    """Validate and normalize one monitor limit (numeric legacy or criteria dict)."""
    return _normalize_monitor_spec(key, value)


def validate_criteria(criteria):
    for group in ("residuals", "monitors"):
        limits = criteria.get(group)
        if not isinstance(limits, dict) or not limits:
            raise ValueError(f"declare all active {group} and their limits")
        for key, value in limits.items():
            if not key.strip():
                raise ValueError("empty metric name")
            if group == "residuals":
                positive(value, key)
            else:
                _normalize_monitor_spec(key, value)
    for key in ("mass_relative_error", "energy_relative_error"):
        if key in criteria:
            positive(criteria[key], key)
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


def _window_result(values, spec):
    peak_to_peak = max(values) - min(values)
    mean = fmean(values)
    abs_tol = spec["abs_tol"]
    rel_tol = spec["rel_tol"]
    reference_scale = spec["reference_scale"]
    if abs_tol is not None and (abs(mean) <= abs_tol or rel_tol is None):
        return {
            "mode": "absolute",
            "value": peak_to_peak,
            "limit": abs_tol,
            "status": "MET" if peak_to_peak <= abs_tol else "UNMET",
        }
    denominator = max(abs(mean), reference_scale if reference_scale is not None else 0.0)
    if denominator <= 0:
        return {
            "mode": "relative",
            "value": None,
            "limit": rel_tol,
            "status": "UNKNOWN",
        }
    metric = peak_to_peak / denominator
    return {
        "mode": "relative",
        "value": metric,
        "limit": rel_tol,
        "status": "MET" if metric <= rel_tol else "UNMET",
    }


def _monitor_check(values, width, spec):
    windows = [values[i : i + width] for i in range(0, len(values), width)]
    windows.append(values)
    window_results = [_window_result(window, spec) for window in windows]
    states = [item["status"] for item in window_results]
    if "UNMET" in states:
        state = "UNMET"
    elif "UNKNOWN" in states:
        state = "UNKNOWN"
    else:
        state = "MET"
    modes = {item["mode"] for item in window_results}
    metric_kind = "mixed" if len(modes) > 1 else next(iter(modes))
    numeric = [item["value"] for item in window_results if item["value"] is not None]
    metric = max(numeric) if numeric and metric_kind != "mixed" else None
    limit = spec["abs_tol"] if metric_kind == "absolute" else spec["rel_tol"]
    return {
        "status": state,
        "value": metric,
        "limit": limit,
        "metric_kind": metric_kind,
        "unit": spec["unit"],
        "spec": dict(spec),
        "windows": window_results,
    }


def simulation_health(*, criteria, samples, iteration, time_model="steady"):
    validate_criteria(criteria)
    integer(iteration, "iteration", 0)
    width, count = criteria["window"], criteria["windows"]
    stride = criteria.get("stride", 1)
    if not isinstance(samples, list):
        raise ValueError("samples must be an ordered list")
    result = dict(status="ok", overall="UNKNOWN", iteration=iteration, checks={},
                  source="supplied-samples", required_samples=width * count,
                  recommended_next_action="collect_fresh_evidence",
                  physical_signoff=False,
                  signoff_note=("MET means the declared criteria are satisfied; physical "
                                "approval requires named human review."))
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
            if group == "residuals":
                if any(v is not None and not number(v) for v in values):
                    state, metric = "INVALID", None
                elif any(v is not None and v < 0 for v in values):
                    state, metric = "INVALID", None
                elif None in values:
                    state, metric = "UNKNOWN", None
                else:
                    metric = max(values)
                    state = "MET" if metric <= limit else "UNMET"
                checks[f"{group}.{key}"] = dict(status=state, value=metric, limit=limit)
                continue
            spec = _normalize_monitor_spec(key, limit)
            if any(v is not None and not number(v) for v in values):
                check = {
                    "status": "INVALID", "value": None,
                    "limit": spec["abs_tol"] if spec["rel_tol"] is None else spec["rel_tol"],
                    "metric_kind": None, "unit": spec["unit"], "spec": dict(spec), "windows": [],
                }
            elif None in values:
                check = {
                    "status": "UNKNOWN", "value": None,
                    "limit": spec["abs_tol"] if spec["rel_tol"] is None else spec["rel_tol"],
                    "metric_kind": None, "unit": spec["unit"], "spec": dict(spec), "windows": [],
                }
            else:
                check = _monitor_check(values, width, spec)
            checks[f"{group}.{key}"] = check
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
            "definition": ("max residual, relative peak-to-peak / |mean| (or declared "
                           "absolute/reference-scale tolerance), signed net / mean absolute flux"),
            "scope": "provided steady history only, no physical signoff"}
