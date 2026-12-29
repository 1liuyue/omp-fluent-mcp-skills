"""Steady Fluent observations and guarded solver operations."""
from __future__ import annotations

from contextlib import contextmanager

from omp_platform.tx.monitoring import MonitorIO
from .steady import run_stage, stage_result, surface_reports, verify_settings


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


def _restore_fluent_early_stop(session, suppressed: list[str], check_owner) -> None:
    """Try every affected equation, even if another setter fails."""
    if not suppressed:
        return
    eqs = session.settings.solution.monitor.residual.equations
    failure = None
    for name in suppressed:
        check_owner()
        try:
            eqs[name].check_convergence.set_state(True)
        except Exception as exc:
            if failure is None:
                failure = exc
    if failure is not None:
        raise RuntimeError('native_residual_restore_failed') from failure
    if not all(_residual_switches(session, suppressed).values()):
        raise ValueError('native_residual_restore_unverified')


def _suppress_fluent_early_stop(session, equation_names, control) -> list[str]:
    """Select only the checks that were enabled. Roll back even a setter that raises after writing."""
    before = _residual_switches(session, equation_names)
    if not before:
        raise ValueError('missing_monitored_equations')
    eqs = session.settings.solution.monitor.residual.equations
    changed = []
    try:
        for name, enabled in before.items():
            if enabled:
                control()
                changed.append(name)
                eqs[name].check_convergence.set_state(False)
        if any(_residual_switches(session, before).values()):
            raise ValueError('native_residual_suppression_unverified')
    except BaseException as primary:
        try:
            _restore_fluent_early_stop(session, changed, control.check_owner)
        except Exception as cleanup:
            # Preserve the hard stop or crash for Saga classification.
            raise primary from cleanup
        raise
    return changed


def monitored_stage(session, settings, index, control, methods, stages):
    @contextmanager
    def reports(extra, measurements):
        active = dict(settings, extra_reports=extra)
        with surface_reports(session, active, guard=control) as sample:
            def observe():
                fluxes = sample()
                if not measurements:
                    return fluxes, {}
                from .measurements import evaluate_measurements
                return fluxes, evaluate_measurements(session, measurements)
            yield observe

    def iterate(count, transcript):
        run_stage(session, {'iterations': count}, transcript, guard=control, collect=False)

    io = MonitorIO(
        suppress=lambda names: _suppress_fluent_early_stop(session, names, control),
        restore=lambda names: _restore_fluent_early_stop(session, names, control.check_owner),
        reports=reports, iterate=iterate, result=stage_result,
        verify=lambda phase, final: verify_settings(session, settings, methods, phase, final=final),
    )
    return control.monitor(index, settings, methods, stages, io)
