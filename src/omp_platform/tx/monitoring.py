"""Measured steady stages: the platform owns policy, accounting and compensation."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean
import time

from ..jobs.convergence import Convergence
from ..memory.history import summary_receipt
from ..memory.incidents import frozen_step, incident_advice, recall_diagnosis
from ..post.study_metrics import native_window
from ..recovery import RecoveryStateMachine
from ..store import sha256_file, utc_now
from .case_spec_ir import compile_transaction_plan, is_finite_number
from .execution import confirmed_rollback


@dataclass(frozen=True, slots=True, kw_only=True)
class MonitorIO:
    """Only live solver operations. A sample can be repeated without an iteration."""
    suppress: Callable[[tuple[str, ...]], list[str]]
    restore: Callable[[list[str]], None]
    reports: Callable[[list, dict], AbstractContextManager[Callable[[], tuple[dict, dict]]]]
    iterate: Callable[[int, Path], None]
    result: Callable[[Path, int], dict]
    verify: Callable[[str, bool], None]


def _adjustment_matches(backend, changes):
    observed = backend.readback(list(changes))
    return observed == changes and all(is_finite_number(value) for value in observed.values())


def _adjust(backend, guard, score, policy, *, stage_index, journal=None, symptom='stagnation', equation_residuals=None):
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
    if frozen_step(store, stage_index, machine.attempts) != changes:
        raise ValueError('recovery_policy_mismatch')
    request = dict(symptom=symptom, current_residual=score, proposed_changes=changes)
    plan = compile_transaction_plan(store.verify_spec_snapshot_integrity()['spec'], {'recovery': request})
    key = next(iter(changes))
    baseline = backend.readback([key]).get(key)
    if not is_finite_number(baseline) or not 0 < baseline <= 1:
        raise ValueError('Missing or invalid relaxation baseline')
    if baseline == changes[key]:
        raise ValueError('Recovery must change the selected control')
    if journal:
        ref = journal.recovery_checkpoint(stage_index)
    else:
        guard()
        ref = backend.checkpoint(f'{guard.tx_id}-adjust-{machine.attempts}')
    # A slow checkpoint can outlive the lease. Do not consume an attempt on its return.
    guard()
    decision = machine.evaluate(**request, equation_residuals=equation_residuals, checkpoint_ref=ref,
                                has_valid_checkpoint=isinstance(ref, str) and bool(ref.strip()))
    store.save_recovery_state(machine.to_dict())
    if decision.action != 'apply_single_variable_recovery':
        raise ValueError(decision.reason)
    store.record_recovery_attempt(guard.tx_id, machine.attempts)
    guard()
    backend.apply_plan(plan, lambda: guard())
    if not _adjustment_matches(backend, changes):
        raise ValueError('Recovery readback mismatch')
    return ref


def _sample(guard, policy, collect):
    """Repeat only a read of the same solver step, never the iteration RPC."""
    retries = policy.get('resample_attempts', 2)
    for attempt in range(retries + 2):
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


def _report_fields(setup, policy, point):
    extra = set(map(tuple, setup.get('extra_reports', ())))
    if point:
        for obj in point['objectives'].values():
            if obj['metric'] == 'pressure_drop' and obj['weighting'] == 'mass':
                extra.update((setup['roles'][r], 'pressure_pa') for r in (obj['role'], obj['reference']))
    names = {v['measurement'] for v in policy.get('observables', {}).values() if 'measurement' in v}
    return sorted(extra), {name: setup['measurements'][name] for name in sorted(names)}


def _observe(io, sample, controller, transcript, count, history):
    sampled = time.monotonic()
    measured = io.result(transcript, count)
    if history and history[-1]['last']['iter'] != measured['initial_iteration']:
        raise ValueError('non_contiguous_batch')
    last = measured['last']
    if last['values'].keys() != controller.policy['residual_limits'].keys():
        raise ValueError('missing_or_stale_residuals')
    fluxes, measurements = sample()
    if measurements:
        measured['measurements'] = measurements
    age = time.monotonic() - sampled
    result = controller.sample(last['values'], fluxes, age, iteration=last['iter'], measurements=measurements)
    return dict(measured, **result, age_s=age, fluxes=fluxes)


def _recovery_sample(recovered, trial, row, window, guard, journal, backend, cleanup):
    # A write readback alone cannot establish one control regime across the trial
    # and the remaining samples used for convergence.
    guard()
    if not _adjustment_matches(backend, recovered):
        reason = row['decision'] = 'recovery_control_drift'
    elif not trial:
        return None
    else:
        trial['ratios'].append(row['residual_ratio'])
        if len(trial['ratios']) < window and row['remaining']:
            return trial
        row['trial_ratio_before'] = trial['before']
        row['trial_ratio_after'] = fmean(trial['ratios'])
        if len(trial['ratios']) == window and row['trial_ratio_after'] < trial['before']:
            return None
        reason = 'residual_worsening'
        row['decision'] = 'recovery_not_improved'
    guard.publish(row)
    guard()
    machine = RecoveryStateMachine.from_dict(guard.store.get_recovery_state())
    machine.halted, machine.halt_reason = True, reason
    guard.store.save_recovery_state(machine.to_dict())
    if not trial:
        # Later segments compensate to their own last verified checkpoint.
        raise ValueError(reason)
    # The segment Saga compensates to the checkpoint *before* the adjustment.
    if journal:
        journal.before = trial['ref']
    else:
        # Never delete reports or change residual flags on the restored case.
        cleanup()
        guard.check_owner()
        restored = backend.rollback(trial['ref'], check=lambda: guard.check_owner())
        if not confirmed_rollback(trial['ref'], restored):
            raise SystemError('Recovery checkpoint rollback unverified')
    raise ValueError(machine.halt_reason)


def run_monitor(plan, backend, guard, journal, index, settings, methods, stages, io: MonitorIO) -> dict:
    schedule = plan.spec_ir.execution['stages']
    if type(index) is not int or index != len(stages) or not 0 <= index < len(schedule):
        raise ValueError('invalid_monitor_stage')
    params = schedule[index]
    if params.get('time_step_s') is not None or params.get('num_time_steps') is not None:
        raise ValueError('transient_steady_monitor_unsupported')
    # Live names are observations, not an alternative source of tolerances or policy.
    setup = next(op.params for op in plan.ops if op.op_type in ("configure_flow", "verify_setup")
                 and op.params["stage_index"] == index)
    if 'regional' in setup:
        live = settings['regional']
        setup['regional'].update({k: live[k] for k in ('interface_walls', 'continuity_signs') if k in live})
    controller = Convergence.for_settings(params['monitor'], setup)
    policy = controller.policy
    equations = tuple(policy['residual_limits'])
    guard()
    store = guard.store
    spec = store.verify_spec_snapshot_integrity()['spec']
    final = index == len(schedule) - 1
    point = spec.get('study_point') if final and 'iteration_window' in spec.get('study_point', {}) else None
    if point and not journal:
        raise ValueError('study_requires_segmented_worker')
    extra, measurements = _report_fields(setup, policy, point)
    history = []
    if journal:
        if journal.resume:
            history = journal.resume['batches']
            journal.resume = None
        checkpoint = journal.before
    else:
        guard()
        checkpoint = backend.checkpoint(f'{guard.tx_id}-stage-{index}')
    left = history[-1]['remaining'] if history else params['iterations']
    reset = bool(history)
    segment_start = len(history)
    trial = episode = sample = suppressed = None
    recovered = {}
    for step in methods.get('recoveries', ()):
        recovered.update(step['change'])
    reports = ExitStack()
    audit = methods.setdefault('steady_residual_switches', [])

    def restore_early_stop():
        nonlocal suppressed
        if suppressed is not None:
            changed, suppressed = suppressed, None
            io.restore(changed)
            audit.append(dict(stage=index, after_batch=len(history), action='restore',
                              check_convergence=dict.fromkeys(changed, True)))

    def cleanup():
        try:
            reports.close()
        finally:
            restore_early_stop()

    def verify_end():
        if not left or history[-1]['decision'] == 'converged':
            restore_early_stop()
            io.verify(f'stage_{index}_end', final)

    try:
        while left and (not history or history[-1]['decision'] != 'converged'):
            guard()
            if journal and not journal.tx_id:
                journal.begin({'iterate_stage': index, 'remaining': left, 'first_batch': len(history)+1})
                checkpoint = journal.before
            if suppressed is None:
                suppressed = io.suppress(equations)
                audit.append(dict(stage=index, after_batch=len(history), action='suppress',
                                  check_convergence=dict.fromkeys(equations, False)))
            directory = store.run_dir / 'solve' / guard.tx_id
            directory.mkdir(exist_ok=True)
            count = min(left, policy['batch_iterations'])
            transcript = directory / f'stage-{index}-{len(history)}.trn'
            if sample is None:
                guard()
                sample = reports.enter_context(io.reports(extra, measurements))
            guard()
            start = time.monotonic()
            io.iterate(count, transcript)
            row, retries = _sample(guard, policy, lambda: _observe(io, sample, controller, transcript, count, history))
            row['batch_elapsed_s'] = time.monotonic() - start
            left -= row['completed']
            row.update(stage=index, batch=len(history)+1, remaining=left, resamples=retries, window_reset=reset,
                       utc=utc_now(), checkpoint=checkpoint, tx_id=guard.tx_id,
                       transcript=transcript.relative_to(store.run_dir).as_posix(), sha256=sha256_file(transcript))
            reset = False
            episode = recall_diagnosis(store, row['diagnosis'], episode, in_worker=True)
            if episode:
                row['diagnostic_memory'] = episode
            if recovered:
                trial = _recovery_sample(recovered, trial, row, policy['window'], guard, journal, backend, cleanup)
            history.append(row)
            if point:
                row['native_window'] = native_window(history, spec)
                if row['decision'] == 'converged' and row['native_window']['unstable']:
                    row['decision'] = 'continue'
                    row['reasons'] = ['unstable_study_monitors']
            if not left and row['decision'] != 'converged':
                row['reasons'].append('iteration_limit')
            recover = row['decision'] == 'recover' and left > 0
            reason = checkpoint_reason(row, len(history)-segment_start, policy, point)
            if not trial and reason:
                reports.close()
                sample = None
            # A restart input must contain the original checks and no ephemeral reports.
            if (journal and not trial and reason) or recover:
                restore_early_stop()
            if not journal and not trial:
                verify_end()
            if journal and not trial and reason:
                row['checkpoint_reason'] = reason
                journal.commit(dict(stage=index, methods=methods, stages=stages, batches=history[segment_start:],
                                    last_iteration=row['last']['iter']), restartable=not recover,
                               objective_history=history if point and not recover else None, verify_end=verify_end)
                segment_start = len(history)
            guard.publish(row)
            if recover:
                if left < policy['window'] * policy['batch_iterations']:
                    raise ValueError('insufficient_recovery_trial_budget')
                if journal:
                    journal.begin({'recovery_stage': index, 'before': row['current_ratio']})
                hints = episode or summary_receipt(incident_advice(store, 'stagnation', in_worker=True))
                symptom = 'oscillation' if 'oscillation' in row['diagnosis']['signals'] else 'stagnation'
                checkpoint = _adjust(backend, guard, row['current_ratio'], policy, stage_index=index, journal=journal,
                                     symptom=symptom, equation_residuals=row['last']['values'])
                changes = policy['recovery'][store.get_recovery_state()['attempts']-1]
                methods.setdefault('recoveries', []).append(dict(change=changes, stage=index, batch=len(history),
                                                                  checkpoint=checkpoint, tx_id=guard.tx_id, memory=hints))
                io.verify(f'stage_{index}_recovery', False)
                if journal:
                    journal.commit(dict(stage=index, methods=methods, stages=stages, batches=[],
                                        last_iteration=row['last']['iter']), restartable=False)
                recovered.update(changes)
                trial = dict(before=row['current_ratio'], ref=checkpoint, ratios=[])
                controller = Convergence.for_settings(params['monitor'], setup)
                reset = True
                episode = None
    except BaseException as primary:
        try:
            cleanup()
        except Exception as failure:
            raise primary from failure
        raise
    return {'completed': params['iterations']-left, 'initial_iteration': history[0]['initial_iteration'],
            'last': history[-1]['last'], 'batches': history,
            'stop': 'converged' if history[-1]['decision'] == 'converged' else 'iteration_limit',
            'pathology': [r['pathology'] for r in history if r['pathology']]}
