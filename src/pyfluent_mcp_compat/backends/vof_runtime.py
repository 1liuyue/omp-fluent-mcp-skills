"""Read-only SP0 multiphase metadata, with no interactive command prompts."""
from __future__ import annotations

import re

from .vof_cutoff import reported_limits


def inspect_vof_runtime(session, directory):
    observed = {}

    def read(key, fn):
        try:
            observed[key] = fn()
        except Exception as exc:
            observed.setdefault('unavailable', {})[key] = type(exc).__name__

    sol = session.settings.solution
    report = session.settings.results.report
    read('defaults', lambda: sorted(sol.initialization.defaults.get_object_names()))
    read('local_turbulence', lambda: session.rp_vars('mp/turb/local-init?'))
    read('viscosity_limit', lambda: session.rp_vars('turb-viscosity/max-limit'))
    read('phasic_integrals', lambda: report.phasic_integrals_enabled.get_state())
    read('volume_fraction_menu', lambda: [k for k in dir(
        session.tui.define.models.multiphase.volume_fraction_parameters) if not k.startswith('_')])
    read('summary_options', lambda: report.multiphase_summary.verbosity_option.allowed_values())
    read('summary_default', lambda: report.multiphase_summary.verbosity_option.get_state())
    options = observed.get('summary_options') or []
    option = next((k for k in options if str(k).lower() in {'all', 'detailed', 'verbose', 'high', 'full'}), None)
    if not option:
        option = next(iter(options), None)
    output = directory / 'multiphase-summary.txt'
    if option and not output.exists():
        session.transcript.start(file_name=str(output), write_to_stdout=False)
        try:
            read('summary_done', lambda: report.multiphase_summary(verbosity_option=option) is not False)
        finally:
            session.transcript.stop()
        if output.is_file():
            lines = output.read_text(encoding='utf-8', errors='replace').splitlines()
            observed['reported_limits'] = reported_limits('\n'.join(lines))
            observed['cutoff_lines'] = [line[:145] for line in lines if re.search(
                r'cut[ -]?off|low[ -]?limit|volume fraction formulation', line, re.I) and not re.search(
                    r'[\\/]|password|server.info|credential|token', line, re.I)][:12]
    return observed
