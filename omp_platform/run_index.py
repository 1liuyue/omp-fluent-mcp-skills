"""Human-readable index for directly nested run directories.

The index is derived only from existing run evidence. Historical folder names
are preserved verbatim; no run directory is renamed, moved or rewritten.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Iterable

from .evidence_io import RunArtifactStore, atomic_write_text
from .gate_evaluator import gate_state
from .human_summary import (
    _cell,
    _gate_entries,
    _open_gate_text,
    _output_groups,
    _read_events,
    _read_json,
    _text,
    _uninspected_groups,
    _verdict_counts,
)

INDEX_NAME = "INDEX.md"
HEADERS = (
    "Run 文件夹",
    "Case/Task",
    "创建 UTC",
    "mode",
    "status",
    "overall verdict",
    "结果摘要",
)
ROW_KEYS = ("folder", "case_task", "created", "mode", "status", "verdict", "summary")
_STAMP_RE = re.compile(r"^(?P<prefix>.+)-(?P<stamp>\d{4}-\d{4}(?:-\d{2})?)$")


def _has_run_marker(run_dir: Path) -> bool:
    return (run_dir / "run.json").is_file() or (run_dir / ".evidence" / "run.json").is_file()


def _created_utc(run: dict[str, Any], run_dir: Path) -> str:
    created = run.get("created_utc")
    if isinstance(created, str) and created.strip():
        return created.strip()
    return datetime.fromtimestamp(run_dir.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _created_key(value: Any) -> tuple[int, float, str]:
    text = str(value or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return (1, 0.0, text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (0, parsed.astimezone(timezone.utc).timestamp(), text)


def _case_task(folder: str, run: dict[str, Any]) -> str:
    """Infer only explicit case/task tokens; never invent physical quantities."""
    match = _STAMP_RE.match(folder)
    prefix = match.group("prefix") if match else folder
    parts = prefix.split("-")
    if len(parts) >= 2:
        case, task = parts[0], "-".join(parts[1:])
    else:
        case, task = prefix, ""

    objective = run.get("objective") if isinstance(run.get("objective"), dict) else {}
    decision = str(objective.get("decision") or "").strip()
    if case and task:
        return f"{case} / {task}"
    if case and decision:
        return f"{case} (objective: {decision})"
    if decision:
        return decision
    return case or folder


def _derived_summary(
    store: RunArtifactStore,
    run: dict[str, Any],
    manifest: dict[str, Any],
    gates: list[dict[str, Any]],
    groups: list[tuple[str, dict[str, Any]]],
    events: list[dict[str, Any]],
    state: dict[str, Any],
) -> str:
    manifest_current = manifest.get("current") if isinstance(manifest.get("current"), dict) else {}
    version = str(
        _read_json(store, "current.json").get("result_version")
        or manifest_current.get("result_version")
        or store.current_version
    )
    uninspected = len(_uninspected_groups(groups))
    parts = [
        f"result={version}",
        f"overall={state['overall']}",
        f"open={_open_gate_text(state['closure']['open_gates'])}",
        f"gates[{_verdict_counts(gates)}]",
        f"outputs={len([entry for group, entry in groups if group == 'outputs'])}",
        f"figures={len([entry for group, entry in groups if group == 'figures'])}",
        f"uninspected={uninspected}",
        f"events={len(events)}",
    ]
    if events:
        parts.append(f"last={events[-1].get('action') or 'unknown'}")
    migration = str(run.get("migration_source") or manifest.get("migration_source") or "")
    if migration:
        parts.append(f"migration={migration}")
    return "; ".join(parts)


def _row_from_run(
    run_dir: Path,
    *,
    status: Any = None,
    summary: Any = None,
) -> dict[str, str]:
    store = RunArtifactStore(run_dir)
    run = _read_json(store, "run.json")
    gates_doc = _read_json(store, "gates.json")
    outputs_doc = _read_json(store, "outputs.json")
    current = _read_json(store, "current.json")
    manifest = _read_json(store, "manifest.json")
    events = _read_events(store)

    gates = _gate_entries(gates_doc)
    groups = _output_groups(outputs_doc)
    declared = run.get("gates_declared") if isinstance(run.get("gates_declared"), list) else None
    state = gate_state(gates, declared=declared)
    manifest_current = manifest.get("current") if isinstance(manifest.get("current"), dict) else {}
    status_value = status if status is not None else (
        current.get("status") or manifest_current.get("status") or run.get("status") or "UNKNOWN"
    )
    summary_value = summary if summary is not None else _derived_summary(
        store, run, manifest, gates, groups, events, state
    )
    return {
        "folder": run_dir.name,
        "case_task": _case_task(run_dir.name, run),
        "created": _created_utc(run, run_dir),
        "mode": str(run.get("mode") or "UNKNOWN"),
        "status": _text(status_value),
        "verdict": state["overall"],
        "summary": _text(summary_value),
    }


def _fallback_row(run_dir: Path, *, status: Any, summary: Any) -> dict[str, str]:
    created = datetime.fromtimestamp(run_dir.stat().st_mtime, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return {
        "folder": run_dir.name,
        "case_task": _case_task(run_dir.name, {}),
        "created": created,
        "mode": "UNKNOWN",
        "status": _text(status if status is not None else "UNKNOWN"),
        "verdict": "UNKNOWN",
        "summary": _text(summary if summary is not None else "无 run.json，未读取证据"),
    }


def _split_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    buffer: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] == "|":
            buffer.append("|")
            index += 2
            continue
        if text[index] == "|":
            cells.append("".join(buffer))
            buffer = []
        else:
            buffer.append(text[index])
        index += 1
    cells.append("".join(buffer))
    return cells


def _unescape_cell(value: str) -> str:
    text = value.strip().replace("<br>", "\n").replace("\\|", "|")
    if len(text) >= 2 and text[0] == "`" and text[-1] == "`":
        text = text[1:-1]
    return text.strip()


def _parse_index(path: Path) -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = {}
    if not path.is_file():
        return rows
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        if not line.strip().startswith("|"):
            continue
        cells = [_unescape_cell(cell) for cell in _split_row(line)]
        if len(cells) != len(ROW_KEYS):
            continue
        if cells[0] in HEADERS or set(cells[0]) <= {"-", ":", " "}:
            continue
        folder = cells[0]
        if not folder:
            continue
        rows[folder] = dict(zip(ROW_KEYS, cells))
    return rows


def _render_index(rows: Iterable[dict[str, str]]) -> str:
    ordered = sorted(rows, key=lambda row: (_created_key(row.get("created")), row.get("folder", "")))
    lines = [
        "# Run 索引",
        "",
        "> 自动生成；按创建 UTC 升序排列，历史目录名原样保留。",
        "",
        "| " + " | ".join(HEADERS) + " |",
        "| " + " | ".join("---" for _ in HEADERS) + " |",
    ]
    for row in ordered:
        lines.append("| " + " | ".join(_cell(row.get(key, "")) for key in ROW_KEYS) + " |")
    return "\n".join(lines) + "\n"


def _write_index(runs_dir: Path, rows: Iterable[dict[str, str]]) -> Path:
    target = runs_dir / INDEX_NAME
    # omp-portable-adapter: the runs-root INDEX.md is a portable human index, not run evidence.
    return atomic_write_text(target, _render_index(rows))


def _discover_rows(runs_dir: Path) -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = {}
    if not runs_dir.is_dir():
        return rows
    for child in sorted(runs_dir.iterdir()):
        if child.is_dir() and _has_run_marker(child):
            rows[child.name] = _row_from_run(child)
    return rows


def rebuild_run_index(runs_dir: str | Path) -> Path:
    """Rebuild INDEX.md from every direct child run of ``runs_dir``."""
    base = Path(runs_dir).expanduser().resolve()
    return _write_index(base, _discover_rows(base).values())


def upsert_run_index(
    runs_dir: str | Path,
    run_dir: str | Path | None = None,
    status: Any = None,
    summary: Any = None,
) -> Path:
    """Refresh one run row without duplicates, preserving other historical rows."""
    base = Path(runs_dir).expanduser().resolve()
    target = base / INDEX_NAME
    rows = _parse_index(target)
    rows.update(_discover_rows(base))

    if run_dir is not None:
        child = Path(run_dir).expanduser()
        child = (base / child if not child.is_absolute() else child).resolve()
        if child.parent != base:
            by_name = (base / child.name).resolve()
            if by_name.is_dir() and by_name.parent == base:
                child = by_name
        if child.parent == base and child.is_dir():
            if _has_run_marker(child):
                row = _row_from_run(child)
            else:
                row = _fallback_row(child, status=status, summary=summary)
            if status is not None:
                row["status"] = _text(status)
            if summary is not None:
                row["summary"] = _text(summary)
            rows[child.name] = row

    return _write_index(base, rows.values())


__all__ = ["HEADERS", "INDEX_NAME", "rebuild_run_index", "upsert_run_index"]
