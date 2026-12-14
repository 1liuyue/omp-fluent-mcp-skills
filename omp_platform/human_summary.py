"""Deterministic, evidence-bound Chinese README for one Fluent simulation run.

The renderer reads only control artifacts exposed by :class:`RunArtifactStore`,
so new layout and legacy runs use the same access seam. It never infers physical
quantities: every value shown comes from run.json, gates.json, outputs.json,
events.jsonl, current.json or manifest.json. The overall verdict and open gates
come from the gate projection kernel, so this view cannot drift from the
validator's closure. The same module is the Evidence Store facade for the
portable Human Summary projection consumed by the CLI and dashboards.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from .evidence_io import RunArtifactStore
from .verdicts import EVIDENCE_COMPLETE, NOT_APPLICABLE, PASS, UNKNOWN

_ROOT = Path(__file__).resolve().parents[1]
_SKILL_SCRIPTS = _ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
if str(_SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS))

import summary_projection  # noqa: E402

CONTROL_ARTIFACTS = tuple(summary_projection.CONTROL_ARTIFACTS)
L4A_ARTIFACTS = tuple(summary_projection.L4A_ARTIFACTS)

SECTION_TITLES = (
    "## 1. 本轮任务与授权",
    "## 2. 输入文件与 SHA-256",
    "## 3. 完整仿真设置",
    "## 4. 执行记录",
    "## 5. 结果摘要",
    "## 6. 证据索引",
    "## 7. 偏差与未验证项",
    "## 8. 签核",
)

_CONTROL_FILES = (
    "run.json",
    "gates.json",
    "outputs.json",
    "events.jsonl",
    "current.json",
    "manifest.json",
)
_POSITIVE_GATE_VERDICTS = frozenset({PASS, EVIDENCE_COMPLETE, NOT_APPLICABLE})


def _parse_events(raw: str) -> list[dict[str, Any]]:
    """Parse every valid JSONL event object, skipping unreadable lines."""
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(item, dict):
            events.append(item)
    return events


def display_text(value: Any) -> str:
    if value is None:
        return "未提供"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def format_cell(value: Any) -> str:
    return display_text(value).replace("\r", " ").replace("\n", "<br>").replace("|", "\\|")


def _block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=str)


def _first(*values: Any) -> str:
    for value in values:
        if value is None or isinstance(value, (dict, list)):
            continue
        text = str(value).strip()
        if text:
            return text
    return "未提供"


def _gate_entries(gates_doc: dict[str, Any]) -> list[dict[str, Any]]:
    gates = gates_doc.get("gates")
    if not isinstance(gates, list):
        return []
    return [gate for gate in gates if isinstance(gate, dict)]


def _output_groups(outputs_doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    groups: list[tuple[str, dict[str, Any]]] = []
    for key in ("outputs", "figures"):
        entries = outputs_doc.get(key)
        if not isinstance(entries, list):
            continue
        groups.extend((key, entry) for entry in entries if isinstance(entry, dict))
    return groups


def _uninspected_groups(groups: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    return [(group, entry) for group, entry in groups if not entry.get("inspected")]


def format_open_gates(open_gates: list[dict[str, Any]]) -> str:
    """Render canonical open gates as ``name=verdict`` pairs; empty means closed."""
    return ", ".join(
        f"{gate.get('name')}={gate.get('verdict')}" for gate in open_gates
    ) or "无"


def format_verdict_counts(gates: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for gate in gates:
        verdict = str(gate.get("verdict") or UNKNOWN)
        counts[verdict] = counts.get(verdict, 0) + 1
    return ", ".join(f"{name}={counts[name]}" for name in sorted(counts)) or "无"


def _migration_facts(
    run: dict[str, Any], manifest: dict[str, Any], events: list[dict[str, Any]]
) -> tuple[str, str, str]:
    source = _first(run.get("migration_source"), manifest.get("migration_source"))
    if source == "未提供":
        for event in reversed(events):
            if str(event.get("action")) == "migrate_run" and event.get("before"):
                source = display_text(event.get("before"))
                break
    digest = _first(run.get("migration_source_sha256"), manifest.get("migration_source_sha256"))
    migrated_utc = _first(run.get("migrated_utc"), manifest.get("migrated_utc"))
    return source, digest, migrated_utc


def _artifact_fact(read: Any) -> dict[str, Any]:
    return {"status": read.status, "error": read.error}


def load_human_summary_facts(run_dir: str | Path) -> dict[str, Any]:
    """Load one run's control artifacts and receipts as projection facts; read-only."""
    store = RunArtifactStore(run_dir)
    artifacts: dict[str, dict[str, Any]] = {}
    docs: dict[str, Any] = {}
    events_text: str | None = None
    for name in summary_projection.CONTROL_ARTIFACTS:
        if name.endswith(".jsonl"):
            read = store.read_text(name)
            artifacts[name] = _artifact_fact(read)
            events_text = read.data if read.ok else None
        else:
            read = store.read_json(name)
            artifacts[name] = _artifact_fact(read)
            if read.ok:
                docs[name[:-5]] = read.data
    run = docs.get("run") if isinstance(docs.get("run"), dict) else {}
    adapters: list[dict[str, Any]] = []
    for adapter in run.get("adapters") or []:
        if not isinstance(adapter, dict):
            continue
        receipt = adapter.get("probe_evidence")
        try:
            present = bool(receipt) and store.path_for(str(receipt)).is_file()
        except (OSError, ValueError):
            present = False
        adapters.append({
            "id": adapter.get("id", "?"),
            "inventory_names": adapter.get("inventory_names"),
            "probe_present": present,
        })
    review_read = store.read_json("reviews/review_summary.json")
    review = review_read.data if review_read.ok and isinstance(review_read.data, dict) else None
    # The kernel owns receipt display normalization, so both adapters pass raw payloads.
    from .l4a_artifacts import L4A_PRODUCER_ARTIFACTS

    l4a: dict[str, dict[str, Any]] = {}
    for filename in L4A_PRODUCER_ARTIFACTS:
        read = store.read_json(f"derived/{filename}")
        if read.ok and isinstance(read.data, dict):
            l4a[filename] = read.data
    manifest = docs.get("manifest") if isinstance(docs.get("manifest"), dict) else {}
    metadata = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
    entries = [
        entry for entry in metadata.values()
        if isinstance(entry, dict) and entry.get("kind") == "receipt"
    ]
    latest = summary_projection.latest_error_receipt(entries)
    body = None
    if latest is not None:
        read = store.read_json(str(latest.get("path") or ""))
        body = read.data if read.ok and isinstance(read.data, dict) else None
    return {
        "run_dir": str(store.run_dir),
        "layout": "legacy" if store.layout.legacy else "evidence",
        "default_version": store.layout.current_version,
        "structural": not isinstance(docs.get("run"), dict),
        "artifacts": artifacts,
        "run": docs.get("run"),
        "gates": docs.get("gates"),
        "outputs": docs.get("outputs"),
        "current": docs.get("current"),
        "manifest": docs.get("manifest"),
        "events_text": events_text,
        "adapter_evidence": adapters,
        "review": review,
        "review_audit_trail": store.path_for("reviews/decision_audit_trail.md").is_file(),
        "l4a_receipts": l4a,
        "error_receipts": entries,
        "latest_error_receipt": body,
    }


def project_human_summary_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Project already-loaded facts through the portable Human Summary kernel."""
    return summary_projection.project(facts)


def project_human_summary(run_dir: str | Path) -> dict[str, Any]:
    """Project one run's evidence into the shared Human Summary; read-only."""
    return project_human_summary_facts(load_human_summary_facts(run_dir))


def render_human_summary(run_dir: str | Path) -> str:
    """Render the fixed eight-section Chinese README for one run; read-only."""
    store = RunArtifactStore(run_dir)
    facts = load_human_summary_facts(run_dir)
    summary = project_human_summary_facts(facts)
    run = facts.get("run") if isinstance(facts.get("run"), dict) else {}
    gates_doc = facts.get("gates") if isinstance(facts.get("gates"), dict) else {}
    outputs_doc = facts.get("outputs") if isinstance(facts.get("outputs"), dict) else {}
    manifest = facts.get("manifest") if isinstance(facts.get("manifest"), dict) else {}
    events = _parse_events(str(facts.get("events_text") or ""))

    gates = summary["gates"]
    groups = _output_groups(outputs_doc)
    uninspected = _uninspected_groups(groups)
    overall = summary["overall_verdict"]
    open_gates = summary["closure"]["open_gates"]
    version = summary["current"]["result_version"]
    case_path = display_text(summary["current"]["case_path"])
    dat_path = display_text(summary["current"]["dat_path"])
    current_status = display_text(summary["current"]["status"])
    migration_source, migration_sha, migrated_utc = _migration_facts(run, manifest, events)
    l4a_facts = summary["l4a"]
    review = summary["review"]

    objective = run.get("objective") if isinstance(run.get("objective"), dict) else {}
    authorization = run.get("authorization") if isinstance(run.get("authorization"), dict) else {}
    manifests = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
    evidence_root = ".evidence/" if store.layout.evidence_dir.is_dir() else "run 根目录（legacy）"

    lines: list[str] = ["# 本轮仿真 Human Summary", ""]
    lines.extend([
        SECTION_TITLES[0],
        "",
        f"- Run ID: `{format_cell(run.get('run_id') or store.run_dir.name)}`",
        f"- Run 目录: `{format_cell(store.run_dir.name)}`",
        f"- 创建 UTC: `{format_cell(run.get('created_utc'))}`",
        f"- 模式: `{format_cell(run.get('mode'))}`",
        f"- 状态: `{format_cell(run.get('status'))}`；当前工件状态: `{format_cell(current_status)}`",
        f"- 结论级别: `{format_cell(run.get('conclusion_level'))}`",
        f"- 任务（objective.decision）: {format_cell(objective.get('decision'))}",
        f"- 交付物: {format_cell(objective.get('deliverables'))}",
        f"- 授权写操作: {format_cell(authorization.get('mutations'))}",
        f"- Session ownership: `{format_cell(authorization.get('session_ownership'))}`",
        f"- exit_permission: `{format_cell(authorization.get('exit_permission'))}`",
    ])
    if migration_source != "未提供":
        lines.extend([
            f"- 迁移来源: `{format_cell(migration_source)}`",
            f"- 迁移来源 SHA-256: `{format_cell(migration_sha)}`",
            f"- 迁移 UTC: `{format_cell(migrated_utc)}`",
        ])
    else:
        lines.append("- 迁移来源: 无")
    lines.append("")

    lines.extend([SECTION_TITLES[1], ""])
    inputs = run.get("inputs")
    if isinstance(inputs, list) and inputs:
        lines.extend(["| 角色 | 路径 | SHA-256 |", "| --- | --- | --- |"])
        for entry in inputs:
            if not isinstance(entry, dict):
                continue
            lines.append(
                f"| {format_cell(entry.get('role'))} | {format_cell(entry.get('path'))} | {format_cell(entry.get('sha256'))} |"
            )
    else:
        lines.append("- 无输入记录")
    lines.append("")

    lines.extend([
        SECTION_TITLES[2],
        "",
        "以下为 `run.json` 的完整原样投影；未出现的物理量不补推、不臆测。",
        "",
        "```json",
        _block(run),
        "```",
        "",
    ])

    lines.extend([
        SECTION_TITLES[3],
        "",
        f"- 事件数: {summary['event_count']}",
    ])
    if events:
        lines.extend([
            "- 最后事件（原样）:",
            "",
            "```json",
            _block(events[-1]),
            "```",
        ])
    else:
        lines.append("- 无事件记录")
    if summary["event_parse_errors"]:
        lines.append(f"- 事件解析错误: {len(summary['event_parse_errors'])}")
    lines.append("")

    lines.extend([
        SECTION_TITLES[4],
        "",
        f"- 当前 Result Version: `{format_cell(version)}`",
        f"- Overall verdict: `{format_cell(overall)}`",
        f"- Evidence status: `{format_cell(summary['evidence_status'])}`",
        f"- Open gates: {format_cell(format_open_gates(open_gates))}",
        f"- Missing declared gates: {format_cell(', '.join(summary['missing_gates']) or '无')}",
        f"- Missing evidence: {format_cell('; '.join(summary['missing_evidence']) or '无')}",
        f"- 门禁统计: {format_cell(format_verdict_counts(gates))}",
        f"- 当前 case: `{format_cell(case_path)}`",
        f"- 当前 data: `{format_cell(dat_path)}`",
        f"- outputs 条目: {summary['output_count']}；"
        f"figures 条目: {summary['figure_count']}；"
        f"未检查: {len(uninspected)}",
        "",
    ])
    if gates:
        lines.extend([
            "| Gate | Verdict | Reason | Evidence |",
            "| --- | --- | --- | --- |",
        ])
        for gate in gates:
            lines.append(
                f"| {format_cell(gate.get('name'))} | {format_cell(gate.get('verdict'))} | "
                f"{format_cell(gate.get('reason'))} | {format_cell(gate.get('evidence'))} |"
            )
    else:
        lines.append("- 无门禁记录")
    lines.append("")

    lines.extend([
        SECTION_TITLES[5],
        "",
        f"- 控制文件位置: `{evidence_root}`",
        "- 控制文件记录:",
        "",
    ])
    for name in _CONTROL_FILES:
        exists = store.path_for(name).is_file()
        lines.append(f"  - `{name}`: {'存在' if exists else '缺失'}")
    lines.extend([
        "",
        f"- Review chain: status=`{format_cell(review['status'])}`; "
        f"chain_intact=`{format_cell(review['chain_intact'])}`; "
        f"packets={review['packet_count']}; dissent={review['dissent_count']}",
        "- Manifest artifacts:",
    ])
    if manifests:
        lines.extend([
            "",
            "| ID | Path | Kind | Result Version | Inspected | SHA-256 |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for canonical_id in sorted(manifests, key=str):
            entry = manifests[canonical_id]
            if not isinstance(entry, dict):
                continue
            lines.append(
                f"| {format_cell(canonical_id)} | {format_cell(entry.get('path'))} | {format_cell(entry.get('kind'))} | "
                f"{format_cell(entry.get('result_version'))} | {format_cell(entry.get('inspected'))} | "
                f"{format_cell(entry.get('sha256'))} |"
            )
    else:
        lines.append("  - 无")
    lines.extend(["", "- outputs.json 投影:"])
    if groups:
        lines.extend([
            "",
            "| 分组 | Path | Kind | Inspected |",
            "| --- | --- | --- | --- |",
        ])
        for group, entry in groups:
            lines.append(
                f"| {format_cell(group)} | {format_cell(entry.get('path'))} | {format_cell(entry.get('kind'))} | "
                f"{format_cell(entry.get('inspected'))} |"
            )
    else:
        lines.append("  - 无")
    lines.append("")

    deviations = [
        gate for gate in gates
        if str(gate.get("verdict") or UNKNOWN) not in _POSITIVE_GATE_VERDICTS
    ]
    lines.extend([SECTION_TITLES[6], ""])
    if deviations:
        lines.extend([
            "| Gate | Verdict | Reason |",
            "| --- | --- | --- |",
        ])
        for gate in deviations:
            lines.append(
                f"| {format_cell(gate.get('name'))} | {format_cell(gate.get('verdict'))} | "
                f"{format_cell(gate.get('reason'))} |"
            )
    else:
        lines.append("- 无未达成门禁")
    lines.append("")
    if l4a_facts:
        lines.append("- L4a 证据（confidence / rollback / 未验证项）:")
        for fact in l4a_facts:
            rollback = f"`{format_cell(fact['rollback_target'])}`" if fact["rollback_target"] else "无"
            if fact["rollback_reason"]:
                rollback += f"（{format_cell(fact['rollback_reason'])}）"
            unverified = "；".join(fact["unverified"]) or "无"
            lines.append(
                f"  - `{format_cell(fact['locator'])}`: evidence_status=`{format_cell(fact['status'])}`; "
                f"confidence=`{format_cell(fact['confidence_level'])}`; rollback={rollback}; "
                f"未验证项: {format_cell(unverified)}"
            )
    else:
        lines.append("- L4a 证据: 无")
    lines.append("")
    if uninspected:
        lines.append("- 未检查输出/图件:")
        for group, entry in uninspected:
            lines.append(f"  - `{format_cell(group)}`: `{format_cell(entry.get('path'))}`")
    else:
        lines.append("- 未检查输出/图件: 无")
    if case_path == "未提供" or dat_path == "未提供":
        lines.append("- 当前 case/data 对不完整；不得据此声称求解状态已闭合。")
    if migration_source != "未提供":
        lines.append(f"- 迁移来源 `{format_cell(migration_source)}` 仅供追溯；迁移后门禁与签核须重新验证。")
    lines.append(
        f"- 运行记录状态 `{format_cell(run.get('status'))}`，结论级别 `{format_cell(run.get('conclusion_level'))}`；"
        "未具名签认前不得宣布 Physical PASS。"
    )
    lines.append("")

    lines.extend([
        SECTION_TITLES[7],
        "",
        "机械验证封顶于 `EVIDENCE-COMPLETE`；`PASS` 必须有绑定当前输入与证据版本的具名人工签核。",
        "",
    ])
    signed = [
        gate for gate in _gate_entries(gates_doc)
        if gate.get("approver") or gate.get("accepted_by") or gate.get("signoff")
    ]
    if signed:
        lines.extend([
            "| Gate | Verdict | Approver | Accepted by | Approval method | Signoff |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for gate in signed:
            lines.append(
                f"| {format_cell(gate.get('name'))} | {format_cell(gate.get('verdict'))} | "
                f"{format_cell(gate.get('approver'))} | {format_cell(gate.get('accepted_by'))} | "
                f"{format_cell(gate.get('approval_method'))} | {format_cell(gate.get('signoff'))} |"
            )
    else:
        lines.append("- 尚无具名签核记录；不得宣称 Physical PASS。")
    lines.append("")

    return "\n".join(lines)


def write_human_summary(run_dir: str | Path) -> Path:
    """Atomically write the rendered README.md at the run root."""
    store = RunArtifactStore(run_dir)
    return store.write_text_atomic("README.md", render_human_summary(run_dir))


def refresh_human_views(
    run_dir: str | Path,
    runs_dir: str | Path | None = None,
    *,
    status: Any = None,
    summary: Any = None,
) -> dict[str, Any]:
    """Refresh README and INDEX for one run; report complete or partial failure.

    Each file is written atomically on its own. A failure in one half never
    suppresses the other, and the returned ``status`` is ``complete`` only when
    both writes succeed.
    """
    from .run_index import upsert_run_index

    run_path = Path(run_dir).expanduser().resolve()
    base = Path(runs_dir).expanduser().resolve() if runs_dir is not None else run_path.parent
    result: dict[str, Any] = {
        "status": "complete",
        "run_dir": str(run_path),
        "readme": None,
        "index": None,
        "errors": [],
    }
    try:
        result["readme"] = str(write_human_summary(run_path))
    except (OSError, ValueError) as exc:
        result["errors"].append({"artifact": "README.md", "error": str(exc)})
    try:
        result["index"] = str(upsert_run_index(base, run_path, status=status, summary=summary))
    except (OSError, ValueError) as exc:
        result["errors"].append({"artifact": "INDEX.md", "error": str(exc)})
    if result["errors"]:
        result["status"] = "partial" if (result["readme"] or result["index"]) else "failed"
    return result


__all__ = [
    "CONTROL_ARTIFACTS",
    "L4A_ARTIFACTS",
    "SECTION_TITLES",
    "display_text",
    "format_cell",
    "format_open_gates",
    "format_verdict_counts",
    "load_human_summary_facts",
    "project_human_summary",
    "project_human_summary_facts",
    "refresh_human_views",
    "render_human_summary",
    "write_human_summary",
]
