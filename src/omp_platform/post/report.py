"""Offline Markdown evidence report builder backed by SQLite RunStore."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any

from ..memory.history import render_history
from ..security import atomic_write_text, resolve_confined_path
from ..store import RunStore, RunStoreError, sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from ..viz.audit import audit_report_figure_hashes
from .delivery import MANIFEST, REPORT
from .facts import RunFacts, read_assessment_facts

_PRODUCER = 'omp_platform.post.report'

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


def _render_sections(store: RunFacts | RunStore, *, exclude_self_report: bool = False, modern=False,
                     proof=None, figure_review=None) -> tuple[Verdict, dict[str, Any], dict[str, str]]:
    meta = store.get_run_meta(flush_projections=False)
    gates = store.list_gates()
    txs = store.list_transactions()
    artifacts = store.list_artifacts()
    if exclude_self_report:
        artifacts = [a for a in artifacts if a["rel_path"] != REPORT]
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

    external = any(a["role"] in {"final_case", "final_data", "reload_receipt"}
                   and a["producer"] != "cfd_transaction" for a in artifacts)
    if external and overall == MECHANICAL_MAX_VERDICT:
        overall = Verdict.UNKNOWN

    gate_lines = ["| Gate | Verdict | Reason |", "|---|---|---|"]
    for g in gates:
        gate_lines.append(f"| `{g['gate_id']}` | `{g['verdict']}` | {g['reason']} |")

    if not txs:
        tx_lines = ["- External artifacts only; no controlled solve." if external else "- None recorded."]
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
    elif spec.get('schema_version') == 4 and spec.get('execution'):
        from .solve_evidence import evidence_check
        if modern:
            from .assessment import determine_requirements, review_numerics
            from .delivery import active_requirements, review_figures
            req = active_requirements(store, determine_requirements(spec, 'solve'))
            if req['figures']:
                store.watch(MANIFEST)
            review, proof = review_numerics(store, req, proof=proof)
            numerical, coverage = review['numerical'], review['evidence']
            figures, issue = figure_review or review_figures(store, req['figures'], proof)
            evidence = dict(proof or {'verdict': Verdict.BLOCKED.value}, figures=figures)
            # No dependence on a Gate that will itself be advanced after registration.
            overall = Verdict(evidence['verdict'])
            if overall == MECHANICAL_MAX_VERDICT and (issue or numerical['state'] != 'accepted'):
                overall = Verdict.UNKNOWN
        else:
            evidence = evidence_check(store, spec)
        if overall != Verdict.BLOCKED and evidence['verdict'] in ('BLOCKED', 'FAIL'):
            overall = Verdict(evidence['verdict'])
        elif overall == MECHANICAL_MAX_VERDICT:
            overall = Verdict(evidence['verdict'])
        rows = [f"- Verification: `{evidence.get('reason', evidence['verdict'])}`"]
        if modern:
            execution, tx = review['execution'], review['transaction_integrity']
            rows.extend([
                f"- Scope: `{req['scope']}`; frozen specification: `{meta['spec_sha256']}`.",
                f"- Execution: `{execution['state']}`; Job: `{execution['job_id'] or '-'}`; "
                f"reason: `{', '.join(execution['reason_codes']) or '-'}`.",
                f"- Transaction integrity: `{tx['state']}`; terminal: `{tx['terminal_tx_id'] or '-'}`.",
                f"- Numerical: `{numerical['state']}`; numerical evidence: `{coverage['state']}`.",
                f"- Planned figures: `{', '.join(req['figures']) or '-'}`; verified: "
                f"`{', '.join(x['figure_id'] for x in figures) or '-'}`; issue: `{issue or '-'}`.",
                "- This diagnostic report is not a delivery receipt or an independent physical sign-off. "
                "Check current validity with `inspect-artifacts --verify-hashes`.",
                "", "| Requirement | Finding | Evidence | Reason |", "|---|---|---|---|",
            ])
            for item in numerical['checks']:
                rows.append(f"| `{item['requirement']}` | {item['finding']} | {item['evidence']} | "
                            f"{', '.join(item['reason_codes']) or '-'} |")
            rows.append("")
            if numerical['state'] != 'accepted':
                rows.append("- Not qualified as a converged quantitative result.")
        if evidence.get('balance', {}).get('source'):
            rows.append(f"- Reload receipt SHA-256: `{evidence['balance']['source']['receipt_sha256']}`")
        for stage in evidence.get('stages', []):
            last = stage['last']
            values = last if stage['plan']['mode'] == 'transient' else last['values']
            rows.append(f"- {stage['completed']} iterations: {stage['stop']}; residuals: `{values}`")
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
        if evidence.get("port_audit"):
            check = evidence["port_audit"]
            rows.append(f"- Surface integral check `{check['status']}` (scale {check['integral_scale']:.8g})")
        if 'temperature_rise_k' in evidence:
            rows.append(f"- Bulk temperature rise: {evidence['temperature_rise_k']:.8g} K")
        if evidence.get('figures'):
            rows.extend(['','| Figure | Image SHA-256 |', '|---|---|'])
            for fig in evidence['figures']:
                rows.append(f"| `{fig['figure_id']}` | `{fig['image_sha256'][:12]}` |")
            for fig in evidence['figures']:
                rows.append(f"\n![{fig['figure_id']}](figures/{fig['image_rel_path']})")
                if fig.get('execution_sha256'):
                    rows.append(f"\nFigure plan `{fig['plan_sha256']}` · execution `{fig['execution_sha256']}`")
                    for product in fig.get("products", ()):
                        rows.append(f"- {product['role']} · [{product['product_id']}](figures/{product['caption']})")
                    for name in sorted(fig['supplement_sha256']):
                        if name.endswith(('.csv', '.md', '.json', '.pdf')):
                            rows.append(f"- [{name}](figures/{name})")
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


def _registered_report(facts: RunFacts, path: Path) -> bool:
    return any(a['rel_path'] == REPORT and a['role'] == 'report' and not a['pruned']
               and a['producer'] == _PRODUCER and a['sha256'] == facts.file_digest(path, sha256_file)
               for a in facts.artifacts)


def _render_report(facts: RunFacts, *, modern: bool, basis: str) -> tuple[str, Verdict, bool]:
    overall, ctx, sections = _render_sections(facts, exclude_self_report=True, modern=modern)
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
        f"- **Mechanical Overall Verdict**: `{overall.value}` (mechanical checks cap at `{MECHANICAL_MAX_VERDICT.value}`; `Physical PASS` requires objective gate verification)",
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

    if modern:
        lines.extend([f"<!-- omp:report:v3:{basis} -->",
                      "Gate, artifact and Memory records are snapshots at issuance, not current sign-off.", ""])
    if 'measurements' in sections:
        lines.extend(['## 5. Verified measurements', '', _wrap_section('measurements', sections['measurements']), ''])
    lines.extend(['## 工程记忆使用记录', '', _wrap_section('memory', sections['memory']), ''])
    return "\n".join(lines), overall, ctx["recovery_halted"]


def build_offline_report(run_dir: str | Path, *, grant_id: str | None = None) -> dict[str, Any]:
    """Publish a diagnostic without asserting delivery, numerical acceptance or sign-off."""
    from ..store._publication import Publication

    store = RunStore(run_dir)
    with Publication(store, 'report', _PRODUCER, grant_id=grant_id) as pub:
        facts = read_assessment_facts(store, depth='full', include_history=True)
        report_path = resolve_confined_path(REPORT, [store.run_dir])
        if report_path.exists() and not (report_path.is_file() and _registered_report(facts, report_path)):
            raise ValueError('report_modified_or_unregistered: move result/report.md aside '
                             'to preserve manual edits before rebuilding')
        modern = bool(facts.anchor.get('anchored') and facts.spec.get('execution'))
        basis = facts.basis()['report_content']

        def guard():
            if (facts.recheck(store, scope='report_content') if modern else facts.recheck(store)):
                raise ValueError('basis_changed')

        pub.guard = guard
        pub.installed_guard = guard if modern else None
        pub.dependencies = {'report_content': basis}
        text, overall, halted = _render_report(facts, modern=modern, basis=basis)
        atomic_write_text(pub.stage / REPORT, text)
        pub.add(REPORT, 'report', expected_sha256=hashlib.sha256(text.encode()).hexdigest())
        try:
            art, = pub.commit()
        except sqlite3.Error as exc:
            raise RunStoreError('report_registration_failed') from exc
    return {
        "status": "ok",
        "overall_verdict": overall.value,
        "recovery_halted": halted,
        "report_path": str(report_path),
        "artifact": art,
    }


def check_report_sync(
    run_dir: str | Path,
    *,
    report_md_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    facts: RunFacts | None = None,
    proof=None,
    figure_review=None,
) -> dict[str, Any]:
    """Read-only check verifying report auto-sync markers and figure SHA-256 prefixes."""
    from ..store._publication import verified_group

    store = RunStore(run_dir)
    rpath = Path(report_md_path) if report_md_path is not None else resolve_confined_path(REPORT, [store.run_dir])
    if not rpath.is_file():
        return {
            "status": "stale",
            "report_path": str(rpath),
            "sync_errors": [{"section": "report", "reason": "missing_report_file"}],
            "figure_hash_audit": None,
        }

    own_snapshot = facts is None
    facts = facts or read_assessment_facts(store, depth='full', include_history=True)
    text = rpath.read_text(encoding="utf-8")
    current = '<!-- omp:report:v3:' in text
    modern = current or '<!-- omp:report:v2:' in text
    overall, _, expected = _render_sections(facts, exclude_self_report=True, modern=modern,
                                            proof=proof, figure_review=figure_review)
    found = {m.group("name"): m.group("body") for m in _SECTION_RE.finditer(text)}

    sync_errors: list[dict[str, str]] = []
    try:
        group = verified_group(facts, 'report')
    except ValueError:
        group = None
        sync_errors.append({"section": "report", "reason": "invalid_report_publication"})
    if current and not group:
        sync_errors.append({"section": "report", "reason": "missing_report_publication"})
    if group or modern:
        basis = facts.basis(legacy=modern and not current)['report_content']
        version = 'v3' if current else 'v2'
        if modern and f"<!-- omp:report:{version}:{basis} -->" not in text:
            sync_errors.append({"section": "basis", "reason": "report_basis_changed"})
        if group and (group['dependencies'].get('report_content') != basis
                      or [f['rel_path'] for f in group['files']] != [REPORT]):
            sync_errors.append({"section": "report", "reason": "report_publication_mismatch"})
        if not _registered_report(facts, rpath):
            sync_errors.append({"section": "report", "reason": "unverified_report_registration"})
    for name in expected:
        if name not in found:
            sync_errors.append({"section": name, "reason": "missing_auto_sync_marker"})
        elif (modern and name in ('memory', 'gates')) or (current and name == 'artifacts'):
            continue  # The registered digest authenticates these historical sections.
        elif name != "artifacts" and found[name] != expected[name]:
            # Archived reports before the absolute-energy label fix are hash-pinned.
            if (not group and name == 'measurements'
                    and found[name] == expected[name].replace('energy_balance_abs_err_w [absolute W]',
                                                              'energy_balance_abs_err_w [relative]')
                    and any(a['rel_path'] == REPORT and not a['pruned']
                            and a['sha256'] == facts.file_digest(rpath, sha256_file) for a in facts.artifacts)):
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
    elif not current or '](figures/' in found.get('measurements', ''):
        # A diagnostic about a failed render does not cite the broken bundle.
        for rel in (MANIFEST, 'report/figures/figure_manifest.json'):
            candidate = resolve_confined_path(rel, [store.run_dir])
            if candidate.is_file():
                mpath = candidate
                break

    fig_audit: dict[str, Any] | None = None
    if mpath is not None:
        try:
            fig_audit = audit_report_figure_hashes(rpath, mpath)
        except (ValueError, TypeError, AttributeError, OSError):
            fig_audit = {"verdict": Verdict.FAIL.value, "reason": "invalid_figure_manifest"}
        if fig_audit.get("mismatch_count", 0) > 0 or fig_audit.get("verdict") == Verdict.FAIL.value:
            sync_errors.append({"section": "figure_hashes", "reason": "stale_or_mismatched_figure_sha256"})

    event_chain_audit: dict[str, Any] | None = None
    # Projection health belongs to the standalone check, not delivery or sign-off.
    if own_snapshot and (store.evidence_dir / "events.jsonl").is_file():
        from ..store.projections import audit_projected_events

        event_chain_audit = audit_projected_events(store)
        if not event_chain_audit.get("ok"):
            sync_errors.append({"section": "event_chain", "reason": str(event_chain_audit.get("reason"))})

    if own_snapshot and facts.recheck():
        sync_errors.append({"section": "basis", "reason": "basis_changed"})
    return {
        "status": "ok" if not sync_errors else "stale",
        "overall_verdict": overall.value,
        "report_path": str(rpath),
        "manifest_path": str(mpath) if mpath is not None else None,
        "sync_errors": sync_errors,
        "figure_hash_audit": fig_audit,
        "event_chain_audit": event_chain_audit,
    }
