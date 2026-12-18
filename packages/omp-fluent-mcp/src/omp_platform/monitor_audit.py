"""L3 Fluent Monitor (.out) Stability & Relative Drift (< 1%) Auditor.

Parses Fluent report-file .out tables, computes tail-window relative drift,
peak-to-peak fluctuation, and linear trend slope for every physical monitor,
and returns gate-ready stability verdicts (capped at EVIDENCE-COMPLETE).
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from omp_platform._parsing import FLOAT_TOKEN, parse_float_token

_QUOTED_RE = re.compile(r'"([^"]+)"')


@dataclass
class MonitorColumnReport:
    name: str
    samples_total: int
    window_used: int
    latest_value: float | None
    window_mean: float | None
    rel_drift: float | None
    rel_peak_to_peak: float | None
    slope_per_step: float | None
    non_finite_count: int
    verdict: str  # "EVIDENCE-COMPLETE" | "FAIL" | "UNKNOWN"
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_fluent_out(path: str | Path) -> tuple[list[str], dict[str, list[float]]]:
    source = Path(path).expanduser().resolve()
    # Retry the full stream with GBK only when strict UTF-8 fails.
    try:
        with source.open(encoding="utf-8-sig") as stream:
            return _read_rows(stream)
    except UnicodeDecodeError:
        with source.open(encoding="gbk", errors="replace") as stream:
            return _read_rows(stream)


def _read_rows(stream):
    columns = []
    series = {}
    for line in stream:
        s = line.strip()
        if not s:
            continue
        if s.startswith("(") and '"' in s and not s.lower().startswith("(title"):
            quoted = _QUOTED_RE.findall(s)
            if not series and len(quoted) >= 2:
                columns = quoted
            continue
        parts = s.split()
        if len(parts) >= 2 and all(FLOAT_TOKEN.match(p) for p in parts):
            if not series:
                if len(columns) != len(parts):
                    columns = ["iteration"] + [f"col_{i}" for i in range(1, len(parts))]
                series = {col: [] for col in columns}
            if len(parts) == len(columns):
                for col, token in zip(columns, parts):
                    series[col].append(parse_float_token(token))
    return (columns, series) if series else ([], {})


_INDEX_COL_NAMES = frozenset({"iteration", "iter", "time-step", "time_step", "timestep", "flow-time", "flow_time", "time"})


def relative_drift(values: list[float], *, near_zero: float = 1e-30) -> float:
    """Half-window mean drift normalized by the largest absolute mean."""
    if len(values) < 2:
        return 0.0
    mid = len(values) // 2
    first = sum(values[:mid]) / mid
    second = sum(values[mid:]) / (len(values) - mid)
    mean_all = sum(values) / len(values)
    return abs(second - first) / max(abs(first), abs(second), abs(mean_all), near_zero)


def audit_monitor_file(
    path: str | Path,
    *,
    window: int = 50,
    max_drift_rel: float = 0.01,
    max_p2p_rel: float | None = None,
    mode: str = "steady",
    min_iteration: int | None = None,
) -> dict[str, Any]:
    src = Path(path).expanduser().resolve()
    columns, series = parse_fluent_out(src)
    cursor: dict[str, Any] = {}
    if min_iteration is not None:
        if isinstance(min_iteration, bool) or not isinstance(min_iteration, int) or min_iteration < 0:
            raise ValueError("min_iteration must be a non-negative integer or None")
        index_name = columns[0] if columns else "iteration"
        iterations = series.get(index_name, [])
        latest_by_iteration = {int(value): idx for idx, value in enumerate(iterations)}
        kept = sorted(latest_by_iteration.values())
        active = [idx for idx in kept if int(iterations[idx]) > min_iteration]
        cursor = {
            "valid_from_iter": min_iteration,
            "discarded_pre_mutation_rows": len(kept) - len(active),
            "discarded_duplicate_rows": len(iterations) - len(kept),
        }
        series = {name: [values[idx] for idx in active] for name, values in series.items()}
    if not columns or len(columns) < 2:
        return {
            "path": str(src),
            "status": "UNKNOWN",
            "reason": "No numeric monitor columns parsed from .out file.",
            "monitors": [],
            **cursor,
        }

    # Skip leading/auxiliary iteration, time-step, and flow-time index columns
    index_col = columns[0]
    data_cols = [
        col
        for col in columns[1:]
        if col.strip().lower().replace(" ", "-") not in _INDEX_COL_NAMES
    ]
    mode_key = str(mode or "steady").strip().lower()
    reports: list[MonitorColumnReport] = []

    for col in data_cols:
        vals = series[col]
        non_finite = sum(1 for v in vals if not math.isfinite(v))
        finite_vals = [v for v in vals if math.isfinite(v)]
        if non_finite > 0:
            reports.append(
                MonitorColumnReport(
                    name=col,
                    samples_total=len(vals),
                    window_used=0,
                    latest_value=None,
                    window_mean=None,
                    rel_drift=None,
                    rel_peak_to_peak=None,
                    slope_per_step=None,
                    non_finite_count=non_finite,
                    verdict="FAIL",
                    reason=f"Detected {non_finite} non-finite values.",
                )
            )
            continue

        if len(finite_vals) < 6:
            reports.append(
                MonitorColumnReport(
                    name=col,
                    samples_total=len(finite_vals),
                    window_used=len(finite_vals),
                    latest_value=finite_vals[-1] if finite_vals else None,
                    window_mean=(sum(finite_vals) / len(finite_vals)) if finite_vals else None,
                    rel_drift=None,
                    rel_peak_to_peak=None,
                    slope_per_step=None,
                    non_finite_count=0,
                    verdict="UNKNOWN",
                    reason="Fewer than 6 samples; insufficient window for drift test.",
                )
            )
            continue

        win = finite_vals[-window:]
        n = len(win)
        mean_all = sum(win) / n
        rel_drift = relative_drift(win)
        rel_p2p = (max(win) - min(win)) / max(abs(mean_all), 1e-30)

        xs = list(range(n))
        mx = (n - 1) / 2.0
        sxx = sum((x - mx) ** 2 for x in xs)
        slope = sum((x - mx) * (y - mean_all) for x, y in zip(xs, win)) / sxx if sxx > 0 else 0.0

        failed_reasons: list[str] = []
        if mode_key == "transient":
            verdict = "EVIDENCE-COMPLETE"
            reason = f"transient monitor finite over {len(finite_vals)} samples (steady drift check skipped)"
        else:
            if rel_drift > max_drift_rel:
                failed_reasons.append(f"rel_drift={rel_drift:.4%} > {max_drift_rel:.2%}")
            if max_p2p_rel is not None and rel_p2p > max_p2p_rel:
                failed_reasons.append(f"rel_peak_to_peak={rel_p2p:.4%} > {max_p2p_rel:.2%}")
            verdict = "FAIL" if failed_reasons else "EVIDENCE-COMPLETE"
            reason = "; ".join(failed_reasons) if failed_reasons else f"stable over last {n} steps (drift={rel_drift:.4%})"

        reports.append(
            MonitorColumnReport(
                name=col,
                samples_total=len(finite_vals),
                window_used=n,
                latest_value=round(win[-1], 6),
                window_mean=round(mean_all, 6),
                rel_drift=round(rel_drift, 6),
                rel_peak_to_peak=round(rel_p2p, 6),
                slope_per_step=round(slope, 8),
                non_finite_count=0,
                verdict=verdict,
                reason=reason,
            )
        )

    verdicts = {r.verdict for r in reports}
    if "FAIL" in verdicts:
        overall = "FAIL"
    elif "UNKNOWN" in verdicts or not reports:
        overall = "UNKNOWN"
    else:
        overall = "EVIDENCE-COMPLETE"

    finite_drifts = [r.rel_drift for r in reports if r.rel_drift is not None and math.isfinite(r.rel_drift)]
    max_drift = round(max(finite_drifts), 6) if finite_drifts else None
    return {
        "path": str(src),
        "index_column": index_col,
        "window_requested": window,
        "max_drift_rel_threshold": max_drift_rel,
        "status": overall,
        "max_observed_rel_drift": max_drift,
        "monitors": [r.to_dict() for r in reports],
        **cursor,
    }
