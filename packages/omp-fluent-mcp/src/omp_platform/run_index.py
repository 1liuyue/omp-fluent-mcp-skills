"""Human-readable index for directly nested run directories.

The index is derived only from existing run evidence. Historical folder names
are preserved verbatim; no run directory is renamed, moved or rewritten.
Manual status/summary overrides live in a structured sidecar, never in the
Markdown table, so special characters and newlines survive a rebuild.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Iterable

from .evidence_io import atomic_write_json, atomic_write_text, exclusive_file_lock
from .human_summary import (
    display_text,
    format_cell,
    format_open_gates,
    format_verdict_counts,
    load_human_summary_facts,
    project_human_summary_facts,
    refresh_human_views,
)

INDEX_NAME = "INDEX.md"
OVERRIDES_NAME = "INDEX.overrides.json"
INDEX_LOCK_NAME = ".index.lock"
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
    run: dict[str, Any], manifest: dict[str, Any], summary: dict[str, Any]
) -> str:
    parts = [
        f"result={summary['current']['result_version']}",
        f"overall={summary['overall_verdict']}",
        f"open={format_open_gates(summary['closure']['open_gates'])}",
        f"gates[{format_verdict_counts(summary['gates'])}]",
        f"evidence={summary['evidence_status']}",
        f"missing={','.join(summary['missing_gates']) or '无'}",
        f"outputs={summary['output_count']}",
        f"figures={summary['figure_count']}",
        f"uninspected={len(summary['uninspected_outputs']) + len(summary['uninspected_figures'])}",
        f"events={summary['event_count']}",
    ]
    last = summary.get("last_event")
    if isinstance(last, dict) and last:
        parts.append(f"last={last.get('action') or 'unknown'}")
    migration = str(run.get("migration_source") or manifest.get("migration_source") or "")
    if migration:
        parts.append(f"migration={migration}")
    return "; ".join(parts)


def _row_from_run(run_dir: Path, *, override: dict[str, str] | None = None) -> dict[str, str]:
    facts = load_human_summary_facts(run_dir)
    summary = project_human_summary_facts(facts)
    run = facts.get("run") if isinstance(facts.get("run"), dict) else {}
    manifest = facts.get("manifest") if isinstance(facts.get("manifest"), dict) else {}
    manual = override if isinstance(override, dict) else {}
    status_value = manual.get("status")
    if status_value is None:
        status_value = summary["current"]["status"] or "UNKNOWN"
    summary_value = manual.get("summary")
    if summary_value is None:
        summary_value = _derived_summary(run, manifest, summary)
    return {
        "folder": run_dir.name,
        "case_task": _case_task(run_dir.name, run),
        "created": _created_utc(run, run_dir),
        "mode": str(run.get("mode") or "UNKNOWN"),
        "status": display_text(status_value),
        "verdict": summary["overall_verdict"],
        "summary": display_text(summary_value),
    }


def _fallback_row(run_dir: Path, *, override: dict[str, str] | None = None) -> dict[str, str]:
    created = datetime.fromtimestamp(run_dir.stat().st_mtime, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    manual = override if isinstance(override, dict) else {}
    status = manual.get("status")
    summary = manual.get("summary")
    return {
        "folder": run_dir.name,
        "case_task": _case_task(run_dir.name, {}),
        "created": created,
        "mode": "UNKNOWN",
        "status": display_text(status if status is not None else "UNKNOWN"),
        "verdict": "UNKNOWN",
        "summary": display_text(summary if summary is not None else "无 run.json，未读取证据"),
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


def _read_overrides(runs_dir: Path) -> dict[str, dict[str, str]]:
    path = runs_dir / OVERRIDES_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    entries = payload.get("runs") if isinstance(payload, dict) else None
    if not isinstance(entries, dict):
        return {}
    rows: dict[str, dict[str, str]] = {}
    for folder, entry in entries.items():
        if not isinstance(folder, str) or not isinstance(entry, dict):
            continue
        clean = {
            key: entry[key]
            for key in ("status", "summary")
            if isinstance(entry.get(key), str)
        }
        if clean:
            rows[folder] = clean
    return rows


def _write_overrides(runs_dir: Path, overrides: dict[str, dict[str, str]]) -> Path:
    target = runs_dir / OVERRIDES_NAME
    payload = {
        "schema": "run-index-overrides/1",
        "runs": {folder: dict(overrides[folder]) for folder in sorted(overrides)},
    }
    # omp-portable-adapter: the runs-root override sidecar is a portable human index, not run evidence.
    return atomic_write_json(target, payload)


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
        lines.append("| " + " | ".join(format_cell(row.get(key, "")) for key in ROW_KEYS) + " |")
    return "\n".join(lines) + "\n"


def _write_index(runs_dir: Path, rows: Iterable[dict[str, str]]) -> Path:
    target = runs_dir / INDEX_NAME
    # omp-portable-adapter: the runs-root INDEX.md is a portable human index, not run evidence.
    return atomic_write_text(target, _render_index(rows))


def _discover_rows(
    runs_dir: Path, overrides: dict[str, dict[str, str]] | None = None
) -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = {}
    if not runs_dir.is_dir():
        return rows
    manual = overrides if isinstance(overrides, dict) else {}
    for child in sorted(runs_dir.iterdir()):
        if child.is_dir() and _has_run_marker(child):
            rows[child.name] = _row_from_run(child, override=manual.get(child.name))
    return rows


def rebuild_run_index(runs_dir: str | Path) -> Path:
    """Rebuild INDEX.md from every direct child run of ``runs_dir``."""
    base = Path(runs_dir).expanduser().resolve()
    with exclusive_file_lock(base / INDEX_LOCK_NAME):
        return _write_index(base, _discover_rows(base, _read_overrides(base)).values())


def upsert_run_index(
    runs_dir: str | Path,
    run_dir: str | Path,
    status: Any = None,
    summary: Any = None,
) -> Path:
    """Refresh exactly one run row; other historical rows and overrides are preserved."""
    base = Path(runs_dir).expanduser().resolve()
    child = Path(run_dir).expanduser()
    if not child.is_absolute():
        child = base / child
    child = child.resolve()
    if child.parent != base:
        by_name = (base / child.name).resolve()
        if by_name.parent == base and by_name.is_dir():
            child = by_name
    if child.parent != base or not child.is_dir():
        raise ValueError(f"run_dir must be a direct child run of {base}: {run_dir}")

    with exclusive_file_lock(base / INDEX_LOCK_NAME):
        rows = _parse_index(base / INDEX_NAME)
        overrides = _read_overrides(base)
        entry = dict(overrides.get(child.name) or {})
        changed = False
        if status is not None:
            entry["status"] = display_text(status)
            changed = True
        if summary is not None:
            entry["summary"] = display_text(summary)
            changed = True
        if entry:
            overrides[child.name] = entry
        else:
            overrides.pop(child.name, None)
        if changed:
            _write_overrides(base, overrides)

        if _has_run_marker(child):
            rows[child.name] = _row_from_run(child, override=entry or None)
        else:
            rows[child.name] = _fallback_row(child, override=entry or None)
        return _write_index(base, rows.values())


__all__ = [
    "HEADERS",
    "INDEX_NAME",
    "OVERRIDES_NAME",
    "rebuild_run_index",
    "refresh_human_views",
    "upsert_run_index",
]
