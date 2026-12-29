"""Scope and claim semantics. These functions never authorize or execute work."""
from __future__ import annotations

import json
from typing import Literal

from ..tx.permissions import NON_EXECUTING_SCOPES, needs_task_report
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .facts import Depth, RunFacts, read_assessment_facts

Applicability = Literal['required', 'optional', 'not_applicable', 'undetermined']
EvidenceState = Literal['verified', 'missing', 'invalid', 'unchecked']
Finding = Literal['met', 'unmet', 'unknown', 'blocked']


def determine_requirements(spec: dict, scope: str) -> dict:
    """Assessment requirements, not a substitute for an operation's Grant."""
    if scope not in (*NON_EXECUTING_SCOPES, 'mesh', 'solve', 'full', 'deliver', 'external', 'regional_setup'):
        raise ValueError('unknown_assessment_scope')
    review = scope in ('solve', 'deliver', 'full')
    setup = scope == 'regional_setup' or (review and spec.get('execution') == 'regional_setup')
    solve = 'not_applicable'
    if review and not setup:
        if spec.get('solution') is not None or spec.get('execution') == 'regional_solve':
            solve = 'required'
        elif 'mesh' not in spec:
            solve = 'undetermined'
    mesh = scope == 'mesh' or ('mesh' in spec and (review or setup))
    report = 'not_applicable'
    if scope == 'deliver' or (review and not setup and needs_task_report(spec)):
        report = 'required'
    elif solve == 'required':
        report = 'optional'
    return dict(scope=scope, mesh='required' if mesh else 'not_applicable', solve=solve,
                execute_solve=solve == 'required' and scope != 'deliver',
                setup='required' if setup else 'not_applicable',
                report=report, figures=list(spec.get('figures') or ()) if review and not setup else [])


def check(requirement: str, finding: Finding, evidence: EvidenceState, *reasons: str,
          applicability: Applicability = 'required', refs=()) -> dict:
    return dict(requirement=requirement, applicability=applicability, finding=finding,
                evidence=evidence, reason_codes=list(reasons), evidence_refs=list(refs))


def assess_checks(checks: list[dict], *, claim='numerical_diagnosis') -> tuple[dict, dict]:
    """A verified counterexample refutes the requirement even if others lack data."""
    required = [c for c in checks if c['applicability'] in ('required', 'undetermined')]
    missing = [c['requirement'] for c in required if c['evidence'] == 'missing']
    invalid = [c['requirement'] for c in required if c['evidence'] == 'invalid']
    unchecked = [c['requirement'] for c in required if c['evidence'] == 'unchecked']
    blocked = [c['requirement'] for c in required if c['finding'] == 'blocked']
    unknown = any(c['applicability'] == 'undetermined' or c['finding'] == 'unknown' for c in required)
    if not required:
        coverage = 'not_applicable'
    elif invalid:
        coverage = 'invalid'
    elif len(unchecked) == len(required):
        coverage = 'not_checked'
    elif unchecked or missing or unknown or blocked:
        coverage = 'incomplete'
    else:
        coverage = 'complete'
    if any(c['finding'] == 'unmet' and c['evidence'] == 'verified' and c['applicability'] == 'required'
           for c in required):
        state = 'rejected'
    elif blocked:
        state = 'blocked'
    elif not required:
        state = 'not_applicable'
    elif coverage == 'complete':
        state = 'accepted'
    else:
        state = 'undetermined'
    return (dict(state=state, checks=checks, blocked=blocked),
            dict(state=coverage, claim=claim, missing=missing, invalid=invalid, unchecked=unchecked))


def execution_facts(facts, scope: str) -> tuple[dict, dict]:
    """Project job and Saga outcomes without reconciling a lease or replaying work."""
    inactive = scope in (*NON_EXECUTING_SCOPES, 'external')
    mesh = scope == 'mesh' or (scope == 'full' and 'mesh' in facts.spec and
                              determine_requirements(facts.spec, scope)['solve'] == 'not_applicable')
    job = {} if inactive or mesh else facts.job or {}
    rows = [] if inactive else [t for t in facts.transactions if not mesh or t['layer'] == 'mesh']
    outcomes = [dict(tx_id=t['tx_id'], layer=t['layer'], outcome=t['outcome']) for t in rows]
    latest = rows[-1] if rows else None
    pending = any(t['outcome'] == 'pending' for t in rows)
    unresolved = any(t['outcome'] in ('unknown-interrupted', 'rollback_unverified', 'unverified_resolution')
                     for t in rows)
    if unresolved:
        integrity = 'unresolved'
    elif pending:
        integrity = 'pending'
    elif not latest:
        integrity = 'not_applicable'
    elif any(t['outcome'].startswith('operator_') for t in rows):
        integrity = 'operator_resolved'
    else:
        integrity = latest['outcome']
    layer = 'mesh' if mesh else 'solve'
    terminal = next((t for t in reversed(rows) if t['layer'] == layer and t['outcome'] == 'committed'), None)
    if job and terminal and (terminal['idempotency_key'] != job['job_id']
                             or terminal['preview_sha256'] != job['preview_sha256']):
        terminal = None
    codes = []
    state = job.get('state', 'not_started')
    if job:
        if terminal and state != 'completed':
            state = 'indeterminate'
            codes.append('job_reconciliation_required')
        elif state == 'completed' and (not terminal or job.get('detail') != terminal['tx_id']):
            state = integrity = 'indeterminate'
            codes.append('job_transaction_mismatch')
        elif state == 'unknown-interrupted':
            state = 'indeterminate'
        elif state in ('resumable', 'interrupting'):
            state = 'stopped' if state == 'resumable' else 'running'
    elif integrity in ('unresolved', 'pending', 'operator_resolved'):
        state = 'blocked'
    elif integrity == 'rollback_verified':
        state = 'stopped'
    elif terminal:
        request = json.loads(terminal['request_json'])
        if mesh or request.get('patch') == {'solve_spec': True} or facts.spec.get('execution') == 'regional_setup':
            state = 'completed'
    if scope == 'external':
        codes.append('no_controlled_execution')
    return (dict(state=state, job_id=job.get('job_id'), job_state=job.get('state'), reason_codes=codes),
            dict(state=integrity, terminal_tx_id=terminal['tx_id'] if terminal else None, outcomes=outcomes))


def statistics_check(name, observation):
    saved = observation.get('recorded_verdict')
    reason = observation.get('reason') or 'statistics_window_unmet'
    if not saved:
        return check(name, 'unknown', 'missing', 'missing_statistics_record')
    if saved != observation['verdict'] or observation.get('record_mismatch'):
        return check(name, 'unknown', 'invalid', 'statistics_window_contradiction')
    short = {'insufficient_post_burn_in_samples': ('active_samples', 'required_samples'),
             'insufficient_post_burn_in_time_span': ('window_span_s', 'required_window_s')}
    if reason in short:
        actual, minimum = short[reason]
        return dict(check(name, 'unmet', 'verified', reason), observed=observation[actual], limit=observation[minimum])
    if reason == 'transient_drift_exceeds_tolerance':
        metrics = observation['metrics'].values()
        if not any(not m['ok'] and 'abs_drift' in m and 'tolerance' in m for m in metrics):
            return check(name, 'unknown', 'missing', 'missing_metric_in_window')
        return check(name, 'unmet', 'verified', reason)
    if observation['verdict'] == Verdict.FAIL.value:
        return check(name, 'unmet', 'verified', reason)
    return check(name, 'unknown', 'missing', 'statistics_unverified')


def _unverified(name, reason, *, missing=False):
    if reason.startswith(('Required path does not exist:', '[Errno 2]', '[WinError 2]')):
        return check(name, 'unknown', 'missing', 'missing_evidence_file')
    code = reason.partition(':')[0]
    if not code.isidentifier():
        code = 'missing_observation' if missing else 'invalid_observation'
    absent = missing or code.startswith(('missing_', 'no_committed_', 'incomplete_solution_artifacts',
                                         'latest_solve_has_no_verified_final', 'incomplete_reload'))
    return check(name, 'unknown', 'missing' if absent else 'invalid', code)


def _solve_checks(proof: dict, spec: dict) -> list[dict]:
    """Translate *replayed* observations, not a legacy overall verdict or stop label."""
    reason = proof.get('reason', '')
    balance = proof.get('balance', {})
    if not balance.get('source'):
        return [_unverified('terminal_solution', reason or 'no_committed_solve')]
    checks = []
    # Contradictory surface observations invalidate that balance, not just the window.
    if reason in ('surface_integral_mismatch', 'changed_solution') or 'stages' not in proof:
        return [_unverified('terminal_solution', reason or 'invalid_surface_evidence',
                            missing=proof.get('missing_observation'))]
    refs = [balance['source']['tx_id'], balance['source']['receipt_sha256']]
    for row in balance['matrix']:
        name = 'conservation.' + row['metric']
        if row['verdict'] == MECHANICAL_MAX_VERDICT.value:
            c = check(name, 'met', 'verified')
        elif row['verdict'] == Verdict.FAIL.value:
            c = check(name, 'unmet', 'verified', 'conservation_limit_exceeded')
        else:
            c = _unverified(name, row.get('reason') or 'missing_balance_evidence')
        checks.append(dict(c, observed=row.get('observed'), limit=row.get('tolerance')))
    if not checks and balance['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
        checks.append(_unverified('conservation', balance.get('reason') or 'missing_balance_evidence'))
    stages = proof['stages']
    for index, cfg in enumerate(spec['solution']['stages']):
        name = f'stage.{index + 1}'
        if index >= len(stages):
            checks.append(_unverified(name, reason or 'missing_stage', missing=True))
            continue
        stage = stages[index]
        convergence = stage['convergence']
        if 'statistics_observation' in proof and index == len(stages) - 1:
            if stage.get('unconverged_steps'):
                checks.append(check(name, 'unmet', 'verified', 'transient_inner_convergence_failed'))
            checks.append(statistics_check(name + '.statistics', proof['statistics_observation']))
        elif convergence == MECHANICAL_MAX_VERDICT.value:
            checks.append(check(name, 'met', 'verified', refs=refs))
            if cfg.get('transient_monitor'):
                checks.append(check(name + '.statistics', 'met', 'verified'))
        elif stage.get('verified_limit'):
            checks.append(check(name, 'unmet', 'verified', 'iteration_limit', refs=refs))
        elif stage.get('limiter') in ('missing_monitor', 'missing_batches'):
            checks.append(_unverified(name, stage['limiter']))
        elif reason in ('transient_inner_convergence_failed', 'transient_sample_imbalance'):
            checks.append(check(name, 'unmet', 'verified', reason))
        else:
            checks.append(_unverified(name, reason or 'missing_convergence_evidence',
                                      missing=proof.get('missing_observation')))
        if Verdict.FAIL.value in stage.get('step_balance_counts', {}):
            checks.append(check(name + '.balance', 'unmet', 'verified', 'transient_step_imbalance'))
        elif Verdict.UNKNOWN.value in stage.get('step_balance_counts', {}):
            checks.append(check(name + '.balance', 'unknown', 'missing', 'missing_transient_step_evidence'))
    if reason and all(s['convergence'] == MECHANICAL_MAX_VERDICT.value for s in stages):
        if reason == 'objective_stability_not_verified':
            if proof.get('missing_observation'):
                checks.append(check('study.objectives', 'unknown', 'missing', 'insufficient_checkpoints'))
            else:
                checks.append(check('study.objectives', 'unmet', 'verified', reason))
        elif not any(c['finding'] != 'met' for c in checks):
            checks.append(_unverified('solve_replay', reason))
    return checks


def _checks(facts: RunFacts, req, transaction, proof):
    if req['solve'] == req['mesh'] == 'not_applicable':
        return [], None
    if not facts.anchor['ok']:
        return [check('frozen_spec', 'blocked', 'invalid', facts.anchor['error_code'])], None
    if (facts.has_unresolved_transactions() or (facts.recovery or {}).get('halted')
            or transaction['state'] in ('unresolved', 'operator_resolved', 'indeterminate')):
        return [check('preconditions', 'blocked', 'unchecked', 'unresolved_or_halted')], None
    if req['solve'] == 'undetermined':
        return [check('solve', 'unknown', 'missing', 'missing_scope', applicability='undetermined')], None
    if facts.depth == 'summary':
        return [check(k, 'unknown', 'unchecked', 'full_replay_required')
                for k in ('mesh', 'solve') if req[k] == 'required'], None
    checks = []
    if req['mesh'] == 'required':
        from ..meshing.binding import audit_mesh_receipt
        mesh = audit_mesh_receipt(facts, facts.spec)
        if mesh['verdict'] == MECHANICAL_MAX_VERDICT.value:
            checks.append(check('mesh_quality', 'met', 'verified', refs=[mesh['tx_id']]))
        elif mesh['verdict'] == Verdict.FAIL.value:
            checks.append(check('mesh_quality', 'unmet', 'verified', 'mesh_quality_failed'))
        else:
            checks.append(_unverified('mesh_quality', mesh['reason'], missing=mesh['verdict'] == Verdict.UNKNOWN.value))
    if req['solve'] == 'required':
        if proof is None:
            from .solve_evidence import evidence_check
            proof = evidence_check(facts, facts.spec, include_figures=False)
        checks.extend(_solve_checks(proof, facts.spec))
    return checks, proof


def review_numerics(facts: RunFacts, req, *, proof=None):
    """Shared pre-publication assessment. Never read the report or its delivery Gate here."""
    execution, transaction = execution_facts(facts, req['scope'])
    checks, proof = _checks(facts, req, transaction, proof)
    numerical, evidence = assess_checks(checks, claim='mesh_quality' if req['scope'] == 'mesh' else 'numerical_diagnosis')
    if req['scope'] == 'external':
        evidence.update(state='incomplete', claim='controlled_solution', missing=['controlled_history'])
    if proof:
        numerical.update(legacy_verdict=proof['verdict'], stops=[s['stop'] for s in proof.get('stages', [])])
    return dict(execution=execution, transaction_integrity=transaction, numerical=numerical, evidence=evidence), proof


def assess_facts(facts: RunFacts, *, scope=None, purpose='diagnostic') -> dict:
    if scope is None:
        external = not facts.transactions and any(a['role'] == 'final_case' and a['producer'] != 'cfd_transaction'
                                                   for a in facts.artifacts)
        if external:
            scope = 'external'
        elif facts.task_scope == 'mesh' and not facts.job and not any(t['layer'] == 'solve' for t in facts.transactions):
            # A mesh-only instruction may intentionally stop before a frozen, future solve.
            scope = 'mesh'
        elif facts.spec.get('execution') == 'regional_setup':
            scope = 'regional_setup'
        else:
            scope = 'full'
    req = determine_requirements(facts.spec, scope)
    review, proof = review_numerics(facts, req)
    from .delivery import assess_delivery
    result = dict(assessment_version=1, run_id=facts.meta['run_id'], scope=scope, purpose=purpose,
                  verification_depth=facts.depth, basis=facts.basis(), requirements=req,
                  **review, delivery=assess_delivery(facts, req, proof))
    from .gates import apply_decisions
    apply_decisions(facts, result)
    changed = facts.changed_dependencies() if facts.depth == 'full' else set()
    if result['delivery']['state'] == 'not_requested':
        changed.difference_update(('report_content', 'delivery'))
    if changed:
        result.update(validity='stale', reason_codes=['basis_changed'])
        result['physical_signoff'].update(state='unverified', validity='stale', eligible=False,
                                          reason_codes=['basis_changed'])
        if 'numerical' in changed:
            result['numerical'].update(state='blocked', blocked=['basis_changed'])
            result['evidence'].update(state='invalid', invalid=['basis_changed'])
            changed.add('solve_integrity')
        if changed.intersection(('numerical', 'report_content', 'delivery')) and result['delivery']['state'] != 'not_requested':
            result['delivery'].update(state='stale', reason_codes=['basis_changed'])
            changed.add('delivery')
        for name, gate in result['gates'].items():
            if name in changed and gate['applicability'] == 'required':
                gate.update(finding='blocked', reason_codes=['basis_changed'])
    else:
        result['validity'] = ('unverified' if facts.depth == 'summary' else
                              'invalid' if result['evidence']['state'] == 'invalid' else 'current')
    return result


def assess_run(store, *, scope=None, purpose='diagnostic', depth: Depth = 'summary') -> dict:
    return assess_facts(read_assessment_facts(store, depth=depth, include_history=depth == 'full'),
                        scope=scope, purpose=purpose)
