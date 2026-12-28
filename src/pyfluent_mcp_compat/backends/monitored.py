"""Measured steady batches, segmented only by the approved Worker plan."""
from __future__ import annotations

from contextlib import ExitStack
from statistics import fmean
import time

from omp_platform.jobs.convergence import Convergence
from omp_platform.memory.history import summary_receipt
from omp_platform.memory.incidents import frozen_step, incident_advice, recall_diagnosis
from omp_platform.post.study_metrics import native_window
from omp_platform.recovery import RecoveryStateMachine
from omp_platform.store import sha256_file, utc_now
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from .steady import run_stage, stage_result, surface_reports, verify_settings


def _adjust(backend, guard, score, policy, *, stage_index=None, symptom='stagnation', equation_residuals=None):
    guard()
    store = guard.store
    active = store.get_active_grant()
    if not active or active['grant_id'] != guard.grant['grant_id'] or 'recover' not in active['allow_actions']:
        raise ValueError('Missing recovery permission')
    machine = RecoveryStateMachine.from_dict(store.get_recovery_state())
    if machine.attempts >= len(policy['recovery']):
        machine.halted, machine.halt_reason = True, 'attempt_budget_exhausted'
        store.save_recovery_state(machine.to_dict())
        raise ValueError(machine.halt_reason)
    changes = policy['recovery'][machine.attempts]
    if stage_index is not None and frozen_step(store, stage_index, machine.attempts) != changes:
        raise ValueError('recovery_policy_mismatch')
    request = dict(symptom=symptom, current_residual=score, proposed_changes=changes)
    plan = compile_transaction_plan(store.verify_spec_snapshot_integrity()['spec'], {'recovery': request})
    key = next(iter(changes))
    if backend.readback([key])[key] == changes[key]:
        raise ValueError('Recovery must change the selected control')
    ref = guard.journal.before if guard.journal else backend.checkpoint(f'{guard.tx_id}-adjust-{machine.attempts}')
    decision = machine.evaluate(
        **request,
        equation_residuals=equation_residuals,
        checkpoint_ref=ref,
        has_valid_checkpoint=bool(ref),
    )
    store.save_recovery_state(machine.to_dict())
    if decision.action != 'apply_single_variable_recovery':
        raise ValueError(decision.reason)
    guard()
    backend.apply_plan(plan)
    if backend.readback([key]) != changes:
        raise ValueError('Recovery readback mismatch')
    return ref


def _sample(guard, policy, collect):
    """Repeat only a read of the same solver step, never the iteration RPC."""
    retries = policy.get('resample_attempts', 2)
    for attempt in range(retries+2):
        guard()
        try:
            return collect(), attempt
        except (TimeoutError, LookupError, ValueError) as exc:
            reason = str(exc)
            if not isinstance(exc, TimeoutError) and reason not in {
                    'missing_surface_sample', 'Missing residual history', 'missing_or_stale_residuals',
                    'Incomplete iteration history without verified convergence'}:
                raise
            if attempt > retries:
                raise ValueError('sample_missing_after_resume') from exc
            if attempt == retries:
                guard.pause_for_sample(reason or 'sample_timeout')
            else:
                time.sleep(.1)


def _residual_switches(session, names):
    """Read the live solver flags, distinguishing a disabled check from a disabled monitor."""
    equations = session.settings.solution.monitor.residual.equations
    flags = {}
    for name in names:
        eq = equations[name]
        if eq.monitor.get_state() is not True:
            raise ValueError('unmonitored_equation:' + name)
        flag = eq.check_convergence.get_state()
        if type(flag) is not bool:
            raise ValueError('unknown_residual_check:' + name)
        flags[name] = flag
    return flags


def _restore_fluent_early_stop(session, suppressed: list[str]) -> None:
    """Try every affected equation, even if another setter fails."""
    if not suppressed:
        return
    eqs = session.settings.solution.monitor.residual.equations
    failure = None
    for name in suppressed:
        try:
            eqs[name].check_convergence.set_state(True)
        except Exception as exc:
            if failure is None:
                failure = exc
    if failure is not None:
        raise RuntimeError('native_residual_restore_failed') from failure
    if not all(_residual_switches(session, suppressed).values()):
        raise ValueError('native_residual_restore_unverified')


def _restore_on_error(primary, restore, *args):
    # The transaction manager classifies the original exception for hard stops and crashes.
    try:
        restore(*args)
    except Exception as cleanup:
        raise primary from cleanup


def _suppress_fluent_early_stop(session, equation_names) -> list[str]:
    """Select only the checks that were enabled. Roll back even a setter that raises after writing."""
    before = _residual_switches(session, equation_names)
    if not before:
        raise ValueError('missing_monitored_equations')
    eqs = session.settings.solution.monitor.residual.equations
    changed = []
    try:
        for name, enabled in before.items():
            if enabled:
                changed.append(name)
                eqs[name].check_convergence.set_state(False)
        if any(_residual_switches(session, before).values()):
            raise ValueError('native_residual_suppression_unverified')
    except BaseException as exc:
        _restore_on_error(exc, _restore_fluent_early_stop, session, changed)
        raise
    return changed


def monitored_stage(backend, session, params, settings, index, guard, methods, stages):
    with ExitStack() as reports:
        return _batches(backend, session, params, settings, index, guard, methods, stages, reports)


def checkpoint_reason(row, pending, policy, point):
    if row['decision'] != 'continue':
        return row['decision']
    if not row['remaining']:
        return 'iteration_limit'
    if row['pathology'] or row['resamples']:
        return 'anomaly'
    if point and ((row['residual_ratio'] <= 1 and not row['native_window']['unstable']) or
                  row['remaining'] <= (point['iteration_window']-1)*policy['batch_iterations']):
        return 'candidate'
    if pending >= policy['segment_batches']:
        return 'periodic'
    return None


def _batches(backend, session, params, settings, index, guard, methods, stages, reports):
    if params.get('time_step_s') is not None or params.get('num_time_steps') is not None:
        raise ValueError('transient_steady_monitor_unsupported')
    controller = Convergence.for_settings(params['monitor'], settings)
    policy = controller.policy
    store, journal = guard.store, guard.journal
    guard()
    spec = store.verify_spec_snapshot_integrity()['spec']
    gated = ('iteration_window' in spec.get('study_point', {}) and index==len(spec['solution']['stages'])-1)
    if gated and not journal:
        raise ValueError('study_requires_segmented_worker')
    point = spec['study_point'] if gated else None
    if point:
        extra = set(map(tuple, settings.get('extra_reports', ())))
        for obj in point['objectives'].values():
            if obj['metric'] == 'pressure_drop' and obj['weighting'] == 'mass':
                extra.update((settings['roles'][r], 'pressure_pa') for r in (obj['role'], obj['reference']))
        settings = dict(settings, extra_reports=sorted(extra))
    sample = None
    history = []
    reset = False
    if journal:
        if journal.resume:
            history = journal.resume['batches']
            reset = bool(history)
            journal.resume = None
        checkpoint = journal.before
    else:
        checkpoint = backend.checkpoint(f'{guard.tx_id}-stage-{index}')
    left = history[-1]['remaining'] if history else params['iterations']
    trial = None
    episode = None
    segment_start = len(history)
    suppressed: list[str] | None = None
    audit = methods.setdefault('steady_residual_switches', [])

    def restore_early_stop():
        nonlocal suppressed
        if suppressed is not None:
            _restore_fluent_early_stop(session, suppressed)
            audit.append(dict(stage=index, after_batch=len(history), action='restore',
                              check_convergence={name: True for name in suppressed}))
            suppressed = None

    def verify_end():
        if not left or history[-1]['decision']=='converged':
            restore_early_stop()
            verify_settings(session, settings, methods, f'stage_{index}_end', final=index==len(spec['solution']['stages'])-1)

    try:
        while left and (not history or history[-1]['decision'] != 'converged'):
            guard()
            if journal and not journal.tx_id:
                journal.begin({'iterate_stage':index, 'remaining':left, 'first_batch':len(history)+1})
                checkpoint = journal.before
            if suppressed is None:
                suppressed = _suppress_fluent_early_stop(session, policy['residual_limits'])
                audit.append(dict(stage=index, after_batch=len(history), action='suppress',
                                  check_convergence={name: False for name in policy['residual_limits']}))
            directory = store.run_dir / 'solve' / guard.tx_id
            directory.mkdir(exist_ok=True)
            count = min(left, policy['batch_iterations'])
            transcript = directory / f'stage-{index}-{len(history)}.trn'
            if sample is None:
                sample = reports.enter_context(surface_reports(session, settings))
            start = time.monotonic()
            run_stage(session, {**params, 'iterations':count}, transcript, collect=False)

            def collect():
                sampled = time.monotonic()
                measured = stage_result(transcript, count)
                if history and history[-1]['last']['iter'] != measured['initial_iteration']:
                    raise ValueError('non_contiguous_batch')
                if set(measured['last']['values']) != set(policy['residual_limits']):
                    raise ValueError('missing_or_stale_residuals')
                fluxes = sample()
                names = {v['measurement'] for v in policy.get('observables', {}).values() if 'measurement' in v}
                if names:
                    from .measurements import evaluate_measurements
                    measured['measurements'] = evaluate_measurements(
                        session, {k: settings['measurements'][k] for k in sorted(names)})
                age = time.monotonic()-sampled
                result = controller.sample(measured['last']['values'], fluxes, age, iteration=measured['last']['iter'],
                                           measurements=measured.get('measurements'))
                return dict(measured, **result, age_s=age, fluxes=fluxes)

            row, retries = _sample(guard, policy, collect)
            row['batch_elapsed_s'] = time.monotonic() - start
            left -= row['completed']
            row.update(stage=index, batch=len(history)+1, remaining=left, resamples=retries, window_reset=reset,
                       utc=utc_now(), checkpoint=checkpoint, tx_id=guard.tx_id,
                       transcript=transcript.relative_to(store.run_dir).as_posix(), sha256=sha256_file(transcript))
            reset = False
            episode = recall_diagnosis(store, row['diagnosis'], episode, in_worker=True)
            if episode:
                row['diagnostic_memory'] = episode
            if trial:
                trial['ratios'].append(row['residual_ratio'])
                if len(trial['ratios']) == policy['window'] or not left:
                    row['trial_ratio_before'] = trial['before']
                    row['trial_ratio_after'] = fmean(trial['ratios'])
                    if len(trial['ratios']) < policy['window'] or row['trial_ratio_after'] >= trial['before']:
                        row['decision'] = 'recovery_not_improved'
                        guard.publish(row)
                        guard()
                        machine = RecoveryStateMachine.from_dict(store.get_recovery_state())
                        machine.halted, machine.halt_reason = True, 'residual_worsening'
                        store.save_recovery_state(machine.to_dict())
                        if journal:
                            journal.before = trial['ref']
                        elif not backend.rollback(trial['ref']).get('verified'):
                            raise SystemError('Recovery checkpoint rollback unverified')
                        raise ValueError(machine.halt_reason)
                    trial = None
            history.append(row)
            if gated:
                row['native_window'] = native_window(history, spec)
                if row['decision']=='converged' and row['native_window']['unstable']:
                    row['decision'] = 'continue'
                    row['reasons'] = ['unstable_study_monitors']
            if not left and row['decision'] != 'converged':
                row['reasons'].append('iteration_limit')
            recover = row['decision'] == 'recover' and left > 0
            reason = checkpoint_reason(row, len(history)-segment_start, policy, point)
            if not trial and reason:
                reports.close()
                sample = None
            # A checkpoint is also a restart input. Persist the normal flags, including at periodic saves.
            if (journal and not trial and reason) or recover:
                restore_early_stop()
            if not journal and not trial:
                verify_end()
            if journal and not trial and reason:
                row['checkpoint_reason'] = reason
                journal.commit(dict(stage=index, methods=methods, stages=stages, batches=history[segment_start:],
                                    last_iteration=row['last']['iter']), restartable=not recover,
                               objective_history=history if gated and not recover else None, verify_end=verify_end)
                segment_start = len(history)
            guard.publish(row)
            if recover:
                if left < policy['window'] * policy['batch_iterations']:
                    raise ValueError('insufficient_recovery_trial_budget')
                if journal:
                    journal.begin({'recovery_stage':index, 'before':row['current_ratio']})
                hints = episode or summary_receipt(incident_advice(store, 'stagnation', in_worker=True))
                diag_signals = (row.get('diagnosis') or {}).get('signals') or []
                symptom_name = 'oscillation' if 'oscillation' in diag_signals else 'stagnation'
                eq_res = (row.get('last') or {}).get('values') or None
                checkpoint = _adjust(
                    backend,
                    guard,
                    row['current_ratio'],
                    policy,
                    stage_index=index,
                    symptom=symptom_name,
                    equation_residuals=eq_res,
                )
                changes = policy['recovery'][store.get_recovery_state()['attempts']-1]
                methods.setdefault('recoveries', []).append(dict(change=changes, stage=index, batch=len(history),
                                                                  checkpoint=checkpoint, tx_id=guard.tx_id,
                                                                  memory=hints))
                restore_early_stop()
                verify_settings(session, settings, methods, f'stage_{index}_recovery')
                if journal:
                    journal.commit(dict(stage=index, methods=methods, stages=stages, batches=[],
                                        last_iteration=row['last']['iter']), restartable=False)
                trial = dict(before=row['current_ratio'], ref=checkpoint, ratios=[])
                controller = Convergence(policy, settings)
                episode = None
    except BaseException as exc:
        _restore_on_error(exc, restore_early_stop)
        raise
    else:
        restore_early_stop()
    return {'completed':params['iterations']-left, 'initial_iteration':history[0]['initial_iteration'],
            'last':history[-1]['last'], 'batches':history,
            'stop':'converged' if history[-1]['decision']=='converged' else 'iteration_limit',
            'pathology':[r['pathology'] for r in history if r['pathology']]}
