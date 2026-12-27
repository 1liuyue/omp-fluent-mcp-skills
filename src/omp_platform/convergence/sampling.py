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


def _stats(t, y):
    # Trapezoids on physical time, identical to the verified port study.
    series = [dict(time_s=float(x), y=float(v)) for x, v in zip(t, y, strict=True)]
    item = compute_time_series_stats(series, "y")
    mean, rms = item["time_mean"], item["rms_fluctuation"]
    if not (math.isfinite(mean) and math.isfinite(rms)):
        raise ValueError("nonfinite_window_statistic")
    return dict(start_s=float(t[0]), end_s=float(t[-1]), mean=mean, rms=rms)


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
    corr = _correlation(y, interval)
    squared = (y - full["mean"])**2
    power = _correlation(squared, interval) if corr else None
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
    decimated = _decimation(t, y, 3)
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
        if len(decimated) != 3 or any(p[field+"_change"] is None or p[field+"_change"] > tolerance
                                      for p in decimated):
            blockers.append(field + "_stride_sensitivity")
    mean_ok = not common and not any(k.startswith("mean_") for k in blockers)
    return dict(interval_s=interval, span_s=span, block_duration_s=span/blocks,
                blocks=parts, block_relative_range=changes, mean_correlation=corr,
                squared_deviation_correlation=power, rms_standard_error=rms_se,
                stride_three=decimated, blockers=blockers, mean_resolved=mean_ok, rms_resolved=not blockers)
