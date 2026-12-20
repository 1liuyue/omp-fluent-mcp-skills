"""Project-independent progressive-disclosure CFD memory store (L0 / L1 / L2).

Design invariants:
- Completely independent of ``projects/*``: combines a read-only built-in
  knowledge layer (``omp_platform/data/memory/``) with a user-local layer
  (``~/.omp/memory/``, overridable via ``OMP_MEMORY_DIR``).
- Zero duplication of existing sources of truth: dynamically projects
  ``pitfalls.json`` entries into L0/L2 lookups instead of copying prose.
- Minimum-token progressive disclosure:
  * L0 ``index()``: compact ``{id, kind, gist, tags}`` catalog.
  * L1 ``resolve()``: deterministic filtered defaults/rules + per-entry SHA-256
    ``refs`` within a hard ``max_tokens`` budget (extras listed in ``omitted_ids``).
  * L2 ``get()``: one full card JSON by exact ID.
- Fail-closed governance: only ``status="active"`` entries contribute to L1
  defaults; conflicting active keys block resolution; ``propose()`` always
  writes ``status="candidate"`` and rejects project-bound or sensitive paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from ._primitives import utc_now
from .evidence_io import atomic_write_json, exclusive_file_lock

_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,80}")
MEMORY_LOCK_NAME = ".memory.lock"

MEMORY_SCHEMA_VERSION = 1
BUILTIN_MEMORY_DIR = Path(__file__).resolve().parent / "data" / "memory"
DEFAULT_MAX_TOKENS = 800
KINDS = frozenset({"concept", "preset", "selector", "heuristic", "recipe"})
STATUSES = frozenset({"candidate", "active", "deprecated", "conflict", "unknown"})
_KIND_FILES = (
    ("concept", "concepts.json"),
    ("preset", "presets.json"),
    ("selector", "selectors.json"),
    ("heuristic", "heuristics.json"),
    ("recipe", "recipes.json"),
)

_FORBIDDEN_PATTERNS = (
    ("windows_abs_path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:(?:\\\\|\\|/)[^\s\"']+")),
    ("unc_path", re.compile(r"(?<!:)\\\\\\\\[^\s\"']+|(?<![A-Za-z0-9])\\\\[A-Za-z0-9_.-]+")),
    ("project_slug_ref", re.compile(r"\bprojects(?:\\\\|\\|/)(?!_template\b)[A-Za-z0-9_.-]+")),
    ("run_timestamp", re.compile(r"\b20\d{6}T\d{6}Z\b")),
    ("license_endpoint", re.compile(r"\b\d{2,5}@[A-Za-z0-9._-]+")),
    ("server_info_ref", re.compile(r"(?i)\bserver[-_ ]?info\b")),
)


def user_memory_dir(override: str | Path | None = None) -> Path:
    if override is not None:
        return Path(override).expanduser().resolve()
    raw = os.environ.get("OMP_MEMORY_DIR", "").strip().strip('"')
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".omp" / "memory").resolve()


def _estimate_tokens(obj: Any) -> int:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return max(1, (len(text) + 3) // 4)


def entry_sha256(entry: dict[str, Any]) -> str:
    canonical = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _scan_portability(entry: dict[str, Any]) -> list[str]:
    blob = json.dumps(entry, ensure_ascii=False)
    hits: list[str] = []
    for label, pattern in _FORBIDDEN_PATTERNS:
        if pattern.search(blob):
            hits.append(label)
    return hits


def validate_entry(entry: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not isinstance(entry, dict):
        return ["entry must be a JSON object"]
    eid = entry.get("id")
    if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
        problems.append(f"invalid id {eid!r}")
    if entry.get("kind") not in KINDS:
        problems.append(f"invalid kind {entry.get('kind')!r}; expected {sorted(KINDS)}")
    gist = entry.get("gist")
    if not isinstance(gist, str) or not gist.strip() or len(gist) > 120:
        problems.append("gist must be a non-empty string <= 120 chars")
    if entry.get("status") not in STATUSES:
        problems.append(f"invalid status {entry.get('status')!r}; expected {sorted(STATUSES)}")
    if entry.get("physical_signoff") is not False:
        problems.append("physical_signoff must be explicitly false")
    if not isinstance(entry.get("tags"), list) or not all(isinstance(t, str) and t for t in entry["tags"]):
        problems.append("tags must be a list of non-empty strings")
    if not isinstance(entry.get("source"), dict) or not entry["source"].get("type"):
        problems.append("source must be an object with 'type'")
    bad_tokens = _scan_portability(entry)
    if bad_tokens:
        problems.append(f"project-bound or sensitive content forbidden: {', '.join(bad_tokens)}")
    return problems


def _read_cards_file(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
        return [item for item in raw["entries"] if isinstance(item, dict)]
    return []


def _project_pitfalls() -> list[dict[str, Any]]:
    """Read-only L0/L2 projection of packaged pitfalls.json (zero prose duplication)."""
    pitfalls_path = Path(__file__).resolve().parent / "data" / "pitfalls.json"
    if not pitfalls_path.is_file():
        return []
    try:
        raw = json.loads(pitfalls_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    projected: list[dict[str, Any]] = []
    for item in raw.get("pitfalls") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        summary = str(item.get("summary") or "").strip()
        gist = summary[:117] + "..." if len(summary) > 120 else summary
        projected.append(
            {
                "id": f"pitfall:{item['id']}",
                "kind": "heuristic",
                "gist": gist,
                "tags": ["pitfall", str(item.get("category") or "general"), str(item.get("severity") or "info")],
                "status": "active",
                "physical_signoff": False,
                "source": {"type": "pitfalls_registry", "ref": str(item["id"])},
                "fix": item.get("fix"),
                "applies_when": {"fluent_profile": list(item.get("applies_to") or [])},
                "_layer": "pitfalls",
                "_readonly": True,
            }
        )
    return projected


def _iter_raw_entries(
    *,
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Return every raw card record across built-in and user layers without deduplication."""
    b_dir = builtin_dir or BUILTIN_MEMORY_DIR
    u_dir = user_memory_dir(user_dir)
    records: list[dict[str, Any]] = []
    for _kind, filename in _KIND_FILES:
        for entry in _read_cards_file(b_dir / filename):
            records.append({**entry, "_layer": "builtin", "_bucket": "builtin", "_file": str(b_dir / filename)})
    for bucket in ("active", "candidates"):
        folder = u_dir / bucket
        if not folder.is_dir():
            continue
        for file_path in sorted(folder.glob("*.json")):
            for entry in _read_cards_file(file_path):
                records.append({**entry, "_layer": "user", "_bucket": bucket, "_file": str(file_path)})
    return records


def _project_glossary() -> list[dict[str, Any]]:
    """Read-only L0/L2 projection of repo GLOSSARY.md terms (zero prose duplication)."""
    candidates = (
        Path(__file__).resolve().parents[4] / "GLOSSARY.md",
        Path(__file__).resolve().parents[3] / "GLOSSARY.md",
    )
    glossary_path = next((p for p in candidates if p.is_file()), None)
    if glossary_path is None:
        return []
    try:
        text = glossary_path.read_text(encoding="utf-8")
    except OSError:
        return []
    pattern = re.compile(r"^\*\*([^*]+)\*\*:\s*\r?\n([^\r\n]+)(?:\r?\n_Avoid_:\s*([^\r\n]+))?", re.MULTILINE)
    projected: list[dict[str, Any]] = []
    for match in pattern.finditer(text):
        term = match.group(1).strip()
        definition = match.group(2).strip()
        avoid = (match.group(3) or "").strip()
        slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")
        if not slug:
            continue
        gist = definition[:117] + "..." if len(definition) > 120 else definition
        projected.append(
            {
                "id": f"glossary:{slug}",
                "kind": "concept",
                "gist": gist,
                "tags": ["glossary", "domain"],
                "status": "active",
                "physical_signoff": False,
                "source": {"type": "glossary", "ref": term},
                "term": term,
                "definition": definition,
                "avoid": avoid or None,
                "_layer": "glossary",
                "_readonly": True,
            }
        )
    return projected


def _project_contracts() -> list[dict[str, Any]]:
    """Read-only L0/L2 projection of packaged data/contracts/*.md section anchors."""
    contracts_dir = Path(__file__).resolve().parent / "data" / "contracts"
    if not contracts_dir.is_dir():
        return []
    projected: list[dict[str, Any]] = []
    for md_path in sorted(contracts_dir.glob("*.md")):
        try:
            text = md_path.read_text(encoding="utf-8")
        except OSError:
            continue
        stem = md_path.stem.lower()
        for match in re.finditer(r"^##\s+(.+?)\s*$", text, re.MULTILINE):
            heading = match.group(1).strip()
            anchor = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", heading.lower()).strip("-")
            if not anchor:
                continue
            title = f"{stem}: {heading}"
            gist = title[:117] + "..." if len(title) > 120 else title
            projected.append(
                {
                    "id": f"contract:{stem}#{anchor}",
                    "kind": "concept",
                    "gist": gist,
                    "tags": ["contract", stem],
                    "status": "active",
                    "physical_signoff": False,
                    "source": {"type": "contract_doc", "ref": md_path.name, "heading": heading},
                    "resource_uri": f"omp://docs/{stem}",
                    "_layer": "contracts",
                    "_readonly": True,
                }
            )
    return projected


def load_catalog(
    *,
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
    include_pitfalls: bool = True,
) -> list[dict[str, Any]]:
    """Load built-in + user memory entries without letting candidates shadow active cards."""
    by_id: dict[str, dict[str, Any]] = {}

    for rec in _iter_raw_entries(builtin_dir=builtin_dir, user_dir=user_dir):
        eid = str(rec.get("id") or "")
        if not eid:
            continue
        layer = rec.get("_layer")
        bucket = rec.get("_bucket")
        if layer == "builtin":
            by_id[eid] = dict(rec)
        elif bucket == "active":
            existing = by_id.get(eid)
            item = dict(rec)
            if existing is not None and not rec.get("supersedes"):
                item["status"] = "conflict"
            by_id[eid] = item
        elif bucket == "candidates":
            # Never let an unpromoted candidate shadow or disable an active card.
            if eid not in by_id:
                by_id[eid] = dict(rec)

    entries = [by_id[k] for k in sorted(by_id)]
    if include_pitfalls:
        entries.extend(_project_pitfalls())
        entries.extend(_project_glossary())
        entries.extend(_project_contracts())
    return entries


def _strip_internal(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def _matches_context(entry: dict[str, Any], context: dict[str, Any]) -> bool:
    cond = entry.get("applies_when")
    if isinstance(cond, dict) and cond:
        for key, wanted in cond.items():
            if key not in context or context[key] is None:
                continue
            actual = context[key]
            if isinstance(wanted, list):
                if isinstance(actual, list):
                    if not (set(map(str, actual)) & set(map(str, wanted))):
                        return False
                elif str(actual) not in {str(v) for v in wanted}:
                    return False
            elif str(actual).lower() != str(wanted).lower():
                return False
    req_tags = context.get("tags")
    if req_tags:
        entry_tags = {str(t).lower() for t in (entry.get("tags") or [])}
        wanted_tags = {str(t).lower() for t in req_tags}
        if not (entry_tags & wanted_tags):
            return False
    req_kinds = context.get("kinds")
    if req_kinds and entry.get("kind") not in set(req_kinds):
        return False
    return True


INDEX_LAYERS = ("core", "pitfall", "glossary", "contract", "all")


def list_index(
    *,
    stage: str | None = None,
    tags: list[str] | None = None,
    kinds: list[str] | None = None,
    layer: str = "core",
    include_projections: bool = False,
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
) -> dict[str, Any]:
    """Return L0 minimal catalog entries (default ``layer='core'`` keeps L0 lean)."""
    selected = "all" if include_projections and layer == "core" else str(layer or "core").strip().lower()
    if selected not in INDEX_LAYERS:
        raise ValueError(f"invalid memory index layer {layer!r}; expected {list(INDEX_LAYERS)}")
    ctx: dict[str, Any] = {}
    if stage:
        ctx["stage"] = stage
    if tags:
        ctx["tags"] = tags
    if kinds:
        ctx["kinds"] = kinds
    catalog = load_catalog(
        builtin_dir=builtin_dir,
        user_dir=user_dir,
        include_pitfalls=True,
    )
    proj_counts: dict[str, int] = {"pitfall": 0, "glossary": 0, "contract": 0}
    items: list[dict[str, Any]] = []
    for entry in catalog:
        eid = str(entry.get("id") or "")
        entry_layer = (
            "pitfall"
            if eid.startswith("pitfall:")
            else "glossary"
            if eid.startswith("glossary:")
            else "contract"
            if eid.startswith("contract:")
            else "core"
        )
        if entry_layer != "core":
            proj_counts[entry_layer] += 1
        if selected != "all" and entry_layer != selected:
            continue
        if ctx and not _matches_context(entry, ctx):
            continue
        items.append(
            {
                "id": eid,
                "kind": entry["kind"],
                "status": entry["status"],
                "gist": entry["gist"],
                "tags": entry.get("tags") or [],
            }
        )
    result: dict[str, Any] = {
        "schema_version": MEMORY_SCHEMA_VERSION,
        "level": "L0",
        "layer": selected,
        "count": len(items),
        "entries": items,
    }
    if selected == "core":
        result["projections"] = proj_counts
        result["expand_uri"] = "omp://memory/index/{layer}"
    result["estimated_tokens"] = _estimate_tokens(result)
    return result


def get_card(
    card_id: str,
    *,
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Return L2 full card JSON by exact ID (or None)."""
    for entry in load_catalog(builtin_dir=builtin_dir, user_dir=user_dir, include_pitfalls=True):
        if entry.get("id") == card_id:
            clean = _strip_internal(entry)
            clean["layer"] = entry.get("_layer", "builtin")
            clean["sha256"] = entry_sha256(_strip_internal(entry))
            return clean
    return None


def resolve_pack(
    context: dict[str, Any] | None = None,
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
) -> dict[str, Any]:
    """Return L1 bounded context bundle with active defaults, rules, refs, and omitted_ids."""
    ctx = dict(context or {})
    budget = max(64, int(max_tokens))
    defaults: dict[str, Any] = {}
    default_owner: dict[str, str] = {}
    conflicted_keys: set[str] = set()
    ref_value_keys: dict[str, set[str]] = {}
    rules: list[dict[str, str]] = []
    refs: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    omitted_ids: list[str] = []

    candidates = [
        e
        for e in load_catalog(builtin_dir=builtin_dir, user_dir=user_dir, include_pitfalls=False)
        if e.get("status") == "active" and _matches_context(e, ctx)
    ]
    # Prefer narrower matches (more tags/conditions) deterministically.
    candidates.sort(key=lambda e: (-len(e.get("applies_when") or {}), str(e["id"])))

    for entry in candidates:
        clean = _strip_internal(entry)
        eid = str(clean["id"])
        ref = {"id": eid, "sha256": entry_sha256(clean), "layer": entry.get("_layer", "builtin")}
        value = clean.get("value")
        proposed_defaults = value if isinstance(value, dict) else {}
        conflict_keys = [
            k
            for k in proposed_defaults
            if k in conflicted_keys or (k in defaults and defaults[k] != proposed_defaults[k])
        ]
        if conflict_keys:
            existing_map = {
                k: default_owner.pop(k, None)
                for k in conflict_keys
            }
            for k in conflict_keys:
                defaults.pop(k, None)
                conflicted_keys.add(k)
            conflicts.append({"keys": conflict_keys, "existing": existing_map, "incoming": eid})
            continue
        trial_defaults = {**defaults, **proposed_defaults}
        trial_rules = [*rules, {"id": eid, "gist": clean["gist"]}] if not proposed_defaults else rules
        trial_refs = [*refs, ref]
        preview = {
            "schema_version": MEMORY_SCHEMA_VERSION,
            "level": "L1",
            "defaults": trial_defaults,
            "rules": trial_rules,
            "refs": trial_refs,
            "conflicts": conflicts,
            "omitted_ids": omitted_ids,
        }
        if _estimate_tokens(preview) > budget:
            omitted_ids.append(eid)
            continue
        for k, v in proposed_defaults.items():
            defaults[k] = v
            default_owner[k] = eid
        if proposed_defaults:
            ref_value_keys[eid] = set(proposed_defaults)
        rules = trial_rules
        refs = trial_refs

    if conflicted_keys:
        # Drop refs whose contributed default keys were all invalidated by conflicts.
        refs = [
            ref
            for ref in refs
            if ref["id"] not in ref_value_keys or not ref_value_keys[ref["id"]].issubset(conflicted_keys)
        ]

    out: dict[str, Any] = {
        "schema_version": MEMORY_SCHEMA_VERSION,
        "level": "L1",
        "status": "conflict" if conflicts else "ok",
        "max_tokens": budget,
        "physical_signoff": False,
        "defaults": defaults,
        "rules": rules,
        "refs": refs,
        "conflicts": conflicts,
        "omitted_ids": omitted_ids,
    }
    out["estimated_tokens"] = _estimate_tokens(out)
    return out


def validate_store(
    *,
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
) -> dict[str, Any]:
    problems: list[dict[str, Any]] = []
    seen_by_bucket: dict[tuple[str, str], set[str]] = {}
    active_ids: set[str] = set()
    raw_entries = _iter_raw_entries(builtin_dir=builtin_dir, user_dir=user_dir)
    for entry in raw_entries:
        clean = _strip_internal(entry)
        eid = str(clean.get("id") or "<missing>")
        layer = str(entry.get("_layer") or "builtin")
        bucket = str(entry.get("_bucket") or "builtin")
        bucket_seen = seen_by_bucket.setdefault((layer, bucket), set())
        if eid in bucket_seen:
            problems.append({"id": eid, "error": f"duplicate id in {layer}/{bucket}"})
        bucket_seen.add(eid)
        if layer == "builtin" or bucket == "active":
            if bucket == "active" and eid in active_ids and not clean.get("supersedes"):
                problems.append({"id": eid, "error": "unreconciled user override without supersedes"})
            active_ids.add(eid)
        elif bucket == "candidates" and eid in active_ids and clean.get("supersedes") != eid:
            problems.append({"id": eid, "error": "candidate collides with active id without supersedes"})
        for msg in validate_entry(clean):
            problems.append({"id": eid, "error": msg})
        if entry.get("status") == "conflict":
            problems.append({"id": eid, "error": "unreconciled user override without supersedes"})
    return {"status": "PASS" if not problems else "FAIL", "count": len(raw_entries), "problems": problems}


def propose_candidate(
    entry: dict[str, Any],
    *,
    user_dir: Path | None = None,
) -> dict[str, Any]:
    """Save a candidate memory entry in the user layer (never auto-activates)."""
    candidate = {**entry, "status": "candidate", "physical_signoff": False, "proposed_utc": utc_now()}
    problems = validate_entry(candidate)
    if problems:
        return {"status": "error", "error_code": "invalid_memory_entry", "problems": problems}
    u_dir = user_memory_dir(user_dir)
    with exclusive_file_lock(u_dir / MEMORY_LOCK_NAME):
        target = u_dir / "candidates" / f"{candidate['id']}.json"
        atomic_write_json(target, {"schema_version": MEMORY_SCHEMA_VERSION, "entries": [candidate]})
    return {"status": "ok", "id": candidate["id"], "path": str(target), "entry_status": "candidate"}


def promote_candidate(
    card_id: str,
    *,
    reviewer: str,
    user_dir: Path | None = None,
) -> dict[str, Any]:
    """Human-approved promotion from user candidates/ to user active/."""
    reviewer = str(reviewer or "").strip()
    if not reviewer:
        return {"status": "error", "error_code": "invalid_arguments", "message": "reviewer name is required"}
    if not isinstance(card_id, str) or not _ID_RE.fullmatch(card_id):
        return {"status": "error", "error_code": "invalid_memory_entry", "message": f"invalid id {card_id!r}"}
    u_dir = user_memory_dir(user_dir)
    with exclusive_file_lock(u_dir / MEMORY_LOCK_NAME):
        src = u_dir / "candidates" / f"{card_id}.json"
        if not src.is_file():
            return {"status": "error", "error_code": "input_missing", "message": f"candidate not found: {card_id}"}
        cards = _read_cards_file(src)
        if len(cards) != 1:
            return {"status": "error", "error_code": "invalid_memory_entry", "message": "expected single candidate entry"}
        promoted = {
            **cards[0],
            "status": "active",
            "physical_signoff": False,
            "reviewed_by": reviewer,
            "reviewed_utc": utc_now(),
        }
        problems = validate_entry(promoted)
        if problems:
            return {"status": "error", "error_code": "invalid_memory_entry", "problems": problems}
        dst = u_dir / "active" / f"{card_id}.json"
        atomic_write_json(dst, {"schema_version": MEMORY_SCHEMA_VERSION, "entries": [promoted]})
        src.unlink(missing_ok=True)
    return {"status": "ok", "id": card_id, "path": str(dst), "entry_status": "active", "reviewed_by": reviewer}
