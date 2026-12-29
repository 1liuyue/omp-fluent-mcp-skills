"""Operation promises are not physical verdicts. Never persist transport projections."""
from __future__ import annotations

import math
import re

from ..verdicts import MECHANICAL_MAX_VERDICT
from .assessment import assess_run

_COMPLETE = MECHANICAL_MAX_VERDICT.value
_READ = {'run_status', 'case_inspect', 'inspect-artifacts', 'solve_monitor', 'flux_audit', 'validation_audit', 'mesh_audit',
         'recovery_diagnose', 'figure_audit'}
_PRIVATE = {'password', 'passwd', 'approval_token', 'approval_secret', 'server_info', 'server_info_file',
            'access_token', 'api_key', 'authorization', 'secret', 'token'}
# SDK failures can be embedded as plain text, including in legacy SQL JSON columns.
_CREDENTIAL = re.compile(r'''(?ix)server[-_ ]?info|bearer\s+|(?:password|passwd|token|secret|api[_-]?key|authorization)["']?\s*[:=]''')


def wire_result(payload):
    """Redact credentials and mark invalid observations without altering the original receipt."""
    invalid = []

    def clean(value, path):
        if isinstance(value, float) and not math.isfinite(value):
            invalid.append('.'.join(path))
            return None
        if isinstance(value, dict):
            out = value
            for key, item in value.items():
                name = str(key)
                if name.lower().replace('-', '_') in _PRIVATE:
                    if out is value:
                        out = value.copy()
                    del out[key]
                elif (isinstance(item, str) and (key in {'message', 'error', 'detail', 'reason', 'apply_error', 'rollback_error'}
                                                  or name.endswith('_json')) and _CREDENTIAL.search(item)):
                    if out is value:
                        out = value.copy()
                    out[key] = '{"redacted":true}' if name.endswith('_json') else 'Sensitive diagnostic withheld.'
                elif isinstance(item, (dict, tuple, list, float)):
                    result = clean(item, (*path, name))
                    if result is not item:
                        if out is value:
                            out = value.copy()
                        out[key] = result
            return out
        if isinstance(value, (list, tuple)):
            out = value
            for index, item in enumerate(value):
                result = clean(item, (*path, str(index)))
                if result is not item:
                    if out is value:
                        out = list(value)
                    out[index] = result
            return out
        return value

    result = clean(payload, ())
    if invalid and isinstance(result, dict):
        result['invalid_observations'] = dict(reason_code='non_finite_observation', paths=invalid)
    return result


def _met(contract, review, receipt):
    status = receipt.get('status')
    if status in ('error', 'unavailable', 'blocked', 'failed', 'unknown-interrupted', 'rolled_back'):
        return False
    if contract == 'mesh-build prepare-cad':
        return status == 'prepared' and bool(receipt.get('cad_sha256') and receipt.get('snapshot_sha256'))
    if contract == 'mesh-build preview':
        return status == 'preview' and bool(receipt.get('preview_sha256'))
    if contract == 'mesh-build':
        return (status == 'committed' and review.get('scope') == 'mesh'
                and review['transaction_integrity']['terminal_tx_id'] == receipt.get('tx_id')
                and review['numerical']['state'] == 'accepted')
    if contract == 'mesh-check':
        return status == 'ok' and receipt.get('overall_verdict') == _COMPLETE
    if contract == 'reopen-check':
        return status == 'ok' and receipt.get('reloaded') is True and receipt.get('finite_ok') is not False
    if contract in ('solve submit', 'solve retry'):
        return status == 'ok' and receipt.get('job', {}).get('state') in ('queued', 'running', 'paused', 'completed')
    if contract == 'solve run':
        return (receipt.get('state') == 'completed' and review.get('validity') == 'current'
                and review.get('execution', {}).get('state') == 'completed'
                and review['transaction_integrity']['state'] == 'committed'
                and review['delivery']['state'] in ('complete', 'not_requested')
                and not receipt.get('delivery_error') and not receipt.get('cleanup_error'))
    if contract == 'cfd_transaction':
        return status in ('preview', 'committed')
    if contract == 'build-report':
        return status == 'ok' and bool(receipt.get('report_path')) and review.get('validity') != 'stale'
    if contract == 'build-report --check':
        return status == 'ok' and not receipt.get('sync_errors') and review.get('validity') != 'stale'
    if contract == 'research-report --verify':
        return receipt.get('verdict') == _COMPLETE and not receipt.get('errors')
    if contract == 'research-report':
        return receipt.get('audit', {}).get('verdict') == _COMPLETE
    if contract == 'regional-study prepare':
        return receipt.get('unstarted') is True and bool(receipt.get('runs'))
    if contract == 'regional-study evaluate':
        return receipt.get('all_qualified') is True and ('gci' not in receipt or receipt['gci'].get('meets_limit') is True)
    if contract == 'validate-study':
        return receipt['meets_limit'] is True if 'meets_limit' in receipt else receipt.get('verdict') == _COMPLETE
    if contract == 'study report':
        return status == 'ok' or (status == 'incomplete' and receipt.get('report_generated') is True)
    if contract == 'study run':
        return status == 'ok' and points_completed(receipt.get('points', {}))
    if contract == 'profile qualify':
        rows = receipt.get('results')
        return bool(rows) and all(r.get('readback_verified') is True and r.get('operations') for r in rows)
    if contract == 'ingest-run':
        return receipt.get('ok') is True
    if contract in _READ:
        return status == 'ok'
    if contract == 'gate approve':
        return bool(receipt.get('gate_id') and receipt.get('verdict'))
    if contract in ('approve_gate', 'solve_control'):
        return status in ('ok', 'preview')
    if contract == 'figure_render':
        return status in ('ok', 'rendered') and receipt.get('image_rendered') is True
    raise ValueError('unknown_command_contract')


def evaluate_command(contract: str, assessment: dict | None, receipt: dict) -> dict:
    met = _met(contract, assessment or {}, receipt)
    reasons = []
    if not met:
        for field in ('error_code', 'reason', 'delivery_error', 'cleanup_error'):
            reason = receipt.get(field)
            if isinstance(reason, str) and reason.isidentifier() and reason not in reasons:
                reasons.append(reason)
        if receipt.get('requirements_met') is False:
            reasons.append('requested_requirements_not_met')
        if not reasons:
            reasons.append('command_commitment_unmet')
    return dict(contract=contract, met=met, reason_codes=reasons)


def project_result(contract, receipt, *, store=None, depth='summary', scope=None, assessment=None):
    """Attach only at the response boundary, never to a hash-pinned manifest or job."""
    if assessment is None:
        assessment = receipt.get('assessment')
    if assessment is None and store is not None:
        assessment = assess_run(store, depth=depth, scope=scope)
    if assessment is None:
        # Standalone native checks, file bundles and multi-Run commands have no single controlled solve.
        assessment = dict(assessment_version=1, scope=contract, purpose='operation', verification_depth='summary',
                          mechanical_verdict=receipt.get('overall_verdict', receipt.get('verdict')))
    if contract == 'solve_monitor' and 'transaction_integrity' in assessment:
        assessment = {k: assessment[k] for k in ('assessment_version', 'run_id', 'scope', 'purpose',
                      'verification_depth', 'execution', 'transaction_integrity', 'validity')}
        assessment['transaction_integrity'] = {k: v for k, v in assessment['transaction_integrity'].items()
                                                if k != 'outcomes'}
    outcome = evaluate_command(contract, assessment, receipt)
    return dict(receipt, assessment=assessment, command_outcome=outcome)


def completed_job(store, *, facts=None):
    """Reopen without a Worker, Grant change or implicit publication."""
    from .facts import read_assessment_facts
    from .assessment import assess_facts
    facts = facts or read_assessment_facts(store, depth='full', include_history=True)
    result = assess_facts(facts, scope='solve')
    return project_result('solve run', _job_receipt(store, facts, result), assessment=result)


def _job_receipt(store, facts, result):
    receipt = dict(facts.job, reopened=True)
    if error := store.solve_cleanup_error(facts.job):
        receipt['cleanup_error'] = error
    publication = result['delivery']
    if publication['state'] not in ('complete', 'not_requested'):
        receipt['delivery_error'] = next(iter(publication['reason_codes']), 'incomplete_delivery')
    return receipt


def assess_point(store, *, worker_exit=None, facts=None):
    """Historical completion, current publication and subprocess exit are separate facts."""
    from ..studies.members import member_assessment
    from .facts import read_assessment_facts
    facts = facts or read_assessment_facts(store, depth='full', include_history=True)
    review = member_assessment(store, facts=facts)
    result = _job_receipt(store, facts, review)
    point = dict(state=result['state'], run=str(store.run_dir), detail=result.get('detail'), selected=True,
                 assessment=review, comparison_eligible=None if comparison_ready(review) else False)
    for key in ('delivery_error', 'cleanup_error'):
        if key in result:
            point[key] = result[key]
    if worker_exit is not None:
        point['worker_exit'] = worker_exit
        if worker_exit:
            point['worker_error'] = 'worker_exit_after_commit'
    return point


def points_completed(rows):
    selected = [row for row in rows.values() if row['state'] != 'not_selected']
    return bool(selected) and all(
        row['state'] == 'completed' and row.get('selected', True)
        and not row.get('delivery_error') and not row.get('worker_error') and not row.get('cleanup_error')
        and row['assessment']['validity'] == 'current'
        and row['assessment']['execution']['state'] == 'completed'
        and row['assessment']['transaction_integrity']['state'] == 'committed' for row in selected)


def comparison_ready(review):
    """A point can inform a comparison without being delivered or signed."""
    return (review.get('verification_depth') == 'full' and review.get('validity') == 'current'
            and review.get('execution', {}).get('state') == 'completed'
            and review.get('transaction_integrity', {}).get('state') == 'committed'
            and review.get('numerical', {}).get('state') == 'accepted'
            and review.get('evidence', {}).get('state') == 'complete'
            and review.get('gates', {}).get('inputs', {}).get('finding') == 'met')


def _matches_point(row, point):
    review = row['assessment']
    source = row.get('source') or {}
    return (row.get('run_id') == point.get('run_id') == review.get('run_id')
            and row.get('case_sha256') and row.get('data_sha256') and source.get('fields_rehashed') is True
            and source.get('receipt_sha256') and source.get('tx_id')
            and source['tx_id'] == review['transaction_integrity'].get('terminal_tx_id'))


def study_assessment(rows, *, grids=(), definition=None, selection=None):
    """Keep the frozen denominator even when only a subset was requested or observed."""
    plan = (definition or {}).get('plan', {})
    planned = [p['name'] for p in plan.get('points', ())] if definition else list(rows)
    selected = {k: v for k, v in rows.items() if v['state'] != 'not_selected' and v.get('selected', True)}

    def matching(dimension, *states):
        return [name for name, row in selected.items()
                if row.get('assessment', {}).get(dimension, {}).get('state') in states]

    points = (definition or {}).get('points', {})
    eligible = [name for name, row in selected.items() if row.get('comparison_eligible') is True
                and row['state'] == 'qualified' and comparison_ready(row.get('assessment', {}))
                and (definition is None or name in points and _matches_point(row, points[name]))]
    rejected = matching('numerical', 'rejected')
    goal = False if rejected else None
    complete = bool(grids)
    for family in grids:
        metrics = family.get('metrics')
        if not isinstance(metrics, dict) or not metrics:
            complete = False
            continue
        for metric in metrics.values():
            met = metric.get('meets_limit') if isinstance(metric, dict) else None
            if met is False:
                goal = False
            if met is not True:
                complete = False
    if (goal is None and definition and complete and planned == list(rows)
            and selected and len(eligible) == len(selected)):
        from ..studies.comparison import grids_match
        if grids_match(selected, grids, definition, selection):
            goal = True
    return dict(assessment_version=1, scope='study', purpose='comparison', verification_depth='full',
                planned_points=planned, selected_points=list(selected),
                not_selected_points=[k for k in rows if k not in selected],
                missing_points=[k for k in planned if k not in rows or rows[k]['state'] == 'missing'],
                executed_points=matching('execution', 'completed'), committed_points=matching('transaction_integrity', 'committed'),
                numerically_accepted_points=matching('numerical', 'accepted'), numerically_rejected_points=rejected,
                evidence_complete_points=matching('evidence', 'complete'),
                incomplete_evidence_points=matching('evidence', 'incomplete', 'not_checked'),
                invalid_evidence_points=matching('evidence', 'invalid'),
                comparison_eligible_points=eligible, delivered_points=matching('delivery', 'complete'),
                signed_points=matching('physical_signoff', 'signed'), not_applicable_points=matching('numerical', 'not_applicable'),
                stale_points=[k for k, v in selected.items() if v.get('assessment', {}).get('validity') == 'stale'],
                failed_points=[k for k, v in selected.items() if v['state'] in ('failed', 'rolled_back')],
                blocked_points=[k for k, v in selected.items() if v['state'] == 'blocked'],
                undetermined_points=[k for k, v in selected.items()
                                     if v.get('assessment', {}).get('numerical', {}).get('state') in (None, 'undetermined', 'blocked')],
                research_goal_met=goal)
