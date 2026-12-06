"""Self-describing CFD post-processing calculators (numpy + stdlib, zero license).

Every calculation returns ``schema_version``, ``calculation``, ``region``,
``units``, ``inputs``, ``outputs``, and explicit ``formula`` provenance.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import sys
from typing import Any, Sequence

import numpy as np


def _aligned_arrays(values: Sequence[float], weights: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    v = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    if v.ndim != 1 or v.size == 0 or w.shape != v.shape or not np.isfinite(v).all() or not np.isfinite(w).all():
        raise ValueError("values and weights must be non-empty, finite, aligned 1D arrays")
    if np.any(w < 0.0) or float(w.sum()) <= 0.0:
        raise ValueError("weights must be nonnegative with positive total")
    return v, w


def calc_weighted_mean(
    values: Sequence[float],
    weights: Sequence[float],
    *,
    region: str,
    units: str,
    weight_kind: str = "area",
) -> dict[str, Any]:
    v, w = _aligned_arrays(values, weights)
    val = float(np.dot(v, w) / w.sum())
    return {
        "schema_version": 1,
        "calculation": "weighted-mean",
        "region": region,
        "units": units,
        "weight_kind": weight_kind,
        "inputs": {"sample_count": int(v.size), "weight_sum": float(w.sum())},
        "outputs": {"value": val},
        "formula": f"sum(value * {weight_kind}) / sum({weight_kind})",
    }


def calc_weighted_integral(
    values: Sequence[float],
    weights: Sequence[float],
    *,
    region: str,
    units: str,
    weight_kind: str = "volume",
    result_units: str | None = None,
) -> dict[str, Any]:
    v, w = _aligned_arrays(values, weights)
    val = float(np.dot(v, w))
    return {
        "schema_version": 1,
        "calculation": "weighted-integral",
        "region": region,
        "units": result_units or f"{units}*{weight_kind}",
        "weight_kind": weight_kind,
        "inputs": {"sample_count": int(v.size), "value_units": units, "weight_sum": float(w.sum())},
        "outputs": {"value": val},
        "formula": f"sum(value * {weight_kind})",
    }


def calc_time_average(
    times: Sequence[float],
    values: Sequence[float],
    *,
    region: str,
    units: str,
    time_units: str = "s",
) -> dict[str, Any]:
    t = np.asarray(times, dtype=float)
    v = np.asarray(values, dtype=float)
    if t.ndim != 1 or t.size < 2 or t.shape != v.shape or not np.isfinite(t).all() or not np.isfinite(v).all():
        raise ValueError("times and values must be finite aligned 1D arrays with >= 2 points")
    if np.any(np.diff(t) <= 0.0):
        raise ValueError("times must be strictly increasing")
    trapz = getattr(np, "trapezoid", None) or np.trapz
    duration = float(t[-1] - t[0])
    mean_val = float(trapz(v, t) / duration)
    return {
        "schema_version": 1,
        "calculation": "time-average",
        "region": region,
        "units": units,
        "time_units": time_units,
        "inputs": {
            "sample_count": int(t.size),
            "time_interval": [float(t[0]), float(t[-1])],
            "duration": duration,
        },
        "outputs": {"value": mean_val},
        "formula": "integral(value dt) / (t_end - t_start)",
    }


def calc_equiv_diameter(
    measure: float,
    *,
    dimension: int,
    region: str,
    measure_unit: str,
) -> dict[str, Any]:
    if not isinstance(measure, (int, float)) or isinstance(measure, bool) or not math.isfinite(measure) or measure <= 0.0:
        raise ValueError("measure must be a positive finite number")
    if dimension not in (2, 3):
        raise ValueError("dimension must be 2 or 3")
    norm_unit = measure_unit.strip().replace("²", "^2").replace("³", "^3")
    expected = "m^2" if dimension == 2 else "m^3"
    if norm_unit != expected:
        raise ValueError(f"dimension={dimension} requires {expected}, got {measure_unit!r}")
    if dimension == 2:
        value, formula = float(2.0 * math.sqrt(measure / math.pi)), "2 * sqrt(A / pi)"
    else:
        value, formula = float((6.0 * measure / math.pi) ** (1.0 / 3.0)), "(6 * V / pi)^(1/3)"
    return {
        "schema_version": 1,
        "calculation": "equiv-diameter",
        "region": region,
        "units": "m",
        "inputs": {"dimension": dimension, "measure": float(measure), "measure_unit": measure_unit},
        "outputs": {"value": value},
        "formula": formula,
    }


def calc_fft_spectrum(
    times: Sequence[float],
    values: Sequence[float],
    *,
    region: str,
    units: str,
    time_units: str = "s",
    top_k: int = 5,
) -> dict[str, Any]:
    t = np.asarray(times, dtype=float)
    v = np.asarray(values, dtype=float)
    if t.ndim != 1 or t.size < 4 or t.shape != v.shape or not np.isfinite(t).all() or not np.isfinite(v).all():
        raise ValueError("times and values must be finite aligned 1D arrays with >= 4 points")
    diffs = np.diff(t)
    if np.any(diffs <= 0.0) or not np.allclose(diffs, diffs[0], rtol=1e-4, atol=0.0):
        raise ValueError("times must be strictly increasing and evenly spaced")
    if top_k < 1:
        raise ValueError("top_k must be >= 1")
    dt = float(diffs[0])
    n = int(v.size)
    freq = np.fft.rfftfreq(n, d=dt)[1:]
    amp = (np.abs(np.fft.rfft(v - float(v.mean()))) * 2.0 / n)[1:]
    order = np.argsort(amp)[::-1][:top_k]
    peaks = [{"frequency_hz": float(freq[i]), "amplitude": float(amp[i])} for i in order]
    return {
        "schema_version": 1,
        "calculation": "fft-spectrum",
        "region": region,
        "units": units,
        "time_units": time_units,
        "inputs": {
            "sample_count": n,
            "dt": dt,
            "sampling_rate_hz": 1.0 / dt,
            "nyquist_hz": 0.5 / dt,
            "frequency_resolution_hz": 1.0 / (n * dt),
        },
        "outputs": {
            "dominant_peaks": peaks,
            "frequencies_hz": [float(x) for x in freq],
            "amplitudes": [float(x) for x in amp],
        },
        "formula": "single-sided FFT amplitude of detrended signal: 2/N * |rfft(y - mean(y))|[1:]",
    }


def _read_csv_cols(path: Path, cols: list[str]) -> dict[str, list[float]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError(f"CSV file is empty: {path}")
    return {col: [float(row[col]) for row in rows] for col in cols}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Self-describing CFD post-processing calculators.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_out(p: argparse.ArgumentParser) -> None:
        p.add_argument("--region", required=True)
        p.add_argument("--out", type=Path, default=None)

    p_wm = sub.add_parser("weighted-mean")
    p_wm.add_argument("--units", required=True)
    p_wm.add_argument("--weight-kind", default="area")
    p_wm.add_argument("--csv", type=Path, default=None)
    p_wm.add_argument("--val-col", default="value")
    p_wm.add_argument("--weight-col", default="weight")
    p_wm.add_argument("--values", nargs="+", type=float, default=None)
    p_wm.add_argument("--weights", nargs="+", type=float, default=None)
    add_out(p_wm)

    p_wi = sub.add_parser("weighted-integral")
    p_wi.add_argument("--units", required=True)
    p_wi.add_argument("--weight-kind", default="volume")
    p_wi.add_argument("--result-units", default=None)
    p_wi.add_argument("--csv", type=Path, default=None)
    p_wi.add_argument("--val-col", default="value")
    p_wi.add_argument("--weight-col", default="weight")
    p_wi.add_argument("--values", nargs="+", type=float, default=None)
    p_wi.add_argument("--weights", nargs="+", type=float, default=None)
    add_out(p_wi)

    p_ta = sub.add_parser("time-average")
    p_ta.add_argument("--units", required=True)
    p_ta.add_argument("--time-units", default="s")
    p_ta.add_argument("--csv", type=Path, default=None)
    p_ta.add_argument("--time-col", default="time")
    p_ta.add_argument("--val-col", default="value")
    p_ta.add_argument("--times", nargs="+", type=float, default=None)
    p_ta.add_argument("--values", nargs="+", type=float, default=None)
    add_out(p_ta)

    p_ed = sub.add_parser("equiv-diameter")
    p_ed.add_argument("--measure", type=float, required=True)
    p_ed.add_argument("--dimension", type=int, choices=(2, 3), required=True)
    p_ed.add_argument("--measure-unit", required=True)
    add_out(p_ed)

    p_fft = sub.add_parser("fft-spectrum")
    p_fft.add_argument("--units", required=True)
    p_fft.add_argument("--time-units", default="s")
    p_fft.add_argument("--top-k", type=int, default=5)
    p_fft.add_argument("--csv", type=Path, default=None)
    p_fft.add_argument("--time-col", default="time")
    p_fft.add_argument("--val-col", default="value")
    p_fft.add_argument("--times", nargs="+", type=float, default=None)
    p_fft.add_argument("--values", nargs="+", type=float, default=None)
    add_out(p_fft)

    args = parser.parse_args(argv)
    try:
        if args.cmd in ("weighted-mean", "weighted-integral"):
            if args.csv is not None:
                cols = _read_csv_cols(args.csv, [args.val_col, args.weight_col])
                vals, wts = cols[args.val_col], cols[args.weight_col]
            elif args.values is not None and args.weights is not None:
                vals, wts = args.values, args.weights
            else:
                raise ValueError("Provide either --csv or both --values and --weights")
            if args.cmd == "weighted-mean":
                res = calc_weighted_mean(vals, wts, region=args.region, units=args.units, weight_kind=args.weight_kind)
            else:
                res = calc_weighted_integral(
                    vals, wts, region=args.region, units=args.units,
                    weight_kind=args.weight_kind, result_units=args.result_units,
                )
        elif args.cmd in ("time-average", "fft-spectrum"):
            if args.csv is not None:
                cols = _read_csv_cols(args.csv, [args.time_col, args.val_col])
                ts, vals = cols[args.time_col], cols[args.val_col]
            elif args.times is not None and args.values is not None:
                ts, vals = args.times, args.values
            else:
                raise ValueError("Provide either --csv or both --times and --values")
            if args.cmd == "time-average":
                res = calc_time_average(ts, vals, region=args.region, units=args.units, time_units=args.time_units)
            else:
                res = calc_fft_spectrum(ts, vals, region=args.region, units=args.units, time_units=args.time_units, top_k=args.top_k)
        else:
            res = calc_equiv_diameter(args.measure, dimension=args.dimension, region=args.region, measure_unit=args.measure_unit)
    except (OSError, KeyError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    payload = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out is not None:
        out_path = args.out.expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
