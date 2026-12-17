"""Mechanical, model-independent convergence check.

Scans only the transcript bytes after ``byte_offset`` (this solve segment).
Column names come from the residual table header. Thresholds and windows come
from ``run.json`` criteria (``kind`` of ``residual`` or ``monitor``). A
"solution is converged" phrase is recorded and never decides the outcome.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from evidence_checks.numbers import _criterion_matches

HEADER_RE = re.compile(r"^\s*iter\s+(?P<cols>.+?)\s*$", re.IGNORECASE)
NUM_RE = re.compile(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?$")
NONFINITE_RE = re.compile(r"^[-+]?(?:nan|inf|infinity|1\.#(?:qnan|snan|inf|ind))$", re.IGNORECASE)
DIVERGENCE_RE = re.compile(
    r"divergence\s+detected|floating\s+point\s+exception",
    re.IGNORECASE,
)
SOLVE_OUTCOMES = ("converged", "unconverged", "stalled", "diverged")
DEFAULT_WINDOW = 50
DEFAULT_RISE_STEPS = 5
DEFAULT_STALL_RELATIVE = 0.05
def decode_transcript_bytes(raw: bytes) -> tuple[str, str]:
    for enc in ("mbcs", "utf-8", "gbk"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
        except LookupError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8+replace"
def _segment(transcript: str | bytes, byte_offset: int) -> tuple[str, int, str]:
    if isinstance(transcript, str):
        raw = transcript.encode("utf-8")
        encoding = "utf-8"
    elif isinstance(transcript, (bytes, bytearray)):
        raw = bytes(transcript)
        encoding = ""
    else:
        raise TypeError("transcript must be str or bytes")
    if byte_offset < 0 or byte_offset > len(raw):
        raise ValueError(f"byte_offset {byte_offset} outside transcript length {len(raw)}")
    chunk = raw[byte_offset:]
    if isinstance(transcript, str):
        text = chunk.decode("utf-8")
    else:
        text, encoding = decode_transcript_bytes(chunk)
    return text, len(raw), encoding
def parse_residual_table(text: str, *, valid_from_iter: int = 0) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return columns, rows, and non-finite records; dedupe and drop pre-cursor rows.

    Windows ``1.#QNAN``/``-1.#IND``/``1.#INF`` cells become ``None``.
    """
    fields: list[str] = []
    seen: list[str] = []
    rows: list[dict[str, Any]] = []
    non_finite: list[dict[str, Any]] = []
    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            cols: list[str] = []
            for tok in header.group("cols").split():
                if tok.lower() in {"time/iter", "time", "iter"}:
                    break
                cols.append(tok)
            if cols:
                fields = cols
                for name in cols:
                    if name not in seen:
                        seen.append(name)
            continue
        if not fields:
            continue
        parts = line.split()
        if len(parts) < 1 + len(fields) or not parts[0].isdigit():
            continue
        tokens = parts[1 : 1 + len(fields)]
        parsed: dict[str, Any] = {"iteration": int(parts[0])}
        skip = False
        for col, tok in zip(fields, tokens):
            if NONFINITE_RE.match(tok) or (NUM_RE.match(tok) and not math.isfinite(float(tok))):
                parsed[col] = None
                non_finite.append({"iteration": parsed["iteration"], "column": col, "token": tok})
            elif NUM_RE.match(tok):
                parsed[col] = float(tok)
            else:
                skip = True
                break
        if skip:
            continue
        rows.append(parsed)
    unique = {row["iteration"]: row for row in rows}
    rows = [unique[key] for key in sorted(unique) if key > valid_from_iter]
    non_finite = [item for item in non_finite if item["iteration"] > valid_from_iter
                  and item["iteration"] in unique and unique[item["iteration"]].get(item["column"]) is None]
    return seen, rows, non_finite
def criteria_from_documents(
    doc: dict[str, Any] | None,
    residual_settings: dict[str, Any] | None = None,
    *,
    window: int = DEFAULT_WINDOW,
) -> list[dict[str, Any]]:
    """Prefer ``kind`` residual/monitor criteria. Otherwise synthesize one residual
    criterion per equation ``absolute_criteria`` in the frozen settings file.
    """
    raw = []
    if isinstance(doc, dict):
        raw = [item for item in doc.get("criteria") or [] if isinstance(item, dict)]
    typed = [item for item in raw if item.get("kind") in {"residual", "monitor"}]
    if any(item.get("kind") == "residual" for item in typed):
        return typed
    equations = {}
    if isinstance(residual_settings, dict):
        equations = residual_settings.get("equations") or {}
    synthesized: list[dict[str, Any]] = []
    if isinstance(equations, dict):
        for name, spec in equations.items():
            if not isinstance(spec, dict) or "absolute_criteria" not in spec:
                continue
            synthesized.append({
                "id": f"residual-{name}",
                "kind": "residual",
                "metric_id": name,
                "operator": "<",
                "threshold": spec["absolute_criteria"],
                "window": window,
                "source": "derived/residual-settings.json",
            })
    return typed + synthesized
def _columns_for(criterion: dict[str, Any]) -> list[str]:
    metric = criterion.get("metric_id")
    if isinstance(metric, str) and metric.strip():
        return [metric]
    if isinstance(metric, list):
        return [str(item) for item in metric if str(item).strip()]
    return []
def _window(criterion: dict[str, Any]) -> int:
    window = criterion.get("window", DEFAULT_WINDOW)
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise ValueError(f"criterion {criterion.get('id')!r} window must be an integer >= 1")
    return window
def _relative_span(values: list[float], near_zero: float) -> float:
    if any(not math.isfinite(value) for value in values):
        return math.inf
    span = max(values) - min(values)
    scale = max(abs(values[0]), near_zero)
    if scale == 0.0:
        return 0.0 if span == 0.0 else math.inf
    return span / scale
def _jsonable(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
def adjudicate_rows(
    columns: list[str], rows: list[dict[str, Any]], non_finite: list[dict[str, Any]],
    criteria: list[dict[str, Any]] | None, monitors: dict[str, list[float]] | None = None,
    *, text: str = "", rise_steps: int = DEFAULT_RISE_STEPS, stall_relative: float = DEFAULT_STALL_RELATIVE,
) -> dict[str, Any]:
    """Adjudicate already-parsed residual rows against frozen criteria."""
    if rise_steps < 2:
        raise ValueError("rise_steps must be >= 2")
    criteria = list(criteria or [])
    residual = [item for item in criteria if item.get("kind") == "residual"]
    monitor_criteria = [item for item in criteria if item.get("kind") == "monitor"]
    equations: list[dict[str, Any]] = []
    residual_met = True
    if not residual:
        residual_met = False
    for criterion in residual:
        operator = str(criterion.get("operator") or "<")
        threshold = criterion.get("threshold")
        window = _window(criterion)
        cols = _columns_for(criterion)
        if not cols:
            residual_met = False
            equations.append({
                "id": criterion.get("id"),
                "column": None,
                "operator": operator,
                "threshold": threshold,
                "window": window,
                "samples": 0,
                "met": False,
                "last": None,
                "reason": "criterion has no metric_id",
            })
            continue
        for column in cols:
            present = column in columns
            series = [row.get(column) for row in rows if column in row]
            finite = [value for value in series if isinstance(value, float) and math.isfinite(value)]
            sample = finite[-window:]
            met = False
            reason = "column absent from this segment"
            last = sample[-1] if sample else None
            if not present:
                residual_met = False
            elif len(sample) < window:
                reason = f"window incomplete ({len(sample)}<{window})"
                residual_met = False
            elif not _criterion_matches(sample[-1], operator, threshold) or any(
                not _criterion_matches(value, operator, threshold) for value in sample
            ):
                reason = "window does not satisfy the frozen criterion"
                residual_met = False
            else:
                met = True
                reason = "window satisfied"
            equations.append({
                "id": criterion.get("id"),
                "column": column,
                "operator": operator,
                "threshold": threshold,
                "window": window,
                "samples": len(sample),
                "met": met,
                "last": _jsonable(last),
                "reason": reason,
            })

    monitor_reports: list[dict[str, Any]] = []
    monitors_met = True
    supplied = monitors or {}
    for criterion in monitor_criteria:
        name = criterion.get("metric_id")
        window = _window(criterion)
        threshold = criterion.get("threshold")
        operator = str(criterion.get("operator") or "rel<=")
        near_zero = float(criterion.get("near_zero") or 0.0)
        series = supplied.get(name) if isinstance(name, str) else None
        entry: dict[str, Any] = {
            "id": criterion.get("id"),
            "metric_id": name,
            "operator": operator,
            "threshold": threshold,
            "window": window,
            "met": False,
            "relative_change": None,
            "reason": "monitor series missing",
        }
        if not isinstance(series, list) or len(series) < window:
            monitors_met = False
            if isinstance(series, list):
                entry["reason"] = f"window incomplete ({len(series)}<{window})"
        else:
            sample = [float(value) for value in series[-window:]]
            change = _relative_span(sample, near_zero)
            entry["relative_change"] = _jsonable(change)
            if operator not in {"rel<=", "rel<"}:
                entry["reason"] = f"unsupported monitor operator {operator!r}"
                monitors_met = False
            elif not math.isfinite(change):
                entry["reason"] = "monitor relative change is not finite"
                monitors_met = False
            elif (operator == "rel<=" and change <= float(threshold)) or (
                operator == "rel<" and change < float(threshold)
            ):
                entry["met"] = True
                entry["reason"] = "window relative change within the frozen threshold"
            else:
                entry["reason"] = "window relative change exceeds the frozen threshold"
                monitors_met = False
        monitor_reports.append(entry)

    primary = "continuity" if "continuity" in columns else (columns[0] if columns else None)
    rise_values: list[float] = []
    if primary:
        for row in rows:
            value = row.get(primary)
            if isinstance(value, float) and math.isfinite(value):
                rise_values.append(value)
    rising = False
    if len(rise_values) >= rise_steps:
        tail = rise_values[-rise_steps:]
        rising = all(tail[i] > tail[i - 1] for i in range(1, len(tail)))
    phrase = "solution is converged" in text.lower()
    phrase_hit = bool(DIVERGENCE_RE.search(text))

    if non_finite or phrase_hit or (rising and not residual_met):
        outcome = "diverged"
    elif residual and residual_met and monitors_met:
        outcome = "converged"
    else:
        stall_window = max((item["window"] for item in equations), default=rise_steps)
        stalled = False
        if primary and len(rise_values) >= stall_window and not residual_met:
            change = _relative_span(rise_values[-stall_window:], 0.0)
            stalled = math.isfinite(change) and change <= stall_relative
        outcome = "stalled" if stalled and equations else "unconverged"

    if outcome not in SOLVE_OUTCOMES:
        raise RuntimeError(f"illegal solve_outcome {outcome}")
    return {
        "schema_version": 1, "solve_outcome": outcome,
        "solver_declared_in_segment": phrase, "columns": columns,
        "rows_in_segment": len(rows), "equations": equations,
        "monitors": monitor_reports, "non_finite": non_finite,
        "rising": {"column": primary, "detected": rising, "steps": rise_steps},
        "divergence_phrase": phrase_hit,
        "reason": _outcome_reason(outcome, residual, residual_met, monitors_met, non_finite, rising, phrase_hit),
    }
def check_convergence(
    transcript: str | bytes, criteria: list[dict[str, Any]] | None, *, byte_offset: int = 0,
    monitors: dict[str, list[float]] | None = None, rise_steps: int = DEFAULT_RISE_STEPS, stall_relative: float = DEFAULT_STALL_RELATIVE,
) -> dict[str, Any]:
    """Return a JSON-safe convergence report for one transcript segment."""
    text, end_byte, encoding = _segment(transcript, byte_offset)
    columns, rows, non_finite = parse_residual_table(text)
    report = adjudicate_rows(columns, rows, non_finite, criteria, monitors, text=text,
                             rise_steps=rise_steps, stall_relative=stall_relative)
    report["evidence_span"] = {"start_byte": byte_offset, "end_byte": end_byte, "encoding": encoding}
    return report
def _outcome_reason(outcome: str, residual: list, residual_met: bool, monitors_met: bool, non_finite: list, rising: bool, phrase_hit: bool) -> str:
    if non_finite:
        return "non-finite residual in this segment"
    if phrase_hit:
        return "divergence phrase in this segment"
    if rising:
        return "residual rose strictly over the frozen rise window"
    if not residual:
        return "no residual criteria frozen in run.json"
    if outcome == "converged":
        return "residual window and declared monitors meet frozen criteria"
    if not monitors_met:
        return "a declared monitor is missing or not stable"
    if outcome == "stalled":
        return "residual window is flat and still above the frozen criteria"
    if not residual_met:
        return "residual window does not meet frozen criteria"
    return outcome
def write_convergence_check(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


import sys as _sys  # noqa: E402

_sys.modules.setdefault("evidence_checks.convergence", _sys.modules[__name__])
_sys.modules.setdefault("omp_platform.checks.evidence_checks.convergence", _sys.modules[__name__])
