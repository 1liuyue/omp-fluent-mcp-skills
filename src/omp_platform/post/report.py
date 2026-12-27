"""Offline Markdown evidence report builder backed by SQLite RunStore."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..memory.history import render_history
from ..security import atomic_write_text
from ..store import RunStore, sha256_file, verify_event_chain
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from ..viz.audit import audit_report_figure_hashes

_SECTION_RE = re.compile(
    r"<!-- omp:auto:(?P<name>[a-z0-9_-]+):start -->\n(?P<body>.*?)\n<!-- omp:auto:(?P=name):end -->",
    re.DOTALL,
)


def _format_artifacts_table(artifacts: list[dict[str, Any]]) -> str:
    if not artifacts:
        return "- None registered yet."
    lines = ["| Path | Role | Size (B) | SHA-256 (prefix) |", "|---|---|---|---|"]
    for a in artifacts:
        lines.append(
            f"| `{a['rel_path']}` | `{a['role']}` | {a['size_bytes']} | `{a['sha256'][:12]}` |"
        )
    return "\n".join(lines)


def _format_recovery_section(recovery: dict[str, Any] | None) -> str:
    if not recovery:
        return "- No recovery interventions recorded."
    halted = bool(recovery.get("halted", False))
    reason = recovery.get("halt_reason") or "-"
    attempts = int(recovery.get("attempts", 0))
    max_attempts = int(recovery.get("max_attempts", 3))
    worsening = int(recovery.get("consecutive_worsening", 0))
    best_res = recovery.get("best_residual")
    best_str = f"{float(best_res):.6g}" if best_res is not None else "-"
    best_ckpt = recovery.get("best_checkpoint_ref") or "-"
    best_vec = recovery.get("best_residuals") or {}
    lines = [
        "| Halted | Halt Reason | Attempts | Consecutive Worsening | Best Residual | Best Checkpoint |",
        "|---|---|---|---|---|---|",
        f"| `{halted}` | `{reason}` | `{attempts}/{max_attempts}` | `{worsening}` | `{best_str}` | `{best_ckpt}` |",
    ]
    if isinstance(best_vec, dict) and best_vec:
        vec_items = ", ".join(f"{k}={float(v):.6g}" for k, v in sorted(best_vec.items()))
        lines.append(f"\n- Best Equation Residuals: `{vec_items}`")
    return "\n".join(lines)


def _render_sections(store: RunStore, *, exclude_self_report: bool = False) -> tuple[Verdict, dict[str, Any], dict[str, str]]:
    meta = store.get_run_meta()
    gates = store.list_gates()
    txs = store.list_transactions()
    artifacts = store.list_artifacts()
    if exclude_self_report:
        artifacts = [a for a in artifacts if a["rel_path"] != "result/report.md"]
    unresolved = store.has_unresolved_transactions()
    recovery = store.get_recovery_state()
    recovery_halted = bool(recovery and recovery.get("halted", False))

    if unresolved or recovery_halted:
        overall = Verdict.BLOCKED
    elif any(g["verdict"] == Verdict.FAIL.value for g in gates):
        overall = Verdict.FAIL
    elif gates and all(g["verdict"] in {Verdict.EVIDENCE_COMPLETE.value, Verdict.PASS.value} for g in gates):
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.UNKNOWN

    gate_lines = ["| Gate | Verdict | Reason |", "|---|---|---|"]
    for g in gates:
        gate_lines.append(f"| `{g['gate_id']}` | `{g['verdict']}` | {g['reason']} |")

    if not txs:
        tx_lines = ["- None recorded."]
    else:
        tx_lines = ["| TX ID | Layer | Status | Resolution |", "|---|---|---|---|"]
        for t in txs:
            tx_lines.append(
                f"| `{t['tx_id']}` | `{t['layer']}` | `{t['status']}` | `{t['resolution'] or '-'}` |"
            )

    sections = {
        "gates": "\n".join(gate_lines),
        "transactions": "\n".join(tx_lines),
        "artifacts": _format_artifacts_table(artifacts),
        "recovery": _format_recovery_section(recovery),
        "memory": render_history(store.memory_history()),
    }
    integrity = store.verify_spec_snapshot_integrity()
    spec = integrity.get('spec') or {}
    if store.get_kv('spec_snapshot_sha256') and not integrity['ok']:
        overall = Verdict.BLOCKED
    elif spec.get('schema_version') in (2, 3) and spec.get('solution'):
        from .solve_evidence import evidence_check
        evidence = evidence_check(store, spec)
        if overall != Verdict.BLOCKED and evidence['verdict'] in ('BLOCKED', 'FAIL'):
            overall = Verdict(evidence['verdict'])
        elif overall == MECHANICAL_MAX_VERDICT:
            overall = Verdict(evidence['verdict'])
        rows = [f"- Verification: `{evidence.get('reason', evidence['verdict'])}`"]
        if evidence.get('balance', {}).get('source'):
            rows.append(f"- Reload receipt SHA-256: `{evidence['balance']['source']['receipt_sha256']}`")
        for stage in evidence.get('stages', []):
            rows.append(f"- {stage['completed']} iterations: {stage['stop']}; residuals: `{stage['last']['values']}`")
        for name, measurement in evidence.get('measurements', {}).items():
            rows.append(f"- `{name}` = {measurement['value']:.9g} {measurement['unit']} "
                        f"({', '.join(measurement['zones'])})")
        for metric in evidence.get('balance', {}).get('matrix', []):
            basis = 'absolute W' if metric['metric'] == 'energy_balance_abs_err_w' else metric.get('basis', 'relative')
            rows.append(f"- {metric['metric']} [{basis}]: {metric['observed']} (limit {metric['tolerance']}) — {metric['verdict']}")
        for zone, sample in evidence.get('ports', {}).items():
            rows.append(f"- {zone}: incoming {sample['incoming_kg_s']:.9g}, outgoing {sample['outgoing_kg_s']:.9g} kg/s")
        if proof := evidence.get('farfield_roundoff'):
            rows.append(f"- Strict net comparison failed for {proof['zone']}. "
                        f"Independent check `{proof['basis']}` used {proof['face_count']} faces "
                        f"and verified zero flux on {proof['other_boundary_faces']} other boundary faces. "
                        f"Fluent {proof['reported_kg_s']:.12g}, CFF fsum {proof['fsum_kg_s']:.12g}, "
                        f"absolute difference {proof['delta_kg_s']:.6g} kg/s "
                        f"(one ULP at gross flow {proof['gross_ulp_kg_s']:.6g} kg/s).")
        for zone, sample in evidence.get('thermal', {}).items():
            rows.append(f"- {zone}: heat into domain {sample['heat_rate_w']:.9g} W; mass-weighted temperature {sample.get('temperature_k', 'N/A')} K")
        if 'regional' in evidence:
            regional = evidence['regional']
            for role, region in regional['regions'].items():
                rows.append(f"- {role}: temperature min/volume average/max [K] {region['min_k']:.9g} / "
                            f"{region['volume_average_k']:.9g} / {region['max_k']:.9g}; volume {region['volume_m3']:.9g} m³; "
                            f"source {regional['source_power_w'][role]:.9g} W; net {regional['regional_net_w'][role]:.9g} W")
            for role, pair in regional['interfaces'].items():
                rows.append(f"- {role}: heat into A/B [W] {pair['into_a_w']:.9g} / {pair['into_b_w']:.9g}; "
                            f"sum {pair['imbalance_w']:.9g} W")
            rows.append(f"- External heat plus volume sources: {regional['global_net_w']:.9g} W")
            for name, value in regional['observables'].items():
                if name in spec['metrics']:
                    metric = spec['metrics'][name]
                    rows.append(f"- {name} ({metric['role']}, {metric['reduction']}, {metric['field']}): {value:.9g}")
                else:
                    metric = spec['engineering']['derived'][name]
                    rows.append(f"- {name} (`{metric['expression']}`): {value:.9g} {metric['unit']}")
        if 'temperature_rise_k' in evidence:
            rows.append(f"- Bulk temperature rise: {evidence['temperature_rise_k']:.8g} K")
        if evidence.get('figures'):
            rows.extend(['','| Figure | Image SHA-256 |', '|---|---|'])
            for fig in evidence['figures']:
                rows.append(f"| `{fig['figure_id']}` | `{fig['image_sha256'][:12]}` |")
            for fig in evidence['figures']:
                rows.append(f"\n![{fig['figure_id']}](figures/{fig['image_rel_path']})")
        sections['measurements'] = '\n'.join(rows)
    context = {
        "meta": meta,
        "unresolved_count": len(unresolved),
        "recovery_halted": recovery_halted,
        "recovery_halt_reason": recovery.get("halt_reason") if recovery else None,
    }
    return overall, context, sections


def _wrap_section(name: str, body: str) -> str:
    return f"<!-- omp:auto:{name}:start -->\n{body}\n<!-- omp:auto:{name}:end -->"


def build_offline_report(run_dir: str | Path) -> dict[str, Any]:
    """Generate ``result/report.md`` from ``.evidence/state.db`` and register it."""
    store = RunStore(run_dir)
    overall, ctx, sections = _render_sections(store, exclude_self_report=True)
    meta = ctx["meta"]

    halt_note = (
        f"`True` (`{ctx['recovery_halt_reason']}`)"
        if ctx["recovery_halted"]
        else "`False`"
    )
    lines = [
        f"# Offline Simulation Evidence Report — `{meta['run_id']}`",
        "",
        f"- **Decision**: {meta['decision']}",
        f"- **Mechanical Overall Verdict**: `{overall.value}` (mechanical checks cap at `{MECHANICAL_MAX_VERDICT.value}`; `Physical PASS` requires out-of-band human sign-off)",
        f"- **Storage Journal Mode**: `{meta['journal_mode']}`",
        f"- **Unresolved Transactions**: `{ctx['unresolved_count']}`",
        f"- **Recovery Halted**: {halt_note}",
        "",
        "## 1. Gates",
        "",
        _wrap_section("gates", sections["gates"]),
        "",
        "## 2. Saga Transactions",
        "",
        _wrap_section("transactions", sections["transactions"]),
        "",
        "## 3. Registered Artifacts",
        "",
        _wrap_section("artifacts", sections["artifacts"]),
        "",
        "## 4. Recovery State",
        "",
        _wrap_section("recovery", sections["recovery"]),
        "",
    ]

    if 'measurements' in sections:
        lines.extend(['## 5. Verified measurements', '', _wrap_section('measurements', sections['measurements']), ''])
    lines.extend(['## 工程记忆使用记录', '', _wrap_section('memory', sections['memory']), ''])
    report_path = store.run_dir / "result" / "report.md"
    atomic_write_text(report_path, "\n".join(lines))
    art = store.register_artifact(path=report_path, role="report", producer="omp_platform.post.report")
    return {
        "status": "ok",
        "overall_verdict": overall.value,
        "recovery_halted": ctx["recovery_halted"],
        "report_path": str(report_path),
        "artifact": art,
    }


def check_report_sync(
    run_dir: str | Path,
    *,
    report_md_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read-only check verifying report auto-sync markers and figure SHA-256 prefixes."""
    store = RunStore(run_dir)
    rpath = Path(report_md_path) if report_md_path is not None else store.run_dir / "result" / "report.md"
    if not rpath.is_file():
        return {
            "status": "stale",
            "report_path": str(rpath),
            "sync_errors": [{"section": "report", "reason": "missing_report_file"}],
            "figure_hash_audit": None,
        }

    text = rpath.read_text(encoding="utf-8")
    overall, _, expected = _render_sections(store, exclude_self_report=True)
    found = {m.group("name"): m.group("body") for m in _SECTION_RE.finditer(text)}

    sync_errors: list[dict[str, str]] = []
    for name in expected:
        if name not in found:
            sync_errors.append({"section": name, "reason": "missing_auto_sync_marker"})
        elif name != "artifacts" and found[name] != expected[name]:
            # Archived reports before the absolute-energy label fix are hash-pinned.
            if (name == 'measurements'
                    and found[name] == expected[name].replace('energy_balance_abs_err_w [absolute W]',
                                                              'energy_balance_abs_err_w [relative]')
                    and any(a['rel_path'] == 'result/report.md' and not a['pruned']
                            and a['sha256'] == sha256_file(rpath) for a in store.list_artifacts())):
                continue
            sync_errors.append({"section": name, "reason": "content_drift_from_state_db"})
        elif name == "artifacts":
            got_lines = [ln for ln in found[name].splitlines() if "`result/report.md`" not in ln]
            got_norm = "\n".join(got_lines)
            if len(got_lines) == 2 and got_lines[0].startswith("| Path |"):
                got_norm = "- None registered yet."
            if got_norm != expected[name]:
                sync_errors.append({"section": name, "reason": "content_drift_from_state_db"})

    verdict_marker = f"**Mechanical Overall Verdict**: `{overall.value}`"
    if verdict_marker not in text:
        sync_errors.append({"section": "overall_verdict", "reason": "verdict_mismatch_or_missing"})

    mpath: Path | None = None
    if manifest_path is not None:
        mpath = Path(manifest_path)
    else:
        for candidate in (
            store.run_dir / "result" / "figures" / "figure_manifest.json",
            store.run_dir / "report" / "figures" / "figure_manifest.json",
        ):
            if candidate.is_file():
                mpath = candidate
                break

    fig_audit: dict[str, Any] | None = None
    if mpath is not None:
        fig_audit = audit_report_figure_hashes(rpath, mpath)
        if fig_audit.get("mismatch_count", 0) > 0 or fig_audit.get("verdict") == Verdict.FAIL.value:
            sync_errors.append({"section": "figure_hashes", "reason": "stale_or_mismatched_figure_sha256"})

    event_chain_audit: dict[str, Any] | None = None
    events_path = store.evidence_dir / "events.jsonl"
    if events_path.is_file():
        expected_head: str | None = None
        run_json_path = store.run_dir / "run.json"
        if run_json_path.is_file():
            try:
                expected_head = json.loads(run_json_path.read_text(encoding="utf-8")).get("events_head_sha256")
            except ValueError:
                expected_head = None
        event_chain_audit = verify_event_chain(events_path, expected_head_sha256=expected_head)
        if not event_chain_audit.get("ok"):
            sync_errors.append({"section": "event_chain", "reason": str(event_chain_audit.get("reason"))})

    return {
        "status": "ok" if not sync_errors else "stale",
        "overall_verdict": overall.value,
        "report_path": str(rpath),
        "manifest_path": str(mpath) if mpath is not None else None,
        "sync_errors": sync_errors,
        "figure_hash_audit": fig_audit,
        "event_chain_audit": event_chain_audit,
    }
