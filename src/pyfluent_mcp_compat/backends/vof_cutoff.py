"""Correlate independent VOF control evidence without changing a solver setting."""
from __future__ import annotations

import math
import re

from .vof_binding import _active, _read
from .vof_controls import _decode


OTHER_LIMITS = ('vof/explicit-low-limit', 'mp/implicit-vof-low-limit', 'mp/eulerian-implicit-vof-low-limit')
_REPORT_LIMIT = re.compile(
    r'\s*(?:-\s+)?(?:implicit[ -]+)?(?:vof|volume[ -]+fraction)[ -]+cut[ -]?off(?:[ -]+(?:value|limit))?'
    r'(?:\s*[:=]\s*|\s+)([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*', re.I)


def _limit(value):
    return value if type(value) in (int, float) and 0 <= value <= 1 else None


def alternative_limits(get):
    return {key: value for key in OTHER_LIMITS if (value := _limit(get(key))) is not None}


def reported_limits(text):
    """Only an exact standalone label is usable. Filtering/velocity/phase-equation limits are excluded."""
    return [float(m[1]) for line in text.splitlines() if (m := _REPORT_LIMIT.fullmatch(line))]


def compare_cutoff(controls, limits, *, setting=None, report=()):
    candidate = controls['cutoff'].get('observed')
    result = dict(state='unconfirmed', same_as_candidate=[], other_limits=limits,
                  independent={}, mapping_confirmed=False)
    if controls['formulation']['state'] != 'match' or candidate is None:
        return result
    def same(a, b):
        return math.isclose(a, b, rel_tol=1.e-7, abs_tol=0.)
    result['same_as_candidate'] = [k for k, v in limits.items() if same(candidate, v)]
    if setting is not None:
        if _decode('cutoff', setting) is None:
            return dict(result, state='invalid_setting')
        result['independent']['settings'] = setting
    if len(report) > 1:
        return dict(result, state='ambiguous_summary')
    if report:
        if _decode('cutoff', report[0]) is None:
            return dict(result, state='invalid_summary')
        result['independent']['report'] = report[0]
    if not result['independent']:
        result['state'] = 'ambiguous_defaults' if result['same_as_candidate'] else 'candidate_only'
    elif not all(same(v, candidate) for v in result['independent'].values()):
        result['state'] = 'conflict'
    else:
        # Even a distinct value can be incidental. A single operating point cannot prove the mapping.
        result['state'] = 'value_corroborated'
    return result


def inspect_cutoff(session, controls, directory):
    """Use the server's active leaf if available and a disposable native report, never an interactive TUI."""
    limits = alternative_limits(lambda key: _read(lambda: session.rp_vars(key)))
    mp = session.settings.setup.models.multiphase
    # A newer server can expose additional keys that the generated client class does not know.
    raw = _read(lambda: mp.flproxy.get_var(mp.path))
    raw_keys = sorted(raw) if isinstance(raw, dict) else []
    setting = _read(lambda: raw['vof-parameters']['vof-cutoff'])
    if setting is None:
        leaf = _read(lambda: mp.vof_parameters.vof_cutoff)
        setting = _read(lambda: leaf.get_state() if _active(leaf) else None)
    path = directory / 'summary.txt'
    _read(lambda: session.settings.results.report.summary(write_to_file=True, file_name=str(path)))
    text = path.read_text(encoding='utf8', errors='replace') if path.is_file() else ''
    result = compare_cutoff(controls, limits, setting=setting, report=reported_limits(text))
    result['multiphase_server_keys'] = raw_keys
    result['summary_observed'] = bool(text.strip())
    return result
