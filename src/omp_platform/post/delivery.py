"""Reconstruct current publication from the frozen plan, registered producers and bytes."""
from __future__ import annotations

import json

from ..ir.figure_intent import obligations, signature
from ..spec_identity import canonical_digest
from ..security import resolve_confined_path
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT
from ..viz.audit import _audit_entries, check_image_content
from ..viz.publication import DIRECTORY, MANIFEST

REPORT = 'result/report.md'


def active_requirements(facts, requirements):
    """Use only the active ledger generation, never a proposed revision on disk."""
    if requirements['scope'] not in ('full', 'solve', 'deliver'):
        return requirements
    row = facts.publications.get('artifact_group:figures', {})
    edition = row.get('dependencies', {}).get('edition')
    if edition:
        return dict(requirements, figures=list(obligations(edition)), report='required')
    return requirements


def _current_figure(directory, fig, dependencies):
    from ..viz.render_worker import _load_rgb_array
    recipe = json.loads((directory / fig['recipe_rel_path']).read_bytes())
    if any(recipe.get(k) != fig[k] for k in ('figure_id', 'template', 'solution_sha256', 'case_sha256')):
        raise ValueError('figure_source_mismatch')
    if dependencies and not fig.get('legacy'):
        source = recipe.get('source') or {}
        if (source.get('tx_id') != dependencies['tx_id']
                or source.get('receipt_sha256') != dependencies['receipt_sha256']):
            raise ValueError('figure_source_mismatch')
    if 'intent_sha256' in fig:
        execution = canonical_digest([fig['intent_sha256'], recipe['source'], recipe['plan_sha256'],
                                      recipe['resolved_backend'], recipe['print_qc'], recipe['supplement_sha256']])
        if execution != fig['execution_sha256']:
            raise ValueError('figure_plan_mismatch')
    rgb = _load_rgb_array(directory / fig['image_rel_path'])
    if rgb is None or check_image_content(rgb)['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('figure_qc_failed')
    with (directory / fig['pdf_rel_path']).open('rb') as stream:
        if stream.read(5) != b'%PDF-':
            raise ValueError('figure_pdf_invalid')


def verify_figure_bundle(store, planned, receipt, *, current=False, source=None):
    """Replay committed membership, source identity and bytes; preserve historical proof rules."""
    from ..store._publication import verified_group
    path = resolve_confined_path(store.run_dir / MANIFEST, [store.run_dir])
    group = verified_group(store, 'figures')
    required = {MANIFEST}
    dependencies = None
    if group:
        if not source:
            from .solve_evidence import verified_solution
            _, source = verified_solution(store, verify_fields=False)
        dependencies = dict(tx_id=source['tx_id'], receipt_sha256=source['receipt_sha256'],
                            case_sha256=receipt['cas_sha256'], solution_sha256=receipt['dat_sha256'])
        if {k: v for k, v in group['dependencies'].items() if k != 'edition'} != dependencies:
            raise ValueError('figure_source_mismatch')
        current = True
    files = group['files'] if group else store.list_artifacts()
    artifacts = {a['rel_path']: a for a in files if not a.get('pruned')}

    def bound(rel, role, sha):
        item = artifacts.get(rel)
        return item and item['sha256'] == sha and (not current or (
            item['role'] == role and item['producer'] in ('figure_render', 'render_worker')))

    file_digest = getattr(store, 'file_digest', None)
    if not bound(MANIFEST, 'figure_manifest', file_digest(path, sha256_file) if file_digest else sha256_file(path)):
        raise ValueError('manifest_integrity')
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError('manifest_integrity')
    if group or data.get('schema_version') == 2:
        if (not group or data.get('schema_version') != 2 or data.get('kind') != 'figures'
                or data.get('run_id') != store.run_dir.name):
            raise ValueError('figure_publication_mismatch')
    audit = _audit_entries(path.parent, data, file_digest=file_digest)
    if audit['verdict'] != MECHANICAL_MAX_VERDICT.value:
        if any(m.get("reason") == "figure_semantic_mismatch" for m in audit.get("mismatches", [])):
            raise ValueError("figure_semantic_mismatch")
        if current and any(m.get('reason') == 'file_missing' for m in audit.get('mismatches', [])):
            raise ValueError('missing_figure')
        raise ValueError('manifest_integrity')
    figures = data['figures']
    modern = any('intent_sha256' in f for f in figures)
    if modern:
        if not group:
            raise ValueError('figure_publication_mismatch')
        spec = store.verify_spec_snapshot_integrity()['spec']
        expected = obligations(group['dependencies'].get('edition', spec))
        withdrawn = group['dependencies'].get('edition', {}).get('withdrawn_frozen', [])
        if sorted(obligations(spec).keys() - expected.keys()) != withdrawn:
            raise ValueError('missing_figure')
        for rel, item in artifacts.items():
            if item['role'] == 'figure_history' and rel.startswith(DIRECTORY + '/versions/'):
                required.add(rel)
    for fig in figures:
        if modern:
            key = fig['figure_id']
            if key in expected and fig.get('intent_sha256') != signature(expected[key]):
                raise ValueError('figure_plan_mismatch')
            if "analysis" in (expected.get(key, {}).get("job") or {}) and (
                    fig.get("measurement_version") != 2 or not fig.get("products")):
                raise ValueError("figure_semantic_mismatch")
            if not fig.get('execution_sha256'):
                raise ValueError('figure_plan_mismatch')
            for name, sha in fig['supplement_sha256'].items():
                rel = DIRECTORY + '/' + name
                if not bound(rel, 'figure_supplement', sha):
                    raise ValueError('unregistered_figure_artifact')
                required.add(rel)
        if (fig.get('qc_verdict') != MECHANICAL_MAX_VERDICT.value or not fig.get('image_sha256') or not fig.get('pdf_sha256')
                or fig.get('solution_sha256') != receipt['dat_sha256'] or fig.get('case_sha256') != receipt['cas_sha256']):
            raise ValueError('missing_or_stale_image')
        for key in ('image', 'pdf', 'recipe', 'svg'):
            if key == 'svg' and (not group or 'svg_rel_path' not in fig):
                continue
            rel = DIRECTORY + '/' + fig[key + '_rel_path']
            if not bound(rel, 'figure_' + key, fig[key + '_sha256']):
                raise ValueError('unregistered_figure_artifact')
            required.add(rel)
        if current:
            _current_figure(path.parent, fig, dependencies)
    if group and artifacts.keys() != required:
        raise ValueError('figure_publication_mismatch')
    if modern:
        if (set(planned) | expected.keys()) - {f['figure_id'] for f in figures}:
            raise ValueError('missing_figure')
    elif set(planned) - {f['template'] for f in figures}:
        raise ValueError('missing_figure')
    return figures


def review_figures(facts, planned, proof):
    if not planned:
        return [], None
    if not (facts.run_dir / MANIFEST).is_file():
        return [], 'missing_figure_manifest'
    if not proof or not proof.get('balance', {}).get('source'):
        return [], 'unverified_figure_source'
    by_role = {a['role']: a['sha256'] for a in facts.artifacts if not a['pruned']}
    try:
        return verify_figure_bundle(facts, planned, dict(cas_sha256=by_role['final_case'],
                                    dat_sha256=by_role['final_data']), current=True, source=proof['balance']['source']), None
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        code = str(exc)
        return [], code if code.isidentifier() else 'invalid_figure_bundle'


def assess_delivery(facts, requirements, proof):
    from .report import check_report_sync

    planned = requirements['figures']
    required = requirements['report'] == 'required'
    item = next((a for a in facts.artifacts if a['rel_path'] == REPORT), None)
    report = dict(required=required, registered=bool(item and not item['pruned']), exists=None,
                  trusted=None, hash_matches=None, synchronized=None)
    result = dict(state='not_requested', report=report, planned_figures=planned, verified_figures=[],
                  reason_codes=[], last_attempt=facts.attempt)
    if not required and not planned:
        return result
    if facts.depth == 'summary':
        return dict(result, state='undetermined', reason_codes=['full_replay_required'])
    reasons = result['reason_codes']
    figures, issue = review_figures(facts, planned, proof)
    result['verified_figures'] = [f['figure_id'] if 'intent_sha256' in f else f['template'] for f in figures]
    if issue:
        reasons.append(issue)
    try:
        path = resolve_confined_path(facts.run_dir / REPORT, [facts.run_dir])
        report.update(exists=path.is_file(), trusted=report['registered'] and item['role'] == 'report'
                      and item['producer'] == 'omp_platform.post.report')
        if not report['exists']:
            reasons.append('missing_report_file')
        elif not report['trusted']:
            reasons.append('untrusted_report_registration')
        else:
            report['hash_matches'] = facts.file_digest(path, sha256_file) == item['sha256']
            if not report['hash_matches']:
                reasons.append('report_hash_mismatch')
            else:
                sync = check_report_sync(facts.run_dir, facts=facts, proof=proof, figure_review=(figures, issue))
                report['synchronized'] = sync['status'] == 'ok'
                if not report['synchronized']:
                    reasons.append('report_out_of_sync')
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        reasons.append('report_unverifiable')
    if not reasons:
        state = 'complete'
    elif issue in ('missing_figure_manifest', 'missing_figure') and report['hash_matches'] and report['synchronized']:
        state = 'partial'
    elif item or report['exists']:
        state = 'stale'
    elif facts.attempt and facts.attempt['status'] == 'failed':
        state = 'failed'
    elif figures:
        state = 'partial'
    else:
        state = 'pending'
    return dict(result, state=state)
