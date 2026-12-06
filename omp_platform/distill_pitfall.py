"""Self-evolving pitfalls & contracts flywheel (distill_pitfall).

Extracts structured lessons learned from resolved run reviews
(``reviews/04-correction-*.md``) and ``transcript_diagnosis.json``, validates
against the ``omp_platform/data/pitfalls.json`` schema, and optionally appends
(or previews in dry-run mode) new pitfall entries without duplicating existing
IDs or signatures.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_CATALOG = Path(__file__).resolve().parent / "data" / "pitfalls.json"


def _load_catalog(catalog_path: Path) -> list[dict[str, Any]]:
    if not catalog_path.is_file():
        return []
    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("pitfalls"), list):
        return raw["pitfalls"]
    return []


def _save_catalog(catalog_path: Path, entries: list[dict[str, Any]]) -> None:
    if catalog_path.is_file():
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("pitfalls"), list):
            raw["pitfalls"] = entries
            catalog_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return
    catalog_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _extract_markdown_field(text: str, labels: tuple[str, ...]) -> str | None:
    for label in labels:
        pattern = re.compile(rf"(?:^|\n)\s*[-*#]*\s*\**{re.escape(label)}\**\s*[:：]\s*(.+)", re.IGNORECASE)
        m = pattern.search(text)
        if m:
            return m.group(1).strip()
    return None


def distill_pitfall(
    *,
    title: str | None = None,
    symptom: str | None = None,
    root_cause: str | None = None,
    fix: str | None = None,
    category: str = "solver",
    severity: str = "warning",
    keywords: list[str] | None = None,
    source_run_dir: str | None = None,
    catalog_path: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Distill a structured pitfall entry from explicit fields or a run directory.

    Defaults to ``dry_run=True`` so callers inspect the proposed entry before
    persisting to ``omp_platform/data/pitfalls.json``.
    """
    cat_path = Path(catalog_path).expanduser().resolve() if catalog_path else _DEFAULT_CATALOG
    evidence_sources: list[str] = []

    if source_run_dir:
        run_path = Path(source_run_dir).expanduser().resolve()
        diag_file = run_path / "transcript_diagnosis.json"
        if diag_file.is_file():
            try:
                diag = json.loads(diag_file.read_text(encoding="utf-8"))
                evidence_sources.append(str(diag_file))
                if not symptom and diag.get("summary"):
                    symptom = str(diag["summary"])
                if not root_cause and diag.get("primary_error"):
                    root_cause = str(diag["primary_error"])
            except (OSError, ValueError):
                pass
        reviews_dir = run_path / "reviews"
        if reviews_dir.is_dir():
            for md_file in sorted(reviews_dir.glob("04-correction-*.md")):
                text = md_file.read_text(encoding="utf-8", errors="replace")
                evidence_sources.append(str(md_file))
                title = title or _extract_markdown_field(text, ("Title", "标题", "问题"))
                symptom = symptom or _extract_markdown_field(text, ("Symptom", "现象", "症状"))
                root_cause = root_cause or _extract_markdown_field(text, ("Root Cause", "根因", "原因"))
                fix = fix or _extract_markdown_field(text, ("Fix", "修复", "解决方案", "对策"))

    missing = [
        name
        for name, val in (("title", title), ("symptom", symptom), ("root_cause", root_cause), ("fix", fix))
        if not (val and str(val).strip())
    ]
    if missing:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"distill_pitfall requires non-empty fields: {', '.join(missing)}",
            "missing_fields": missing,
            "evidence_sources": evidence_sources,
        }

    entries = _load_catalog(cat_path)
    existing_ids = {str(e.get("id", "")).upper() for e in entries}
    existing_titles = {str(e.get("title", "")).strip().lower() for e in entries}

    if str(title).strip().lower() in existing_titles:
        return {
            "status": "ok",
            "action": "duplicate_skipped",
            "dry_run": dry_run,
            "catalog_path": str(cat_path),
            "message": f"Pitfall with title {title!r} already exists in catalog.",
        }

    # Allocate next sequential ID (PF-NNN)
    max_num = 0
    for pid in existing_ids:
        m = re.match(r"PF-(\d+)", pid)
        if m:
            max_num = max(max_num, int(m.group(1)))
    new_id = f"PF-{max_num + 1:03d}"

    auto_kw = sorted(
        {
            w.lower()
            for w in re.findall(r"[A-Za-z0-9_+-]{3,}", f"{title} {symptom} {root_cause}")
            if w.lower() not in {"the", "and", "for", "with", "from", "that", "this"}
        }
    )[:10]
    entry: dict[str, Any] = {
        "id": new_id,
        "title": str(title).strip(),
        "category": str(category).strip().lower(),
        "severity": str(severity).strip().lower(),
        "symptom": str(symptom).strip(),
        "root_cause": str(root_cause).strip(),
        "fix": str(fix).strip(),
        "keywords": list(keywords) if keywords else auto_kw,
        "distilled_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "evidence_sources": evidence_sources,
    }

    if not dry_run:
        entries.append(entry)
        _save_catalog(cat_path, entries)

    return {
        "status": "ok",
        "action": "preview" if dry_run else "persisted",
        "dry_run": dry_run,
        "catalog_path": str(cat_path),
        "catalog_count": len(entries),
        "entry": entry,
    }
