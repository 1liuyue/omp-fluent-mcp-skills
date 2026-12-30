"""Three independent gates on a common, continuous post-burn-in interval."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

import numpy as np

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def _finite(x: object) -> bool:
    return isinstance(x, (float, int, np.integer, np.floating)) and not isinstance(x, bool) and math.isfinite(x)


@dataclass(frozen=True)
class TransientPolicy:
    burn_in_time_s: float
    min_physical_time_s: float
    monitor_ids: tuple[str, ...]
    expected_frequency_band_hz: tuple[float, float]
    absolute_scales: Mapping[str, float]
    min_samples_per_half: int = 64
    min_cycles_per_half: int = 8
    mean_relative_tol: float = 0.02
    rms_relative_tol: float = 0.05
    frequency_relative_tol: float = 0.05
    amplitude_relative_tol: float = 0.05
    sampling_jitter_tol: float = 0.001
    min_peak_power_ratio: float = 5.0
    mode: Literal["periodic", "stationary"] = "periodic"

    def __post_init__(self):
        object.__setattr__(self, "monitor_ids", tuple(self.monitor_ids))
        object.__setattr__(self, "expected_frequency_band_hz", tuple(self.expected_frequency_band_hz))
        object.__setattr__(self, "absolute_scales", MappingProxyType(dict(self.absolute_scales)))
        low, high = self.expected_frequency_band_hz
        tolerances = (self.mean_relative_tol, self.rms_relative_tol, self.frequency_relative_tol,
                      self.amplitude_relative_tol, self.sampling_jitter_tol)
        positive = (self.min_physical_time_s, self.min_peak_power_ratio, *self.absolute_scales.values())
        if (
            not self.monitor_ids or len(set(self.monitor_ids)) != len(self.monitor_ids)
            or any(not isinstance(k, str) or not k.strip() or k not in self.absolute_scales for k in self.monitor_ids)
            or self.mode not in ("periodic", "stationary")
            or not _finite(low) or not _finite(high) or not 0 <= low < high
            or any(not _finite(v) or v <= 0 for v in positive)
            or any(not _finite(v) or v < 0 for v in (*tolerances, self.burn_in_time_s))
            or type(self.min_samples_per_half) is not int or self.min_samples_per_half < 3
            or type(self.min_cycles_per_half) is not int or self.min_cycles_per_half < 1
        ):
            raise ValueError("TR_INVALID_POLICY")


@dataclass(frozen=True)
class MonitorSeries:
    monitor_id: str
    times_s: tuple[float, ...]
    values: tuple[float, ...]
    accepted_epoch: str | int
    continuous_from_start: bool = True
    from_recovery_warmup: bool = False
    source_sha256: str = field(kw_only=True)

    def __post_init__(self):
        object.__setattr__(self, "times_s", tuple(self.times_s))
        object.__setattr__(self, "values", tuple(self.values))


def _reject(reason: str, monitor_id: str | None = None) -> dict:
    return dict(eligible=False, verdict=Verdict.UNKNOWN.value, reason=reason, monitor_id=monitor_id,
                regime="undetermined", duration={"met": False}, half_window={"met": False},
                fft_period={"met": False}, metrics={})


def _validate(s: MonitorSeries) -> str | None:
    if s.from_recovery_warmup is not False:
        return "TR_RECOVERY_WARMUP"
    if s.continuous_from_start is not True:
        return "TR_DISCONTINUOUS"
    if not ((type(s.accepted_epoch) is int and s.accepted_epoch >= 0)
            or (isinstance(s.accepted_epoch, str) and s.accepted_epoch.strip())):
        return "TR_INVALID_EPOCH"
    if not isinstance(s.source_sha256, str) or not re.fullmatch("[a-fA-F0-9]{64}", s.source_sha256):
        return "TR_INVALID_SOURCE"
    if len(s.times_s) != len(s.values) or not s.times_s:
        return "TR_INVALID_TIME_AXIS"
    if not all(map(_finite, s.times_s)) or not all(map(_finite, s.values)):
        return "TR_NONFINITE_SIGNAL"
    if any(t2 <= t1 for t1, t2 in zip(s.times_s, s.times_s[1:])):
        return "TR_INVALID_TIME_AXIS"
    return None


def _moments(t: np.ndarray, x: np.ndarray) -> tuple[float, float]:
    """Trapezoidal time weights, including both boundaries of the half."""
    if np.all(x == x[0]):
        return float(x[0]), 0.0
    weights = np.diff(t) / (2 * (t[-1] - t[0]))
    mean = float(weights @ (x[:-1] + x[1:]))
    squared = (x - mean) ** 2
    return mean, math.sqrt(float(weights @ (squared[:-1] + squared[1:])))


def _drift(a: float, b: float, scale: float = 0.0) -> float:
    return abs(a - b) / max(abs(a), abs(b), scale)


def _statistics(t, x, mid, split, scale, policy):
    # Interpolate the integration boundary only. Never add this sample to FFT.
    boundary = np.interp(mid, t, x)
    right = split + int(t[split] == mid)
    m1, r1 = _moments(np.append(t[:split], mid), np.append(x[:split], boundary))
    m2, r2 = _moments(np.insert(t[right:], 0, mid), np.insert(x[right:], 0, boundary))
    mean, rms = _drift(m1, m2, scale), _drift(r1, r2, scale)
    return dict(means=(m1, m2), rms=(r1, r2), mean_drift=mean, rms_drift=rms,
                met=mean <= policy.mean_relative_tol and rms <= policy.rms_relative_tol)


def _peak(t, x, policy):
    """Real-bin peak power relative to mean non-DC background excluding the peak."""
    n = len(t)
    dt = float((t[-1] - t[0]) / (n - 1))
    low, high = policy.expected_frequency_band_hz
    nyquist = 0.5 / dt
    if high >= nyquist or math.isclose(high, nyquist, rel_tol=1e-12) or np.all(x == x[0]):
        return None
    window = np.hanning(n)
    spectrum = np.fft.rfft((x - x.mean()) * window)
    power = np.abs(spectrum) ** 2
    f = np.fft.rfftfreq(n, dt)
    # A tail leaking into the band from an outside tone is not a local peak.
    bins = np.flatnonzero((f >= low) & (f <= high) & (f > 0))
    if not len(bins):
        return None
    k = int(bins[np.argmax(power[bins])])
    if power[k] <= 0 or power[k] < power[k - 1] or (k + 1 < len(f) and power[k] < power[k + 1]):
        return None
    background = np.delete(power[1:], k - 1)
    if not len(background):
        return None
    # A numerical floor keeps a noiseless tone's ratio finite.
    ratio = 1.0 / max(float(background.mean() / power[k]), np.finfo(float).eps)
    frequency = float(f[k])
    amplitude = float(2 * abs(spectrum[k]) / window.sum())
    # The DFT observes n sample intervals, so k = f_peak / df cycles.
    return dict(frequency_hz=frequency, period_s=1 / frequency, amplitude=amplitude,
                cycles=k, resolution_hz=float(f[1]), peak_power_ratio=float(ratio),
                met=k >= policy.min_cycles_per_half and 1 / k <= policy.frequency_relative_tol
                and ratio >= policy.min_peak_power_ratio)


def _spectrum(t, x, split, policy):
    if np.all(x == x[0]):
        return dict(met=policy.mode == "stationary", regime="static_constant")
    first, second = _peak(t[:split], x[:split], policy), _peak(t[split:], x[split:], policy)
    if not first or not second:
        return dict(met=False, regime="undetermined")
    freq, period, amplitude = (_drift(first[k], second[k]) for k in ("frequency_hz", "period_s", "amplitude"))
    met = (first["met"] and second["met"] and max(freq, period) <= policy.frequency_relative_tol
           and amplitude <= policy.amplitude_relative_tol)
    return dict(met=met, peaks=(first, second), frequency_drift=freq, period_drift=period,
                amplitude_drift=amplitude, regime="periodic_stationary" if met else "undetermined")


def evaluate_three_spectrum_convergence(
    series: Iterable[MonitorSeries], policy: TransientPolicy, *,
    accepted_start_s: float, accepted_end_s: float,
) -> dict:
    """Evaluate fresh evidence on the closed accepted interval, in physical seconds.

    Monitors may have different sample rates but must share observed endpoints.
    In stationary mode an exactly constant trace satisfies the spectral check
    without asserting a period. All other traces require two resolved peaks.
    """
    if (not _finite(accepted_start_s) or not _finite(accepted_end_s)
            or not 0 <= accepted_start_s <= accepted_end_s):
        return _reject("TR_INVALID_TIME_AXIS")
    required = policy.monitor_ids
    streams = {}
    for s in series:
        if s.monitor_id not in required:
            continue
        if error := _validate(s):
            return _reject(error, s.monitor_id)
        if s.monitor_id in streams:
            return _reject("TR_DUPLICATE_MONITOR", s.monitor_id)
        streams[s.monitor_id] = s
    for name in required:
        if name not in streams:
            return _reject("TR_MISSING_MONITOR", name)
    if len({s.accepted_epoch for s in streams.values()}) != 1:
        return _reject("TR_EPOCH_MISMATCH")
    if accepted_end_s < policy.burn_in_time_s:
        return _reject("TR_BURN_IN_PENDING")
    start = max(accepted_start_s, policy.burn_in_time_s)
    endpoints = None
    metrics = {}
    for name in required:
        s = streams[name]
        if s.times_s[0] > start or s.times_s[-1] < accepted_end_s:
            return _reject("TR_WINDOW_INCOMPLETE", name)
        times = np.asarray(s.times_s, dtype=float)
        keep = (times >= start) & (times <= accepted_end_s)
        t, x = times[keep], np.asarray(s.values, dtype=float)[keep]
        if len(t) < 2 * policy.min_samples_per_half:
            return _reject("TR_INSUFFICIENT_SAMPLES", name)
        bounds = float(t[0]), float(t[-1])
        if endpoints is not None and endpoints != bounds:
            return _reject("TR_WINDOW_INCOMPLETE", name)
        endpoints = bounds
        dt = np.diff(t)
        if np.any(dt <= 0):
            return _reject("TR_INVALID_TIME_AXIS", name)
        jitter = float(np.max(np.abs(dt / dt.mean() - 1)))
        if jitter > policy.sampling_jitter_tol:
            return _reject("TR_SAMPLING_IRREGULAR", name)
        mid = bounds[0] + (bounds[1] - bounds[0]) / 2
        split = int(np.searchsorted(t, mid))
        if min(split, len(t) - split) < policy.min_samples_per_half:
            return _reject("TR_INSUFFICIENT_SAMPLES", name)
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                stats = _statistics(t, x, mid, split, policy.absolute_scales[name], policy)
                fft = _spectrum(t, x, split, policy)
        except ArithmeticError:
            return _reject("TR_NONFINITE_SIGNAL", name)
        metrics[name] = dict(samples_per_half=(split, len(t) - split), sampling_jitter=jitter,
                             half_window=stats, fft_period=fft, source_sha256=s.source_sha256,
                             accepted_epoch=s.accepted_epoch)
    span = endpoints[1] - endpoints[0]
    duration_met = span >= policy.min_physical_time_s
    half_met = all(m["half_window"]["met"] for m in metrics.values())
    fft_met = all(m["fft_period"]["met"] for m in metrics.values())
    eligible = duration_met and half_met and fft_met
    regime = "undetermined"
    if all(m["fft_period"]["regime"] == "static_constant" for m in metrics.values()):
        regime = "static_constant"
    elif eligible:
        regime = "periodic_stationary"
    reason = "TR_CONVERGED"
    if not duration_met:
        reason = "TR_DURATION_INSUFFICIENT"
    elif not half_met:
        reason = "TR_HALF_WINDOW_DRIFT"
    elif not fft_met:
        reason = "TR_FFT_INSUFFICIENT"
    return dict(eligible=eligible, reason=reason, regime=regime, metrics=metrics,
                verdict=MECHANICAL_MAX_VERDICT.value if eligible else Verdict.UNKNOWN.value,
                duration=dict(met=duration_met, start_s=endpoints[0], end_s=endpoints[1], span_s=span),
                half_window=dict(met=half_met), fft_period=dict(met=fft_met))
