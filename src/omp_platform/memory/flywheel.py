"""Pitfall Replay Flywheel: distill sanitized candidate cards and promote after human review."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import yaml

from ..security import atomic_write_text, resolve_confined_path
from .store import MemoryError, parse_memory_card

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_PITFALL_ID_RE = re.compile(r"^PF-[A-Z0-9]+(?:-[A-Z0-9]+)+$")
_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_abs_path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s\"'`]+")),
    ("posix_home_path", re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/[A-Za-z0-9._-]+/[^\s\"'`]+")),
    ("unc_path", re.compile(r"(?<!:)\\\\[A-Za-z0-9_.-]+\\[^\s\"'`]+")),
    ("project_slug_ref", re.compile(r"\bprojects(?:/|\\)(?!_template\b|<slug>\b|\*)[A-Za-z0-9_.-]+")),
    ("license_endpoint", re.compile(r"\b\d{2,5}@[A-Za-z0-9._-]+\.[A-Za-z]{2,}\b")),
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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_atomic_write_text = atomic_write_text


def _assert_sanitized(*texts: str) -> None:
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
    applies_to: Sequence[str] = ("v242-sp0",),
    severity: str = "major",
    stage: Sequence[str] = ("L3",),
    receipt_digest: str | None = None,
    simulated: bool = False,
) -> dict[str, Any]:
    """Distill a sanitized 60-80 token micro-pitfall candidate into the quarantine `memory/candidates/` folder."""
    _assert_sanitized(
        title,
        solver_type,
        turbulence,
        error_code,
        symptom_pattern,
        minimal_fix,
        verified_result,
        evidence_ref,
    )
    slug = _SLUG_RE.sub("-", f"{error_code}-{title}".lower()).strip("-")[:56] or "candidate"
    cand_dir = Path(candidates_dir).resolve()
    cand_dir.mkdir(parents=True, exist_ok=True)
    out_path = cand_dir / f"{slug}.md"
    if receipt_digest is not None:
        if not re.fullmatch("[0-9a-f]{64}", receipt_digest):
            raise MemoryError("invalid_digest", "Expected an evidence digest")
        out_path = resolve_confined_path(cand_dir / f"recovery-{receipt_digest}.md", [cand_dir])
        if out_path.exists():
            existing = parse_memory_card(out_path, layer="candidate")
            if (existing.kind != "candidate" or existing.extra.get("receipt_digest") != receipt_digest
                    or existing.id != f"candidate/pitfalls/{out_path.stem}"):
                raise MemoryError("candidate_conflict", "Candidate path is occupied by a different record")
            return dict(status="existing", candidate_path=str(out_path), card_id=existing.id)
    suffix = 2
    while out_path.exists():
        out_path = cand_dir / f"{slug}-{suffix}.md"
        suffix += 1
    final_slug = out_path.stem

    summary = f"{error_code} ({solver_type}/{turbulence}): {minimal_fix}"[:200]
    frontmatter = {
        "id": f"candidate/pitfalls/{final_slug}",
        "kind": "candidate",
        "title": title.strip(),
        "stage": list(stage),
        "tags": ["pitfall-candidate", solver_type.strip().lower(), turbulence.strip().lower()],
        "summary": summary,
        "applies_to": list(applies_to),
        "severity": severity,
        "solver_type": solver_type.strip(),
        "turbulence": turbulence.strip(),
        "error_code": error_code.strip(),
        "symptom_patterns": [symptom_pattern.strip()],
        "evidence_ref": evidence_ref.strip(),
        "distilled_utc": _utc_now(),
        "quarantined": True,
    }
    if receipt_digest:
        frontmatter.update(receipt_digest=receipt_digest, simulated=simulated)
    body = (
        f"## Minimal Fix\n\n{minimal_fix.strip()}\n\n"
        f"## Verified Result\n\n{verified_result.strip()}\n\n"
        f"## Evidence Reference\n\n`{evidence_ref.strip()}`\n"
    )
    _atomic_write_text(out_path, _render_card(frontmatter, body))
    return {
        "status": "quarantined",
        "candidate_path": str(out_path),
        "card_id": frontmatter["id"],
    }


def promote_candidate(
    *,
    candidate_path: str | Path,
    target_pitfalls_dir: str | Path,
    pitfall_id: str,
    reviewer: str,
    remove_candidate: bool = True,
) -> dict[str, Any]:
    """Promote a reviewed quarantine candidate into canonical `omp-public/pitfalls/<PF-...>`."""
    pid = pitfall_id.strip().upper()
    if not _PITFALL_ID_RE.match(pid):
        raise MemoryError("invalid_pitfall_id", f"Pitfall ID {pitfall_id!r} must match ^PF-[A-Z0-9]+(-[A-Z0-9]+)+$.")
    if not reviewer or not reviewer.strip():
        raise MemoryError("missing_reviewer", "Human reviewer name is required to promote a pitfall candidate.")

    cand = parse_memory_card(candidate_path, layer="candidate")
    if cand.kind != "candidate":
        raise MemoryError("not_a_candidate", f"Card {cand.id!r} has kind={cand.kind!r}, expected 'candidate'.")
    if cand.extra.get("simulated"):
        raise MemoryError("simulated_evidence", "An offline fixture cannot establish a reusable fix")

    _assert_sanitized(
        cand.title,
        cand.summary,
        cand.body,
        *cand.symptom_patterns,
        *cand.code_patterns,
    )

    pit_dir = Path(target_pitfalls_dir).resolve()
    pit_dir.mkdir(parents=True, exist_ok=True)
    target_path = pit_dir / f"{pid}.md"
    if target_path.exists():
        raise MemoryError("pitfall_exists", f"Canonical pitfall already exists: {target_path.name}")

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
        "promoted_by": reviewer.strip(),
        "promoted_utc": _utc_now(),
    }
    # Drop None optional fields to keep frontmatter crisp
    frontmatter = {k: v for k, v in frontmatter.items() if v is not None}

    _atomic_write_text(target_path, _render_card(frontmatter, cand.body))
    if remove_candidate:
        Path(candidate_path).resolve().unlink(missing_ok=True)

    return {
        "status": "promoted",
        "pitfall_id": pid,
        "card_id": frontmatter["id"],
        "target_path": str(target_path),
        "reviewer": reviewer.strip(),
    }
