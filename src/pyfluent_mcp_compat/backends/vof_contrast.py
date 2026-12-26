"""Corroborate the SP0 implicit VOF control with an isolated, reversible A/B/A test."""
from __future__ import annotations

from ..vof_native import inspect_case
from .vof_controls import inspect_native_controls
from .vof_cutoff import OTHER_LIMITS, reported_limits
from .vof_initial import _require_order, _zero


def detailed_limit(session, path):
    """Collect only a fresh multiphase summary, not an auto-transcript or global summary."""
    if path.exists():
        raise ValueError('vof_summary_exists')
    report = session.settings.results.report.multiphase_summary
    if 'detailed' not in report.verbosity_option.allowed_values():
        raise ValueError('vof_summary_unavailable')
    session.transcript.start(file_name=str(path), write_to_stdout=False)
    try:
        report(verbosity_option='detailed')
    finally:
        session.transcript.stop()
    text = path.read_text(encoding='utf8', errors='replace')
    lines = [line.strip() for line in text.splitlines() if reported_limits(line)]
    if len(lines) != 1:
        raise ValueError('vof_summary_limit_count:' + str(len(lines)))
    return dict(value=reported_limits(lines[0])[0], line=lines[0])


def observe(session, spec, saved, path, target):
    controls = inspect_native_controls(session, spec)
    related = {key: session.rp_vars(key) for key in OTHER_LIMITS}
    candidate = controls['controls']['cutoff']
    report = detailed_limit(session, path)
    if (controls['model'] != 'vof' or controls['controls']['formulation']['observed'] != 'implicit'
            or controls['controls']['implicit_body_force']['state'] != 'match'
            or not saved['steady'] or saved['model'] != 'vof'
            or controls['controls'] != saved['controls']
            or any(type(x) not in (float, int) or not 0 <= x <= 1 for x in related.values())
            or saved['cutoff_context']['other_limits'] != related):
        raise ValueError('vof_control_state_conflict')
    if report['value'] != target or candidate.get('raw') != target:
        raise ValueError(f"vof_cutoff_disagreement:{target}:{candidate.get('raw')}:{report['value']}:{related}")
    order = _require_order(session, spec)['order']
    return dict(report=report, raw=candidate['raw'], other_limits=related, roles=order['roles'],
                case_sha256=saved['hashes']['case'])


def verify_cutoff(session, spec, root, params, origin, reload_original, guard):
    menu = session.tui.define.models.multiphase.volume_fraction_parameters
    if 'volume_fraction_cutoff' not in dir(menu):
        raise ValueError('vof_no_active_native_cutoff')
    _zero(session)
    baseline = params['baseline']
    rows = [observe(session, spec, origin, root / 'baseline.txt', baseline)]
    for name, target in zip(('contrast', 'restored'), params['writes'], strict=True):
        guard()
        menu.volume_fraction_cutoff(target)
        _zero(session)
        path = root / (name + '.cas.h5')
        guard()
        session.settings.file.write_case(file_name=str(path))
        saved = inspect_case(path, spec)
        rows.append(observe(session, spec, saved, root / (name + '.txt'), target))
        _zero(session)
    reload_original()
    rows.append(observe(session, spec, origin, root / 'reverted.txt', baseline))
    _zero(session)
    if (rows[0]['raw'] == rows[1]['raw'] or rows[2]['raw'] != baseline or rows[0] != rows[3]
            or any(r['other_limits'] != rows[0]['other_limits'] or r['roles'] != rows[0]['roles'] for r in rows)):
        raise ValueError('vof_cutoff_contrast_invalid')
    return dict(mapping_confirmed=True, scope='active_implicit_sp0_profile_only',
                route='define.models.multiphase.volume_fraction_parameters.volume_fraction_cutoff',
                rp_variable='vof/implicit-low-limit', samples=rows)
