"""Single in-process convergence verdict for live and saved Fluent runs.

Adapters over the portable stdlib kernel
``.omp/skills/fluent-sim-flow/scripts/evidence_checks/convergence.py``. Both
entry points emit the same ``convergence_check`` / ``series`` payloads, so the
live solver guard and offline replay cannot disagree on ``solve_outcome``,
``valid_from_iter``, or ``monitor_audits``.

Return contract for ``GuardedFluentRun.audit_convergence``::

    {"convergence_check": {...}, "series": {...}, "residual_rows": [...]}

``convergence_check`` is written to ``derived/convergence_check.json``,
``series`` to ``derived/series.json``; ``residual_rows`` is the deduped,
cursor-independent row history (rows carry an ``iteration`` key and ``None``
for non-finite cells).
"""
from __future__ import annotations

import math
import sys
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omp_platform.monitor_audit import audit_monitor_file

_SKILL_SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / ".omp"
    / "skills"
    / "fluent-sim-flow"
    / "scripts"
)
if str(_SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS))

from evidence_checks.convergence import (  # noqa: E402
    DEFAULT_WINDOW,
    SOLVE_OUTCOMES,
    adjudicate_rows,
    decode_transcript_bytes,
    parse_residual_table,
)

DEFAULT_CONTINUITY_TARGET = 1.0e-3
_ITERATION_KEYS = ("iter", "iteration")
_SERIES_TAIL = 20


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _iteration(row: Mapping[str, Any]) -> int:
    for key in _ITERATION_KEYS:
        if key in row:
            value = row[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                break
            return int(value)
    raise ValueError("residual row is missing an integer iter/iteration cursor")


def _normalise_rows(
    residual_rows: Iterable[Mapping[str, Any]],
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Dedupe live monitor rows last-wins and record non-finite cells as None."""
    columns: list[str] = []
    by_iteration: dict[int, dict[str, Any]] = {}
    tokens: dict[tuple[int, str], str] = {}
    for raw in residual_rows:
        if not isinstance(raw, Mapping):
            raise TypeError("residual_rows entries must be mappings")
        iteration = _iteration(raw)
        row: dict[str, Any] = {"iteration": iteration}
        for key, value in raw.items():
            if key in _ITERATION_KEYS:
                continue
            name = str(key)
            if name not in columns:
                columns.append(name)
            finite = _finite(value)
            row[name] = finite
            if finite is None:
                tokens[(iteration, name)] = "none" if value is None else repr(value)
        by_iteration[iteration] = row
    rows = [by_iteration[key] for key in sorted(by_iteration)]
    non_finite = [
        {"iteration": row["iteration"], "column": name,
         "token": tokens.get((row["iteration"], name), "nonfinite")}
        for row in rows
        for name in columns
        if name in row and row[name] is None
    ]
    return columns, rows, non_finite


def _read_transcript(
    path: str | Path, byte_offset: int = 0
) -> tuple[str, dict[str, Any]]:
    resolved = Path(path).expanduser().resolve()
    raw = resolved.read_bytes()
    if (
        isinstance(byte_offset, bool)
        or not isinstance(byte_offset, int)
        or byte_offset < 0
        or byte_offset > len(raw)
    ):
        raise ValueError(f"byte_offset {byte_offset!r} outside transcript length {len(raw)}")
    text, encoding = decode_transcript_bytes(raw[byte_offset:])
    return text, {
        "path": str(resolved),
        "start_byte": byte_offset,
        "end_byte": len(raw),
        "encoding": encoding,
    }


def _monitor_audits(
    monitor_files: Iterable[str | Path] | None, valid_from_iter: int
) -> list[dict[str, Any]]:
    audits: list[dict[str, Any]] = []
    items = [monitor_files] if isinstance(monitor_files, (str, Path)) else (monitor_files or [])
    for path in sorted((Path(item) for item in items), key=str):
        try:
            audits.append(audit_monitor_file(path, min_iteration=valid_from_iter))
        except Exception as exc:
            audits.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
    return audits


def _continuity_stats(active_rows: list[dict[str, Any]]) -> dict[str, Any]:
    pairs = [
        (int(row["iteration"]), row["continuity"])
        for row in active_rows
        if isinstance(row.get("continuity"), float) and math.isfinite(row["continuity"])
    ]
    if not pairs:
        return {"min": None, "min_iter": None, "max": None, "mean": None, "last": None}
    values = [value for _, value in pairs]
    minimum = min(pairs, key=lambda pair: pair[1])
    return {
        "min": round(minimum[1], 6),
        "min_iter": minimum[0],
        "max": round(max(values), 6),
        "mean": round(sum(values) / len(values), 6),
        "last": round(pairs[-1][1], 6),
    }


def _continuity_target_from_doc(run_doc: Mapping[str, Any] | None) -> float:
    if isinstance(run_doc, Mapping):
        for item in run_doc.get("criteria") or []:
            if not isinstance(item, Mapping):
                continue
            if item.get("id") == "crit_continuity" or item.get("metric_id") in {
                "continuity",
                "continuity_residual",
            }:
                value = _finite(item.get("threshold"))
                if value is not None and value > 0.0:
                    return value
    return DEFAULT_CONTINUITY_TARGET


def _assemble(
    columns: list[str],
    rows: list[dict[str, Any]],
    non_finite: list[dict[str, Any]],
    *,
    valid_from_iter: int,
    continuity_target: float,
    monitor_files: Iterable[str | Path] | None,
    transcript_text: str,
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    if (
        isinstance(valid_from_iter, bool)
        or not isinstance(valid_from_iter, int)
        or valid_from_iter < 0
    ):
        raise ValueError("valid_from_iter must be a non-negative integer")
    target = float(continuity_target)
    if not math.isfinite(target) or target <= 0.0:
        raise ValueError("continuity_target must be a positive finite number")
    active = [row for row in rows if row["iteration"] > valid_from_iter]
    active_non_finite = [
        item for item in non_finite if item["iteration"] > valid_from_iter
    ]
    window = max(1, min(DEFAULT_WINDOW, len(active)))
    criteria = [
        {
            "id": "residual-continuity",
            "kind": "residual",
            "metric_id": "continuity",
            "operator": "<=",
            "threshold": target,
            "window": window,
        }
    ]
    residual = adjudicate_rows(
        columns, active, active_non_finite, criteria, text=transcript_text
    )
    monitor_audits = _monitor_audits(monitor_files, valid_from_iter)
    monitor_failed = any(
        audit.get("status") == "FAIL" or "error" in audit for audit in monitor_audits
    )
    outcome = residual["solve_outcome"]
    if outcome == "diverged":
        detail = (
            "nonfinite_or_transcript_divergence"
            if (active_non_finite or residual["divergence_phrase"])
            else "residual_rise"
        )
    elif not active:
        outcome, detail = "unconverged", "no_post_mutation_iterations"
    elif monitor_failed:
        outcome, detail = "unconverged", "monitor_drifting_or_nonfinite"
    elif outcome == "converged":
        detail = "criteria_met"
    elif outcome == "stalled":
        detail = "limit_cycle_plateau"
    else:
        detail = "residual_window_unmet"
    if outcome not in SOLVE_OUTCOMES:
        raise RuntimeError(f"illegal solve_outcome {outcome}")
    last = active[-1] if active else {}
    nonfinite_count = sum(
        1
        for row in active
        for key, value in row.items()
        if key != "iteration"
        and (value is None or (isinstance(value, float) and not math.isfinite(value)))
    )
    observed = _utc_now()
    convergence_check = {
        "schema_version": 1,
        "observed_utc": observed,
        "solve_outcome": outcome,
        "outcome_detail": detail,
        "valid_from_iter": valid_from_iter,
        "active_iteration_count": len(active),
        "n_iterations": len(active),
        "last_iter": int(last["iteration"]) if last else None,
        "nonfinite_residual_count": nonfinite_count,
        "continuity": _continuity_stats(active),
        "last_residuals": dict(last),
        "transcript_diagnostics": diagnostics,
        "monitor_audits": monitor_audits,
        "columns": list(columns),
        "residual_outcome": residual["solve_outcome"],
        "reason": residual["reason"],
        "equations": residual["equations"],
        "rising": residual["rising"],
        "divergence_phrase": residual["divergence_phrase"],
    }
    series = {
        "observed_utc": observed,
        "dedupe_key": "iteration",
        "valid_from_iter": valid_from_iter,
        "tail": [dict(row) for row in active[-_SERIES_TAIL:]],
    }
    return {
        "convergence_check": convergence_check,
        "series": series,
        "residual_rows": rows,
    }


def evaluate_live_convergence(
    residual_rows: Iterable[Mapping[str, Any]],
    *,
    valid_from_iter: int,
    continuity_target: float,
    monitor_files: Iterable[str | Path] | None,
    transcript_path: str | Path | None,
) -> dict[str, Any]:
    """Adjudicate live solver monitor rows with the portable convergence kernel."""
    columns, rows, non_finite = _normalise_rows(residual_rows)
    text = ""
    diagnostics: dict[str, Any] = {
        "path": None,
        "start_byte": 0,
        "end_byte": 0,
        "encoding": None,
    }
    if transcript_path is not None:
        try:
            text, diagnostics = _read_transcript(transcript_path)
        except OSError as exc:
            diagnostics = {
                "path": str(transcript_path),
                "error": f"{type(exc).__name__}: {exc}",
            }
    return _assemble(
        columns,
        rows,
        non_finite,
        valid_from_iter=valid_from_iter,
        continuity_target=continuity_target,
        monitor_files=monitor_files,
        transcript_text=text,
        diagnostics=diagnostics,
    )


def evaluate_saved_convergence(
    transcript_path: str | Path,
    *,
    byte_offset: int = 0,
    valid_from_iter: int = 0,
    monitor_files: Iterable[str | Path] | None = None,
    run_doc: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay a saved transcript segment through the same kernel and structures."""
    text, diagnostics = _read_transcript(transcript_path, byte_offset)
    columns, rows, non_finite = parse_residual_table(text)
    return _assemble(
        columns,
        rows,
        non_finite,
        valid_from_iter=valid_from_iter,
        continuity_target=_continuity_target_from_doc(run_doc),
        monitor_files=monitor_files,
        transcript_text=text,
        diagnostics=diagnostics,
    )
