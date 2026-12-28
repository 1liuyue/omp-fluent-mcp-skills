"""Sampling diagnostics on a single stationary candidate window. No solver writes."""
from __future__ import annotations

import math
import numpy as np

from .transient import compute_time_series_stats, time_reached


def _correlation(values, interval):
    """Biased autocovariance, truncated at the first nonpositive lag.

    Report a diagnostic effective count, not a confidence interval. A constant
    record has no identifiable correlation function. Never fill missing lags.
    """
    if np.ptp(values) <= 32 * math.ulp(float(np.abs(values).max())):
        return None
    centered = values - values[0]
    centered -= centered.mean()
    scale = np.max(abs(centered))
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("invalid_correlation_scale")
    centered /= scale
    n = len(values)
    fft = np.fft.rfft(centered, n=2*n)
    corr = np.fft.irfft(abs(fft)**2, n=2*n)[:n]
    corr /= corr[0]
    cutoff = next((i for i in range(1, n) if corr[i] <= 0), n)
    inefficiency = 1 + 2 * math.fsum(corr[1:cutoff])
    count = max(1., n / inefficiency)
    return dict(lag_one=float(corr[1]), positive_lags=cutoff-1,
                effective_samples=count, integral_time_s=.5 * interval * inefficiency,
                standard_error=float(values.std(ddof=1) / math.sqrt(count)))


def _correlations(y, interval, mean):
    corr = _correlation(y, interval)
    power = _correlation((y - mean)**2, interval) if corr else None
    if any(not math.isfinite(v) for row in (corr, power) if row for v in row.values()):
        raise ValueError("nonfinite_correlation")
    return corr, power


def observed_correlations(rows):
    """Use validated post-burn-in records only. Never fill gaps or assign confidence to a flat signal."""
    if len(rows) < 8 or any(row["all_inner_converged"] is not True for row in rows):
        return None
    t = np.asarray([r["flow_time_s"] for r in rows], dtype=float)
    interval = float(t[-1] - t[0])/(len(t)-1)
    if interval <= 0 or not math.isfinite(interval) or not np.allclose(np.diff(t), interval, rtol=1e-8, atol=0.):
        return None
    metrics = {}
    for key in sorted(rows[0]["metrics"]):
        y = np.asarray([r["metrics"][key] for r in rows], dtype=float)
        corr, power = _correlations(y, interval, _stats(t, y)["mean"])
        metrics[key] = dict(mean_correlation=corr, squared_deviation_correlation=power)
    return metrics


def _stats(t, y):
    # Trapezoids on physical time, identical to the verified port study.
    series = [dict(time_s=float(x), y=float(v)) for x, v in zip(t, y, strict=True)]
    item = compute_time_series_stats(series, "y")
    mean, rms = item["time_mean"], item["rms_fluctuation"]
    if not (math.isfinite(mean) and math.isfinite(rms)):
        raise ValueError("nonfinite_window_statistic")
    return dict(start_s=float(t[0]), end_s=float(t[-1]), mean=mean, rms=rms)


def _variance_parts(t, y, full, count):
    """Split each trapezoid's endpoint weights, preserving both sampled moments."""
    cuts = np.linspace(t[0], t[-1], count+1)
    if not np.all(np.diff(cuts) > 0):
        raise ValueError("unresolved_block_boundaries")
    span = float(t[-1] - t[0])
    centered = y - full["mean"]
    parts = []
    for left, right in zip(cuts, cuts[1:]):
        i = max(0, int(np.searchsorted(t, left, side="right"))-1)
        j = int(np.searchsorted(t, right, side="left"))
        start, stop = t[i:j], t[i+1:j+1]
        lo = np.maximum(start, left)
        hi = np.minimum(stop, right)
        # Integrate the linear basis functions on the clipped subinterval.
        u, v = (lo-start)/(stop-start), (hi-start)/(stop-start)
        alpha = (u+v)*.5
        weight = (hi-lo)/(right-left)
        a, b = centered[i:j], centered[i+1:j+1]
        def integrate(x0, x1):
            return float(np.dot(weight, (1-alpha)*x0 + alpha*x1))
        offset = integrate(a, b)
        within = integrate((a-offset)**2, (b-offset)**2)
        between = offset**2
        # Squaring an interpolated boundary sample drops part of the
        # original trapezoid. Retain that difference as a diagnostic.
        deficit = float(np.dot(weight, .5*(u*(1-u)+v*(1-v))*(a-b)**2))
        if not all(math.isfinite(x) and x >= 0 for x in (within, between, deficit)):
            raise ValueError("invalid_variance_partition")
        parts.append(dict(start_s=float(left), end_s=float(right), weight=float(right-left)/span,
                          mean=full["mean"]+offset, rms=math.sqrt(within),
                          within_variance=within, between_variance=between,
                          squared_interpolation_deficit=deficit))
    def average(key):
        return math.fsum(p["weight"]*p[key] for p in parts)
    within, between = average("within_variance"), average("between_variance")
    total = full["rms"]**2
    if not math.isclose(within+between, total, rel_tol=1.e-10, abs_tol=0.):
        raise ValueError("variance_partition_does_not_close")
    resolved = total > 0 and full["rms"] > 32*math.ulp(full["mean"])
    powers = [p["within_variance"] + p["between_variance"] for p in parts]
    # Equal-duration batch means of squared deviations, delta method for RMS.
    relative_se = (float(np.std(np.asarray(powers)/total, ddof=1))/(2*math.sqrt(count))
                   if resolved else None)
    return dict(parts=parts, total_variance=total, within_variance=within, between_variance=between,
                between_fraction=between/total if resolved else None,
                interpolation_deficit_fraction=average("squared_interpolation_deficit")/total if resolved else None,
                closure_error=abs(within+between-total), batch_rms_relative_se=relative_se)


def _relative_span(values):
    scale = max(map(abs, values))
    return (max(values) - min(values)) / scale if scale else None


def _decimation(t, y, factor):
    """Trim both records to the same endpoints for each possible output phase."""
    pairs = []
    for start in range(factor):
        stop = start + ((len(t)-1-start)//factor)*factor
        if stop-start < 3*factor:
            continue
        full = _stats(t[start:stop+1], y[start:stop+1])
        sparse = _stats(t[start:stop+1:factor], y[start:stop+1:factor])
        pairs.append(dict(phase=start, full=full, sparse=sparse,
                          mean_change=_relative_span([full["mean"], sparse["mean"]]),
                          rms_change=_relative_span([full["rms"], sparse["rms"]])))
    return pairs


def sampling_diagnostics(times, values, *, turnover_s, tolerance, blocks=5):
    """Separate mean and fluctuation sampling evidence from time-step sensitivity."""
    if (len(times) != len(values) or len(times) < 8 or type(blocks) is not int or blocks < 2
            or any(type(v) not in (float, int) or not math.isfinite(v)
                   for seq in (times, values, (turnover_s, tolerance)) for v in seq)
            or min(turnover_s, tolerance) <= 0):
        raise ValueError("invalid_sampling_input")
    t, y = np.asarray(times, dtype=float), np.asarray(values, dtype=float)
    span = float(t[-1]-t[0])
    interval = span/(len(t)-1)
    if interval <= 0 or not np.isfinite(interval) or not np.allclose(np.diff(t), interval, rtol=1e-8, atol=0.):
        return dict(blockers=["nonuniform_sampling"], mean_resolved=False, rms_resolved=False)
    full = _stats(t, y)
    corr, power = _correlations(y, interval, full["mean"])
    rms_se = power["standard_error"]/(2*full["rms"]) if power and full["rms"] else None
    common = []
    if not time_reached(span, 2*blocks*turnover_s):
        common.append("short_block_duration")
    if len(t)-1 < 7*blocks:
        common.append("sparse_blocks")
    parts = []
    if len(t)-1 >= blocks:
        edges = np.linspace(t[0], t[-1], blocks+1)
        for left, right in zip(edges, edges[1:]):
            inside = (t > left) & (t < right)
            clock = np.r_[left, t[inside], right]
            parts.append(_stats(clock, np.interp(clock, t, y)))
    partitions = {"halves": _variance_parts(t, y, full, 2)}
    if parts:
        partitions["blocks"] = _variance_parts(t, y, full, blocks)
    reductions = {factor: _decimation(t, y, factor) for factor in (2, 3)}
    blockers = common.copy()
    changes = {}
    for field, ac, se in (("mean", corr, corr and corr["standard_error"]), ("rms", power, rms_se)):
        spread = _relative_span([p[field] for p in parts]) if parts else None
        changes[field] = spread
        if spread is None or spread > tolerance:
            blockers.append(field + "_block_spread")
        if ac is None or ac["effective_samples"] < 20:
            blockers.append(field + "_insufficient_effective_samples")
        if se is None or not full[field] or se > tolerance*abs(full[field]):
            blockers.append(field + "_sampling_error")
        if any(len(pairs) != factor or any(p[field+"_change"] is None or p[field+"_change"] > tolerance
                                           for p in pairs) for factor, pairs in reductions.items()):
            blockers.append(field + "_stride_sensitivity")
    mean_ok = not common and not any(k.startswith("mean_") for k in blockers)
    return dict(interval_s=interval, span_s=span, block_duration_s=span/blocks,
                blocks=parts, block_relative_range=changes, mean_correlation=corr,
                squared_deviation_correlation=power, rms_standard_error=rms_se,
                variance_partition=partitions, stride_two=reductions[2], stride_three=reductions[3],
                blockers=blockers, mean_resolved=mean_ok, rms_resolved=not blockers)
