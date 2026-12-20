"""Offline Markdown evidence report builder backed by SQLite RunStore."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..store import RunStore
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


def build_offline_report(run_dir: str | Path) -> dict[str, Any]:
    """Generate ``result/report.md`` from ``.evidence/state.db`` and register it."""
    store = RunStore(run_dir)
    meta = store.get_run_meta()
    gates = store.list_gates()
    txs = store.list_transactions()
    artifacts = store.list_artifacts()
    unresolved = store.has_unresolved_transactions()

    if unresolved:
        overall = Verdict.BLOCKED
    elif any(g["verdict"] == Verdict.FAIL.value for g in gates):
        overall = Verdict.FAIL
    elif all(g["verdict"] in {Verdict.EVIDENCE_COMPLETE.value, Verdict.PASS.value} for g in gates):
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.UNKNOWN

    lines = [
        f"# Offline Simulation Evidence Report — `{meta['run_id']}`",
        "",
        f"- **Decision**: {meta['decision']}",
        f"- **Mechanical Overall Verdict**: `{overall.value}` (mechanical checks cap at `{MECHANICAL_MAX_VERDICT.value}`; `Physical PASS` requires out-of-band human sign-off)",
        f"- **Storage Journal Mode**: `{meta['journal_mode']}`",
        f"- **Unresolved Transactions**: `{len(unresolved)}`",
        "",
        "## 1. Gates",
        "",
        "| Gate | Verdict | Reason |",
        "|---|---|---|",
    ]
    for g in gates:
        lines.append(f"| `{g['gate_id']}` | `{g['verdict']}` | {g['reason']} |")

    lines.extend(["", "## 2. Saga Transactions", ""])
    if not txs:
        lines.append("- None recorded.")
    else:
        lines.extend(["| TX ID | Layer | Status | Resolution |", "|---|---|---|---|"])
        for t in txs:
            lines.append(
                f"| `{t['tx_id']}` | `{t['layer']}` | `{t['status']}` | `{t['resolution'] or '-'}` |"
            )

    lines.extend(["", "## 3. Registered Artifacts", ""])
    if not artifacts:
        lines.append("- None registered yet.")
    else:
        lines.extend(["| Path | Role | Size (B) | SHA-256 (prefix) |", "|---|---|---|---|"])
        for a in artifacts:
            lines.append(
                f"| `{a['rel_path']}` | `{a['role']}` | {a['size_bytes']} | `{a['sha256'][:12]}` |"
            )
    lines.append("")

    report_path = store.run_dir / "result" / "report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    art = store.register_artifact(path=report_path, role="report", producer="omp_platform.post.report")
    return {
        "status": "ok",
        "overall_verdict": overall.value,
        "report_path": str(report_path),
        "artifact": art,
    }
