"""Verify and archive multi-model alternating simulation reviews (stdlib only).

Validates the tamper-evident sha256 handoff chain under ``<run-dir>/reviews/``,
enforces context-isolation and human-approval invariants (no AI role may award
human PASS), and synthesizes ``reviews/review_summary.json`` plus the
human-auditable ``reviews/decision_audit_trail.md``.

Usage:
    python review_archive.py verify    <run-dir>
    python review_archive.py summarize <run-dir>
    python review_archive.py hash      <file>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evidence_checks import artifact_path

STAGES = frozenset({"planner", "runner", "reviewer", "pre-checker", "generator", "corrector", "final-reviewer"})
REVIEW_KINDS = frozenset({"plan", "diagnosis", "final"})
Packet = tuple[Path, dict[str, Any], str]
VERDICTS = frozenset({"proceed", "revise", "escalate", "block", "recommend-evidence-complete", "reject"})
SEVERITIES = frozenset({"blocker", "major", "minor", "info"})
DECISION_STATUSES = frozenset({"proposed", "approved", "rejected", "revised", "escalated-to-human"})
FINDING_REQUIRED_STRINGS = ("id", "claim", "evidence_path", "action_required")
DECISION_REQUIRED_STRINGS = ("id", "topic", "proposal", "rationale")
def _nonempty_str(obj: dict[str, Any], key: str) -> bool:
    return isinstance(obj.get(key), str) and bool(obj[key].strip())
def _cell(val: Any) -> str:
    return str(val or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
def _parse_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None
def _discover_packets(reviews_dir: Path) -> list[Path]:
    if not reviews_dir.is_dir():
        return []
    candidates = sorted(reviews_dir.glob("*.json"))
    return [p for p in candidates if p.name != "review_summary.json"]
def _actor(data: dict) -> dict:
    actor = data.get("actor")
    return actor if isinstance(actor, dict) else {}

def _is_final(data: dict) -> bool:
    return data.get("stage") == "final-reviewer" or (
        data.get("stage") == "reviewer" and data.get("review_kind") == "final"
    )


def _model_key(data: dict) -> str:
    raw = _actor(data).get("model_id")
    if not isinstance(raw, str) or raw.strip().casefold() == "n/a":
        return ""
    name = raw.strip().casefold().rsplit("/", 1)[-1]
    name = re.sub(r"(@\d+[km]?|:(low|medium|high|xhigh))+$", "", name)
    if name.startswith(("@", "cfd_")) or name in {"unknown", "none", "null", "unspecified", "unverified", "auto"}:
        return ""
    return name


def _ordered_chain(run_dir: Path, packets: list[Packet], problems: list[dict[str, str]]) -> list[Packet]:
    """Follow the single upstream chain, including legacy role-prefixed round names."""
    by_path = {packet[0]: packet for packet in packets}
    successor: dict[Path | None, Path] = {}
    seen_ids: set[str] = set()
    for path, data, _ in packets:
        location = path.relative_to(run_dir).as_posix()
        handoff_id = data.get("handoff_id")
        if not isinstance(handoff_id, str) or not handoff_id.strip() or handoff_id in seen_ids:
            problems.append({"code": "invalid_handoff_id", "location": location, "message": "expected a unique handoff ID"})
        else:
            seen_ids.add(handoff_id)

        upstream = data.get("upstream_handoff")
        parent = None
        if upstream is not None:
            if not isinstance(upstream, dict) or not upstream.get("path") or not upstream.get("sha256"):
                problems.append({"code": "malformed_upstream_ref", "location": location, "message": "upstream_handoff needs path and sha256"})
                continue
            parent = artifact_path(run_dir, str(upstream["path"]).replace("\\", "/"))
            if parent not in by_path:
                problems.append({"code": "missing_upstream_file", "location": location, "message": "upstream must be a packet in this archive"})
                continue
            _, previous, digest = by_path[parent]
            if digest != upstream["sha256"]:
                problems.append({"code": "upstream_hash_mismatch", "location": location, "message": f"sha256 mismatch for {parent.name}"})
            before = _parse_utc(previous.get("created_utc"))
            after = _parse_utc(data.get("created_utc"))
            if before and after and after < before:
                problems.append({"code": "timestamp_regressed", "location": location, "message": "created_utc precedes upstream packet"})

        if parent in successor:
            problems.append({"code": "forked_chain", "location": location, "message": "multiple roots or successors"})
            continue
        successor[parent] = path

    ordered: list[Packet] = []
    current = successor.get(None)
    while current in by_path:
        ordered.append(by_path.pop(current))
        current = successor.get(current)
    if by_path:
        problems.append({"code": "disconnected_chain", "location": "reviews/", "message": "unreachable or cyclic handoffs"})
        ordered.extend(by_path.values())  # Keep the offending records visible in the audit.
    return ordered


def verify_reviews(run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    reviews_dir = artifact_path(run_dir, "reviews")
    packets = _discover_packets(reviews_dir)
    problems: list[dict[str, str]] = []
    loaded: list[Packet] = []

    if not packets:
        problems.append({"code": "no_review_packets", "location": "reviews/", "message": "no handoff JSON packets found"})

    for path in packets:
        rel_path = path.relative_to(run_dir).as_posix()
        file_hash = sha256_file(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append({"code": "invalid_json", "location": rel_path, "message": str(exc)})
            continue
        if not isinstance(data, dict):
            problems.append({"code": "packet_not_object", "location": rel_path, "message": "handoff must be a JSON object"})
            continue

        # Required top-level keys
        for key in ("schema_version", "handoff_id", "stage", "round", "created_utc", "actor", "verdict", "evidence_refs", "findings", "decisions"):
            if key not in data:
                problems.append({"code": "missing_key", "location": rel_path, "message": f"missing required field {key!r}"})

        stage = data.get("stage")
        if not isinstance(stage, str) or stage not in STAGES:
            problems.append({"code": "invalid_stage", "location": rel_path, "message": f"unknown stage {stage!r}"})

        verdict = data.get("verdict")
        if not isinstance(verdict, str) or verdict not in VERDICTS:
            problems.append(
                {
                    "code": "invalid_verdict",
                    "location": rel_path,
                    "message": f"verdict {verdict!r} not in {sorted(VERDICTS)} (AI review never awards human PASS)",
                }
            )

        dt = _parse_utc(data.get("created_utc"))
        if dt is None:
            problems.append({"code": "invalid_timestamp", "location": rel_path, "message": "created_utc must be ISO-8601 with timezone"})
        actor = data.get("actor") if isinstance(data.get("actor"), dict) else {}
        if not str(actor.get("agent") or "").strip() or not str(actor.get("model_id") or "").strip():
            problems.append({"code": "incomplete_actor", "location": rel_path, "message": "actor.agent and actor.model_id are required"})
        if actor.get("fresh_context") is not True:
            problems.append({"code": "context_not_isolated", "location": rel_path, "message": "actor.fresh_context must be true"})

        if isinstance(stage, str) and stage in STAGES and actor.get("agent") != f"cfd-{stage}":
            problems.append({"code": "role_mismatch", "location": rel_path, "message": "actor.agent does not match stage"})
        kind = data.get("review_kind")
        if stage == "reviewer":
            if not isinstance(kind, str) or kind not in REVIEW_KINDS:
                problems.append({"code": "invalid_review_kind", "location": rel_path, "message": "expected plan, diagnosis or final"})
            elif kind == "final" and verdict == "proceed":
                problems.append({"code": "invalid_verdict", "location": rel_path, "message": "final review requires an explicit verdict"})
        if verdict == "recommend-evidence-complete" and not _is_final(data):
            problems.append({"code": "premature_recommendation", "location": rel_path, "message": "only final review may recommend completion"})

        md_pair = path.with_suffix(".md")
        if not md_pair.is_file() or md_pair.stat().st_size == 0:
            problems.append({"code": "missing_markdown_handoff", "location": rel_path, "message": f"companion markdown missing: {md_pair.name}"})

        refs = data.get("evidence_refs")
        if not isinstance(refs, list):
            problems.append({"code": "invalid_evidence_refs", "location": rel_path, "message": "evidence_refs must be a list"})
            refs = []
        for ref in refs:
            ref_path = artifact_path(run_dir, str(ref)).resolve()
            if not ref_path.is_file():
                problems.append({"code": "missing_evidence_ref", "location": rel_path, "message": f"evidence file missing: {ref}"})

        findings = data.get("findings")
        if findings is not None and not isinstance(findings, list):
            problems.append({"code": "invalid_finding", "location": rel_path, "message": "findings must be a list"})
        for item in (findings if isinstance(findings, list) else []):
            missing = [k for k in FINDING_REQUIRED_STRINGS if not isinstance(item, dict) or not _nonempty_str(item, k)]
            if not isinstance(item, dict) or missing or item.get("severity") not in SEVERITIES:
                problems.append({"code": "invalid_finding", "location": rel_path, "message": f"invalid finding (missing={missing}): {item!r}"})

        decisions = data.get("decisions")
        if decisions is not None and not isinstance(decisions, list):
            problems.append({"code": "invalid_decision", "location": rel_path, "message": "decisions must be a list"})
        for dec in (decisions if isinstance(decisions, list) else []):
            missing = [k for k in DECISION_REQUIRED_STRINGS if not isinstance(dec, dict) or not _nonempty_str(dec, k)]
            if not isinstance(dec, dict) or missing or dec.get("status") not in DECISION_STATUSES:
                problems.append({"code": "invalid_decision", "location": rel_path, "message": f"invalid decision (missing={missing}): {dec!r}"})

        loaded.append((path, data, file_hash))

    loaded = _ordered_chain(run_dir, loaded, problems)
    producers = {
        _model_key(data)
        for _, data, _ in loaded
        if data.get("stage") in ("planner", "generator", "runner")
    }
    final = loaded[-1] if loaded and not problems and _is_final(loaded[-1][1]) else None
    final_model = _model_key(final[1]) if final else ""
    heterogeneous_final = bool(producers and "" not in producers and final_model and final_model not in producers)

    all_findings: list[dict[str, Any]] = []
    all_decisions: list[dict[str, Any]] = []
    roster: list[dict[str, Any]] = []

    for path, data, file_hash in loaded:
        rel_path = path.relative_to(run_dir).as_posix()
        actor = _actor(data)
        roster.append(
            {
                "handoff_id": data.get("handoff_id"),
                "stage": data.get("stage"),
                "review_kind": data.get("review_kind"),
                "round": data.get("round"),
                "agent": actor.get("agent"),
                "model_id": actor.get("model_id"),
                "fresh_context": actor.get("fresh_context"),
                "created_utc": data.get("created_utc"),
                "verdict": data.get("verdict"),
                "json_path": rel_path,
                "md_path": path.with_suffix(".md").relative_to(run_dir).as_posix(),
                "sha256": file_hash,
            }
        )
        for item in data["findings"] if isinstance(data.get("findings"), list) else []:
            if not isinstance(item, dict):
                continue
            all_findings.append({"handoff_id": data.get("handoff_id"), "stage": data.get("stage"), "model_id": actor.get("model_id"), **item})
        for dec in data["decisions"] if isinstance(data.get("decisions"), list) else []:
            if not isinstance(dec, dict):
                continue
            all_decisions.append({"handoff_id": data.get("handoff_id"), "stage": data.get("stage"), "model_id": actor.get("model_id"), **dec})

    severity_counts = {sev: sum(1 for f in all_findings if f.get("severity") == sev) for sev in ("blocker", "major", "minor", "info")}
    dissents = [d for d in all_decisions if d.get("status") in {"rejected", "revised", "escalated-to-human"}]

    return {
        "schema_version": 1,
        "tool": "review_archive.py",
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "PASS" if not problems else "FAIL",
        "chain_intact": not problems,
        "packet_count": len(loaded),
        "has_final_review": final is not None,
        "final_ai_verdict": final[1]["verdict"] if final else None,
        "final_review_path": roster[-1]["md_path"] if final else None,
        "heterogeneous_final_review": heterogeneous_final,
        "human_review_required": True,
        "severity_counts": severity_counts,
        "dissent_count": len(dissents),
        "problems": problems,
        "roster": roster,
        "findings": all_findings,
        "decisions": all_decisions,
    }
def render_audit_trail(run_dir: Path, summary: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# 多模型仿真审查与决策留痕报告 — {run_dir.name}",
        "",
        f"- 生成时间 (UTC): `{summary['generated_utc']}`",
        f"- 交接链完整性: **{summary['status']}** (`packet_count={summary['packet_count']}`)",
        f"- AI 终审建议结论: **{summary.get('final_ai_verdict') or 'PENDING'}** (异构独立终审: `{summary['heterogeneous_final_review']}`)",
        "- **治理边界**: 多模型审查最高仅可建议 `EVIDENCE-COMPLETE`；升格为 `PASS` 必须由下方具名人工审批人签核。",
        "",
        "## 1. 模型分工与防篡改交接链",
        "",
        "| 交接 ID | 阶段 | 轮次 | Agent | 模型 | 隔离上下文 | 结论 | 交接文档 | SHA256（前 12 位） |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in summary["roster"]:
        lines.append(
            f"| `{_cell(row['handoff_id'])}` | `{_cell(row.get('review_kind') or row['stage'])}` | {row['round']} | `{_cell(row['agent'])}` | "
            f"`{_cell(row['model_id'])}` | `{row['fresh_context']}` | `{_cell(row['verdict'])}` | "
            f"`{_cell(row['md_path'])}` | `{str(row['sha256'])[:12]}` |"
        )
    lines.extend(["", "## 2. 关键决策与跨模型分歧台账", ""])
    if summary["decisions"]:
        lines.extend(["| 交接 ID | 阶段 / 模型 | ID | 议题 | 状态 | 方案 | 依据 |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for dec in summary["decisions"]:
            lines.append(
                f"| `{_cell(dec.get('handoff_id'))}` | `{_cell(dec.get('stage'))}` / `{_cell(dec.get('model_id'))}` | "
                f"`{_cell(dec.get('id', '?'))}` | {_cell(dec.get('topic'))} | `{_cell(dec.get('status'))}` | "
                f"{_cell(dec.get('proposal'))} | {_cell(dec.get('rationale'))} |"
            )
    else:
        lines.append("暂无决策记录。")
    lines.extend(["", "## 3. 审查发现清单", ""])
    if summary["findings"]:
        lines.extend(["| 严重度 | 交接 ID | 阶段 / 模型 | ID | 结论陈述 | 证据路径 | 后续动作 |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for item in summary["findings"]:
            lines.append(
                f"| `{_cell(item.get('severity'))}` | `{_cell(item.get('handoff_id'))}` | "
                f"`{_cell(item.get('stage'))}` / `{_cell(item.get('model_id'))}` | `{_cell(item.get('id', '?'))}` | "
                f"{_cell(item.get('claim'))} | `{_cell(item.get('evidence_path'))}` | {_cell(item.get('action_required'))} |"
            )
    else:
        lines.append("暂无审查发现。")
    if summary["problems"]:
        lines.extend(["", "## 交接链校验异常", ""])
        lines.extend(f"- `{_cell(p['code'])}` at `{_cell(p['location'])}`: {_cell(p['message'])}" for p in summary["problems"])
    lines.extend([
        "",
        "## 4. 人工复审与签核清单",
        "",
        "- [ ] 已核对防篡改交接链完整性（`status == PASS`）及终审模型异构独立性",
        "- [ ] 已逐项复核所有 `blocker` / `major` 发现及历轮数值调整方案",
        "- [ ] 已直接打开检查全部交付图件/表格（非仅凭 `receipt-only` 放行）",
        "- [ ] 已确认 `gates.json` 判据及 `outputs.json` 指标符合物理仿真目标",
        "",
        "- **人工审批人**: `________________`",
        "- **终审结论**: `PASS` / `FAIL-ACCEPTED` / `REJECT`",
        "- **签核时间 (UTC)**: `________________`",
        "- **复审意见**:",
        "",
    ])
    return "\n".join(lines)
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify and archive multi-model simulation reviews.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_verify = sub.add_parser("verify", help="validate handoff chain integrity")
    p_verify.add_argument("run_dir", type=Path)

    p_sum = sub.add_parser("summarize", help="validate and write review_summary.json + decision_audit_trail.md")
    p_sum.add_argument("run_dir", type=Path)

    p_hash = sub.add_parser("hash", help="print sha256 of a handoff file")
    p_hash.add_argument("file", type=Path)

    args = parser.parse_args(argv)
    if args.cmd == "hash":
        target = args.file.expanduser().resolve()
        if not target.is_file():
            print(f"review_archive.py: file not found: {target}", file=sys.stderr)
            return 2
        print(sha256_file(target))
        return 0

    run_dir = args.run_dir.expanduser().resolve()
    if not run_dir.is_dir():
        print(f"review_archive.py: not a directory: {run_dir}", file=sys.stderr)
        return 1

    summary = verify_reviews(run_dir)
    if args.cmd == "summarize":
        reviews_dir = artifact_path(run_dir, "reviews")
        reviews_dir.mkdir(parents=True, exist_ok=True)
        (reviews_dir / "review_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (reviews_dir / "decision_audit_trail.md").write_text(
            render_audit_trail(run_dir, summary), encoding="utf-8"
        )

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["status"] == "PASS" else 2
if __name__ == "__main__":
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
