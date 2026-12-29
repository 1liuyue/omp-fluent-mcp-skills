"""Transient CFD CFL budget checks and burn-in-aware statistical stationarity window."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def time_reached(actual: float, target: float) -> bool:
    """Include a physical-time boundary despite roundoff in an accumulated solver clock."""
    return actual >= target or math.isclose(actual, target, rel_tol=1e-12)


def check_cfl_budget(
    *,
    dt_s: float,
    velocity_m_s: float,
    min_cell_size_m: float,
    max_cfl: float = 1.0,
) -> dict[str, Any]:
    """Verify time-step Courant-Friedrichs-Lewy (CFL) number against a declared ceiling."""
    for name, val in (
        ("dt_s", dt_s),
        ("velocity_m_s", velocity_m_s),
        ("min_cell_size_m", min_cell_size_m),
        ("max_cfl", max_cfl),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{name} must be a finite number")
    if float(dt_s) <= 0 or float(min_cell_size_m) <= 0 or float(max_cfl) <= 0 or float(velocity_m_s) < 0:
        raise ValueError("dt_s, min_cell_size_m, max_cfl must be > 0 and velocity_m_s >= 0")
    cfl = float(velocity_m_s) * float(dt_s) / float(min_cell_size_m)
    ok = cfl <= float(max_cfl)
    return {
        "cfl": cfl,
        "max_cfl": float(max_cfl),
        "recommended_max_dt_s": (float(max_cfl) * float(min_cell_size_m) / float(velocity_m_s))
        if float(velocity_m_s) > 0
        else None,
        "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
        "reason": "cfl_within_budget" if ok else "cfl_budget_exceeded",
    }


@dataclass
class TransientSample:
    time_s: float
    inner_converged: bool
    metrics: dict[str, float]


class TransientStatsWindow:
    """Evaluates statistical stationarity over physical time after discarding initial burn-in.

    Splits post-burn-in history into two equal physical-time halves and verifies that:
    1. All time steps inside the post-burn-in window achieved inner-iteration convergence;
    2. Post-burn-in physical time span meets `min_window_s` and sample count meets `min_samples`;
    3. Time-weighted mean drift between halves is within `mean_rel_tol` / `mean_abs_tol`.
    """

    def __init__(
        self,
        *,
        burn_in_time_s: float,
        min_window_s: float,
        min_samples: int = 8,
        mean_rel_tol: float = 0.01,
        mean_abs_tol: float = 1e-6,
    ) -> None:
        for name, val in (
            ("burn_in_time_s", burn_in_time_s),
            ("min_window_s", min_window_s),
            ("mean_rel_tol", mean_rel_tol),
            ("mean_abs_tol", mean_abs_tol),
        ):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ValueError(f"{name} must be finite")
        if burn_in_time_s < 0 or min_window_s <= 0 or mean_rel_tol < 0 or mean_abs_tol < 0:
            raise ValueError("Invalid transient window tolerances")
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 4:
            raise ValueError("min_samples must be an integer >= 4")
        self.burn_in_time_s = float(burn_in_time_s)
        self.min_window_s = float(min_window_s)
        self.min_samples = min_samples
        self.mean_rel_tol = float(mean_rel_tol)
        self.mean_abs_tol = float(mean_abs_tol)
        self._samples: list[TransientSample] = []

    def observe(self, *, time_s: float, inner_converged: bool, metrics: dict[str, float]) -> None:
        if isinstance(time_s, bool) or not isinstance(time_s, (int, float)) or not math.isfinite(float(time_s)):
            raise ValueError("time_s must be finite")
        t = float(time_s)
        if self._samples and t <= self._samples[-1].time_s:
            raise ValueError("Transient sample time_s must be strictly increasing")
        if not isinstance(inner_converged, bool):
            raise ValueError("inner_converged must be a bool")
        clean: dict[str, float] = {}
        for k, v in metrics.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise ValueError(f"Non-finite transient metric: {k}")
            clean[str(k)] = float(v)
        self._samples.append(TransientSample(time_s=t, inner_converged=inner_converged, metrics=clean))

    @staticmethod
    def _time_mean(samples: list[TransientSample], key: str) -> float:
        if all(s.metrics[key] == samples[0].metrics[key] for s in samples):
            return samples[0].metrics[key]
        total_t = samples[-1].time_s - samples[0].time_s
        if total_t <= 0:
            raise ValueError("Non-positive time window")
        area = 0.0
        for s0, s1 in zip(samples, samples[1:]):
            dt = s1.time_s - s0.time_s
            area += 0.5 * (s0.metrics[key] + s1.metrics[key]) * dt
        return area / total_t

    @classmethod
    def _time_rms(cls, samples, key, mean):
        squared = [TransientSample(s.time_s, s.inner_converged, {key: (s.metrics[key] - mean) ** 2})
                   for s in samples]
        return math.sqrt(cls._time_mean(squared, key))

    def evaluate(self) -> dict[str, Any]:
        active = [s for s in self._samples if time_reached(s.time_s, self.burn_in_time_s)]
        if len(active) < self.min_samples:
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "insufficient_post_burn_in_samples",
                "active_samples": len(active),
                "required_samples": self.min_samples,
            }
        span = active[-1].time_s - active[0].time_s
        if not time_reached(span, self.min_window_s):
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "insufficient_post_burn_in_time_span",
                "window_span_s": span,
                "required_window_s": self.min_window_s,
            }
        unconverged = [s.time_s for s in active if not s.inner_converged]
        if unconverged:
            return {
                "verdict": Verdict.FAIL.value,
                "reason": "unconverged_inner_time_steps",
                "unconverged_count": len(unconverged),
                "first_unconverged_time_s": unconverged[0],
            }

        halves = self._split(active, span)
        keys = sorted({k for s in active for k in s.metrics.keys()})
        if not keys:
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "no_metrics_observed",
                "window_span_s": span,
                "active_samples": len(active),
            }
        checks: dict[str, dict[str, Any]] = {}
        all_ok = True
        for key in keys:
            if any(key not in s.metrics for s in active):
                checks[key] = {"ok": False, "reason": "missing_metric_in_window"}
                all_ok = False
                continue
            stats = self._describe_halves(halves, key)
            m1, m2, drift = stats["first_half_mean"], stats["second_half_mean"], stats["abs_drift"]
            tol = max(self.mean_abs_tol, self.mean_rel_tol * max(abs(m1), abs(m2)))
            if not math.isfinite(tol):
                raise ValueError("nonfinite_half_window_tolerance")
            ok = drift <= tol
            if not ok:
                all_ok = False
            checks[key] = dict(stats, tolerance=tol, ok=ok)
        return {
            "verdict": MECHANICAL_MAX_VERDICT.value if all_ok else Verdict.UNKNOWN.value,
            "reason": "statistically_stationary" if all_ok else "transient_drift_exceeds_tolerance",
            "window_span_s": span,
            "active_samples": len(active),
            "metrics": checks,
        }

    @staticmethod
    def _split(active, span):
        midpoint = active[0].time_s + span / 2
        mid = next(i for i, sample in enumerate(active) if sample.time_s >= midpoint)
        if active[mid].time_s == midpoint:
            first_half, second_half = active[:mid + 1], active[mid:]
        else:
            left, right = active[mid - 1], active[mid]
            weight = (midpoint - left.time_s) / (right.time_s - left.time_s)
            split = TransientSample(midpoint, True, {
                k: (1 - weight) * left.metrics[k] + weight * right.metrics[k]
                for k in left.metrics.keys() & right.metrics.keys()
            })
            first_half, second_half = active[:mid] + [split], [split] + active[mid:]
        return first_half, second_half

    @classmethod
    def _describe_halves(cls, halves, key):
        first, second = halves
        m1, m2 = cls._time_mean(first, key), cls._time_mean(second, key)
        stats = dict(first_half_mean=m1, second_half_mean=m2, abs_drift=abs(m2 - m1),
                     first_half_rms=cls._time_rms(first, key, m1),
                     second_half_rms=cls._time_rms(second, key, m2))
        if not all(map(math.isfinite, stats.values())):
            raise ValueError("nonfinite_half_window_statistic")
        return stats

    def partial_metrics(self):
        """Describe observed halves before the planned window fills, without issuing a decision."""
        active = [s for s in self._samples if time_reached(s.time_s, self.burn_in_time_s)]
        if len(active) < 4 or any(not s.inner_converged for s in active):
            return None
        span = active[-1].time_s - active[0].time_s
        if len(active) >= self.min_samples and time_reached(span, self.min_window_s):
            return None
        keys = active[0].metrics.keys()
        if not keys or any(s.metrics.keys() != keys for s in active):
            return None
        halves = self._split(active, span)
        return {key: self._describe_halves(halves, key) for key in sorted(keys)}


def compute_time_series_stats(
    samples: list[TransientSample | dict[str, Any]],
    key: str,
    *,
    burn_in_time_s: float = 0.0,
    characteristic_length_m: float | None = None,
    characteristic_velocity_m_s: float | None = None,
) -> dict[str, Any]:
    """Compute post-burn-in time-weighted mean, RMS fluctuation, peak-to-peak, FFT dominant frequency, and Strouhal number."""
    import numpy as np

    if isinstance(burn_in_time_s, bool) or not isinstance(burn_in_time_s, (int, float)) or not math.isfinite(float(burn_in_time_s)) or float(burn_in_time_s) < 0:
        raise ValueError("burn_in_time_s must be a non-negative finite number")
    for pname, pval in (("characteristic_length_m", characteristic_length_m), ("characteristic_velocity_m_s", characteristic_velocity_m_s)):
        if pval is not None and (isinstance(pval, bool) or not isinstance(pval, (int, float)) or not math.isfinite(float(pval)) or float(pval) <= 0):
            raise ValueError(f"{pname} must be a positive finite number")

    ts: list[float] = []
    ys: list[float] = []
    previous_time = None
    unconverged = 0
    for item in samples:
        if isinstance(item, TransientSample):
            t_raw = item.time_s
            metrics = item.metrics
            converged = item.inner_converged
        elif isinstance(item, dict):
            t_raw = item.get("time_s", item.get("flow_time_s"))
            metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else item
            # Standalone signal data need not carry a solver convergence flag.
            converged = item.get("all_inner_converged", item.get("inner_converged", True))
        else:
            raise ValueError(f"Invalid time series sample for {key}")
        if not isinstance(metrics, dict) or key not in metrics:
            raise ValueError(f"Missing time series sample for {key}")
        v_raw = metrics[key]
        if type(t_raw) not in (float, int) or type(v_raw) not in (float, int):
            raise ValueError(f"Invalid time series value for {key}")
        t_val = float(t_raw)
        v_val = float(v_raw)
        if not (math.isfinite(t_val) and math.isfinite(v_val)):
            raise ValueError(f"Non-finite time series sample for {key}")
        if previous_time is not None and t_val <= previous_time:
            raise ValueError("Time series timestamps must be strictly increasing")
        previous_time = t_val
        if not isinstance(converged, bool):
            raise ValueError("inner_converged must be a bool")
        if not time_reached(t_val, burn_in_time_s):
            continue
        if not converged:
            unconverged += 1
            continue
        ts.append(t_val)
        ys.append(v_val)

    if unconverged:
        return dict(key=key, verdict=Verdict.FAIL.value, reason="unconverged_inner_time_steps",
                    unconverged_count=unconverged)

    if not ts:
        return {
            "key": key,
            "sample_count": 0,
            "verdict": Verdict.UNKNOWN.value,
            "reason": "no_post_burn_in_samples",
        }

    t_arr = np.asarray(ts, dtype=np.float64)
    y_arr = np.asarray(ys, dtype=np.float64)
    span_s = float(t_arr[-1] - t_arr[0])
    if len(t_arr) == 1 or span_s <= 0.0:
        return {"key": key, "sample_count": len(ts), "verdict": Verdict.UNKNOWN.value,
                "reason": "insufficient_time_series_span"}
    elif np.all(y_arr == y_arr[0]):
        # A constant report can pick up a spurious RMS through quadrature roundoff.
        time_mean, rms_fluct = float(y_arr[0]), 0.0
    else:
        time_mean = float(np.trapezoid(y_arr, t_arr) / span_s) if hasattr(np, "trapezoid") else float(np.trapz(y_arr, t_arr) / span_s)
        dev_sq = (y_arr - time_mean) ** 2
        var = float(np.trapezoid(dev_sq, t_arr) / span_s) if hasattr(np, "trapezoid") else float(np.trapz(dev_sq, t_arr) / span_s)
        rms_fluct = math.sqrt(max(0.0, var))

    y_min = float(np.min(y_arr))
    y_max = float(np.max(y_arr))
    p2p = y_max - y_min

    dominant_freq_hz: float | None = None
    dominant_amplitude: float | None = None
    spectral_snr: float | None = None
    strouhal: float | None = None

    if len(t_arr) >= 8 and span_s > 0.0 and p2p > 1e-15:
        n_grid = len(t_arr)
        t_uniform = np.linspace(t_arr[0], t_arr[-1], n_grid)
        dt_u = float(t_uniform[1] - t_uniform[0])
        y_uniform = np.interp(t_uniform, t_arr, y_arr)
        y_centered = y_uniform - float(np.mean(y_uniform))
        window = np.hanning(n_grid)
        w_sum = float(np.sum(window))
        spec = np.fft.rfft(y_centered * window)
        freqs = np.fft.rfftfreq(n_grid, d=dt_u)
        mags = (2.0 / w_sum) * np.abs(spec) if w_sum > 0 else np.abs(spec)
        if len(mags) > 1:
            ac_mags = mags[1:]
            ac_freqs = freqs[1:]
            peak_idx = int(np.argmax(ac_mags))
            # Parabolic log-magnitude interpolation for sub-bin frequency accuracy
            if 0 < peak_idx < len(ac_mags) - 1:
                a0 = float(ac_mags[peak_idx - 1])
                a1 = float(ac_mags[peak_idx])
                a2 = float(ac_mags[peak_idx + 1])
                denom = a0 - 2.0 * a1 + a2
                delta = 0.5 * (a0 - a2) / denom if abs(denom) > 1e-18 else 0.0
                delta = max(-0.5, min(0.5, delta))
                df = float(ac_freqs[1] - ac_freqs[0]) if len(ac_freqs) > 1 else 0.0
                dominant_freq_hz = float(ac_freqs[peak_idx] + delta * df)
            else:
                dominant_freq_hz = float(ac_freqs[peak_idx])
            dominant_amplitude = float(ac_mags[peak_idx])
            median_noise = float(np.median(ac_mags))
            spectral_snr = float(dominant_amplitude / median_noise) if median_noise > 0.0 else None
            if (
                dominant_freq_hz is not None
                and dominant_freq_hz > 0.0
                and characteristic_length_m is not None
                and characteristic_velocity_m_s is not None
            ):
                strouhal = float(dominant_freq_hz * float(characteristic_length_m) / float(characteristic_velocity_m_s))

    return {
        "key": key,
        "sample_count": len(t_arr),
        "t_start_s": float(t_arr[0]),
        "t_end_s": float(t_arr[-1]),
        "span_s": span_s,
        "time_mean": time_mean,
        "rms_fluctuation": rms_fluct,
        "min_val": y_min,
        "max_val": y_max,
        "peak_to_peak": p2p,
        "dominant_freq_hz": dominant_freq_hz,
        "dominant_amplitude": dominant_amplitude,
        "spectral_snr": spectral_snr,
        "strouhal": strouhal,
        "verdict": MECHANICAL_MAX_VERDICT.value,
    }
