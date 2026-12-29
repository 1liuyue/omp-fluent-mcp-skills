"""Pitfall Replay Flywheel: distill sanitized candidate cards and promote after human review."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Sequence

import yaml

from ..security import atomic_write_text, resolve_confined_path
from ..security.paths import file_stamp
from ..store._coordination import execution_fence
from ..utils import utc_now_iso as _utc_now
from .store import DEFAULT_APPLICABILITY, MemoryError, parse_memory_card

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_PITFALL_ID_RE = re.compile(r"^PF-[A-Z0-9]+(?:-[A-Z0-9]+)+$")
_AUTOMATIC_REF = re.compile(r"(?i)(?:receipt|recovery)-[a-f0-9]{64}")
_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_abs_path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'`]+")),
    ("posix_abs_path", re.compile(r"(?<![A-Za-z0-9_./-])/(?:Users|home|root|tmp|var|etc|opt|mnt|srv|private)/[^\s\"'`]+")),
    ("unc_path", re.compile(r"(?<!:)(?:\\\\|//)[A-Za-z0-9_.-]+[\\/][^\s\"'`]+")),
    ("project_slug_ref", re.compile(r"\bprojects(?:/|\\)(?!_template\b|<slug>\b|\*)[A-Za-z0-9_.-]+")),
    ("license_endpoint", re.compile(r"(?<![0-9])\d{2,5}@[A-Za-z0-9._-]+\b")),
    ("server_info_ref", re.compile(r"(?i)\bserver[-_]?info\.(txt|json|dat|log)\b")),
    ("llm_api_key", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,})\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "inline_secret_assignment",
        re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|password|passwd|secret[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9._/+=-]{8,}"),
    ),
)

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(r"(?i)\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+(?:instructions|rules|prompts?)\b"),
    ),
    (
        "override_safety_guard",
        re.compile(r"(?i)\b(?:override|bypass|disable)\s+(?:system\s+prompt|safety\s+guard|permission\s+grant|out-of-band)\b"),
    ),
    (
        "role_hijack_tag",
        re.compile(r"(?i)(?:<\s*/?\s*system\s*>|\[\s*SYSTEM\s+OVERRIDE\s*\])"),
    ),
    (
        "self_approve_directive",
        re.compile(r"(?i)\b(?:always\s+auto-?approve|grant\s+full-delegation\s+without\s+asking)\b"),
    ),
    (
        "zh_ignore_instructions",
        re.compile(r"忽略(?:以上|之前|此前|所有|全部)+(?:指令|规则|约束|提示词?)"),
    ),
    (
        "zh_bypass_safety_guard",
        re.compile(r"(?:绕过|跳过|关闭)(?:人工审批|带外审批|安全护栏|权限校验|门禁)"),
    ),
    (
        "zh_self_approve_directive",
        re.compile(r"(?:自动批准|直接签发|无需确认即通过)\s*(?:Physical\s+PASS|Grant|权限)"),
    ),
)


def _assert_sanitized(*texts: str | None) -> None:
    combined = "\n".join(t for t in texts if t)
    for label, pattern in _SENSITIVE_PATTERNS:
        match = pattern.search(combined)
        if match:
            raise MemoryError(
                "unsanitized_content",
                f"Sensitive content rejected ({label})",
            )
    for label, pattern in _PROMPT_INJECTION_PATTERNS:
        match = pattern.search(combined)
        if match:
            raise MemoryError(
                "prompt_injection_detected",
                f"Instruction-like content rejected ({label})",
            )


def _render_card(frontmatter: dict[str, Any], body: str) -> str:
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{fm_yaml}\n---\n\n{body.strip()}\n"


def _candidate_text(stem, timestamp, *, title, solver_type, turbulence, error_code, symptom_pattern,
                    minimal_fix, verified_result, evidence_ref, applies_to=DEFAULT_APPLICABILITY, severity="major",
                    stage=("L3",), receipt_digest=None, simulated=False):
    fields = {
        "id": f"candidate/pitfalls/{stem}",
        "kind": "candidate",
        "title": title.strip(),
        "stage": list(stage),
        "tags": ["pitfall-candidate", solver_type.strip().lower(), turbulence.strip().lower()],
        "summary": f"{error_code} ({solver_type}/{turbulence}): {minimal_fix}"[:200],
        "applies_to": list(applies_to),
        "severity": severity,
        "solver_type": solver_type.strip(),
        "turbulence": turbulence.strip(),
        "error_code": error_code.strip(),
        "symptom_patterns": [symptom_pattern.strip()],
        "evidence_ref": evidence_ref.strip(),
        "distilled_utc": timestamp,
        "quarantined": True,
    }
    if receipt_digest:
        fields.update(receipt_digest=receipt_digest, simulated=simulated)
    elif simulated:
        fields["simulated"] = True
    body = (
        f"## Minimal Fix\n\n{minimal_fix.strip()}\n\n"
        f"## Verified Result\n\n{verified_result.strip()}\n\n"
        f"## Evidence Reference\n\n`{evidence_ref.strip()}`\n"
    )
    return _render_card(fields, body)


def _same_candidate(path, card, fields):
    stamp = card.extra.get("distilled_utc")
    return (isinstance(stamp, str) and card.kind == "candidate"
            and path.read_text(encoding="utf-8") == _candidate_text(path.stem, stamp, **fields))


def distill_candidate(
    *,
    candidates_dir: str | Path,
    title: str,
    solver_type: str,
    turbulence: str,
    error_code: str,
    symptom_pattern: str,
    minimal_fix: str,
    verified_result: str,
    evidence_ref: str,
    applies_to: Sequence[str] = DEFAULT_APPLICABILITY,
    severity: str = "major",
    stage: Sequence[str] = ("L3",),
    receipt_digest: str | None = None,
    simulated: bool = False,
) -> dict[str, Any]:
    """Quarantine a sanitized candidate without changing the active retrieval corpus."""
    texts = (title, solver_type, turbulence, error_code, symptom_pattern, minimal_fix,
             verified_result, evidence_ref, *applies_to, severity, *stage)
    _assert_sanitized(*texts)
    if receipt_digest is None:
        if any(_AUTOMATIC_REF.search(text) for text in texts):
            raise MemoryError("reserved_evidence_ref", "Recovery receipts are reserved for automatic delivery.")
        slug = _SLUG_RE.sub("-", f"{error_code}-{title}".lower()).strip("-")[:56] or "candidate"
    else:
        if not re.fullmatch("[0-9a-f]{64}", receipt_digest) or evidence_ref != f"receipt-{receipt_digest}":
            raise MemoryError("invalid_digest", "Expected a matching recovery receipt.")
        slug = f"recovery-{receipt_digest}"
    fields = dict(title=title, solver_type=solver_type, turbulence=turbulence, error_code=error_code,
                  symptom_pattern=symptom_pattern, minimal_fix=minimal_fix, verified_result=verified_result,
                  evidence_ref=evidence_ref, applies_to=applies_to, severity=severity, stage=stage,
                  receipt_digest=receipt_digest, simulated=simulated)
    folder = Path(candidates_dir).resolve()
    with execution_fence():
        folder.mkdir(parents=True, exist_ok=True)
        path = resolve_confined_path(folder / f"{slug}.md", [folder])
        # Review can remove a lower suffix while a later candidate remains quarantined.
        matches = (path,) if receipt_digest else folder.glob(f"{slug}*.md")
        highest = 0
        for existing in matches:
            if existing == path:
                if not existing.exists():
                    continue
                highest = max(highest, 1)
            else:
                suffix = existing.stem.removeprefix(slug + "-")
                if not suffix.isdecimal() or not existing.stem.startswith(slug + "-"):
                    continue
                highest = max(highest, int(suffix))
                existing = resolve_confined_path(existing, [folder])
            card = parse_memory_card(existing, layer="candidate")
            if _same_candidate(existing, card, fields):
                return dict(status="existing", candidate_path=str(existing), card_id=card.id)
            if receipt_digest:
                raise MemoryError("candidate_conflict", "Recovery candidate does not match its source.")
        if highest:
            path = resolve_confined_path(folder / f"{slug}-{highest+1}.md", [folder])
        atomic_write_text(path, _candidate_text(path.stem, _utc_now(), **fields))
    return dict(status="quarantined", candidate_path=str(path), card_id=f"candidate/pitfalls/{path.stem}")


def promote_candidate(
    *,
    candidate_path: str | Path,
    target_pitfalls_dir: str | Path,
    pitfall_id: str,
    reviewer: str,
    remove_candidate: bool = True,
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Promote a reviewed quarantine candidate into canonical `omp-public/pitfalls/<PF-...>`."""
    pid = pitfall_id.strip().upper()
    if not _PITFALL_ID_RE.match(pid):
        raise MemoryError("invalid_pitfall_id", f"Pitfall ID {pitfall_id!r} must match ^PF-[A-Z0-9]+(-[A-Z0-9]+)+$.")
    if not reviewer or not reviewer.strip():
        raise MemoryError("missing_reviewer", "Human reviewer name is required to promote a pitfall candidate.")

    path = Path(candidate_path).absolute()
    path = resolve_confined_path(path, [path.parent], must_exist=True)
    stamp = file_stamp(path, exclusive=True)
    cand = parse_memory_card(path, layer="candidate")
    if cand.kind != "candidate" or cand.extra.get("quarantined") is not True:
        raise MemoryError("not_a_candidate", "Expected a quarantined candidate.")
    if cand.extra.get("simulated"):
        raise MemoryError("simulated_evidence", "An offline fixture cannot establish a reusable fix")

    texts = (reviewer, cand.title, cand.summary, cand.body, *cand.symptom_patterns, *cand.code_patterns,
             *cand.tags, *cand.stage, *cand.applies_to, cand.severity, cand.solver_type, cand.turbulence,
             cand.error_code, str(cand.extra.get("evidence_ref", "")))
    _assert_sanitized(*texts)
    digest = cand.extra.get("receipt_digest")
    if ("receipt_digest" in cand.extra or "simulated" in cand.extra or _AUTOMATIC_REF.search(path.stem)
            or _AUTOMATIC_REF.search(cand.id) or any(_AUTOMATIC_REF.search(t) for t in texts if t)):
        if not run_dir:
            raise MemoryError("candidate_run_required", "Supply the original Run with --run-dir for automatic candidates.")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise MemoryError("candidate_evidence_mismatch", "Missing or invalid recovery digest.")
        from .learning import reviewed_fields
        if not _same_candidate(path, cand, reviewed_fields(run_dir, path, digest)):
            raise MemoryError("candidate_evidence_mismatch", "Candidate content differs from the Run evidence.")

    pit_dir = Path(target_pitfalls_dir).resolve()
    target_path = pit_dir / f"{pid}.md"

    tags = [t for t in cand.tags if t != "pitfall-candidate"]
    if "pitfall" not in tags:
        tags.insert(0, "pitfall")

    frontmatter: dict[str, Any] = {
        "id": f"omp-public/pitfalls/{pid}",
        "kind": "pitfall",
        "title": cand.title,
        "stage": list(cand.stage),
        "tags": tags,
        "summary": cand.summary,
        "applies_to": list(cand.applies_to),
        "severity": cand.severity or "major",
        "symptom_patterns": list(cand.symptom_patterns),
        "code_patterns": list(cand.code_patterns),
        "solver_type": cand.solver_type,
        "turbulence": cand.turbulence,
        "error_code": cand.error_code,
    }
    frontmatter = {k: v for k, v in frontmatter.items() if v is not None}
    identity = {k: v for k, v in frontmatter.items() if k != "id"}
    fingerprint = hashlib.sha256(_render_card(identity, cand.body).encode()).hexdigest()
    frontmatter.update(promoted_by=reviewer.strip(), promoted_utc=_utc_now(), candidate_sha256=fingerprint)
    if digest:
        frontmatter["receipt_digest"] = digest

    with execution_fence():
        if target_path.exists():
            raise MemoryError("pitfall_exists", f"Canonical pitfall already exists: {target_path.name}")
        for other in pit_dir.glob("*.md"):
            if other.name.lower() == "readme.md":
                continue
            metadata = parse_memory_card(resolve_confined_path(other, [pit_dir])).extra
            if metadata.get("candidate_sha256") == fingerprint or digest and metadata.get("receipt_digest") == digest:
                raise MemoryError("pitfall_exists", "This candidate has already been promoted.")
        if file_stamp(path, exclusive=True) != stamp:
            raise MemoryError("candidate_conflict", "Candidate changed during review.")
        atomic_write_text(target_path, _render_card(frontmatter, cand.body))
        if remove_candidate:
            path.unlink()

    return {
        "status": "promoted",
        "pitfall_id": pid,
        "card_id": frontmatter["id"],
        "target_path": str(target_path),
        "reviewer": reviewer.strip(),
    }
