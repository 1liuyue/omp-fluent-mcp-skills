"""Standalone read-only diagnostic of saved Fluent VOF controls against a frozen Run."""
from __future__ import annotations

import math
from pathlib import Path
import re

import h5py
import numpy as np

from omp_platform.post.cff_pair import _scalar, validate_pair_header
from omp_platform.post.vof_readback import _phase_field
from omp_platform.project.manager import verify_live_project
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from .backends.vof_controls import ROUTES, compare_controls


def _selected(rows, keys):
    """Only accept unique top-level properties. Similar nested names have different meanings."""
    result = {}
    if not isinstance(rows, (tuple, list)):
        raise ValueError('invalid_fluent_properties')
    for item in rows:
        if not isinstance(item, (tuple, list)) or not item or not isinstance(item[0], str):
            continue
        key = str(item[0])
        if key in keys:
            if len(item) != 2 or key in result:
                raise ValueError('ambiguous_fluent_property:' + key)
            result[key] = item[1]
    return result


def _domains(rows):
    phases = {}
    ids = set()
    for row in rows:
        if not isinstance(row, (tuple, list)) or not row:
            raise ValueError('invalid_fluent_domain')
        head = row[0]
        if not isinstance(head, (tuple, list)) or len(head) != 3 or head[1] != 'phase-domain':
            continue
        number, _, name = head
        if (type(number) is not int or number < 1 or number in ids or not isinstance(name, str)
                or not name or name in phases):
            raise ValueError('ambiguous_phase_domain')
        ids.add(number)
        material = _selected(row[1:], {'material'}).get('material')
        phases[str(name)] = dict(domain_id=number, material=material if isinstance(material, str) else None)
    return phases


def compare_case_properties(rows, spec):
    """The top-level sg-mphase? can be false even when case-config identifies VOF."""
    keys = {key for _, key in ROUTES.values()} | {'case-config', 'domains', 'rp-unsteady?'}
    alternatives = ('vof/explicit-low-limit', 'mp/implicit-vof-low-limit')
    rp = _selected(rows, keys.union(alternatives))
    mode = _selected(rp.get('case-config', []), {'sg-mphase?'}).get('sg-mphase?')
    model = 'off' if mode is False else str(mode) if isinstance(mode, str) else None
    result = compare_controls(spec['vof'], model, rp)
    # Saved defaults can be identical. Show the ambiguity without using these values as a fallback.
    other_limits = {k: rp[k] for k in alternatives if type(rp.get(k)) in (int, float) and math.isfinite(rp[k])}
    cutoff = result['controls']['cutoff']
    result['cutoff_context'] = dict(other_limits=other_limits,
                                    same_as_candidate=[k for k, v in other_limits.items() if v == cutoff.get('observed')])
    phases = _domains(rp.get('domains', []))
    expected = {name: spec['materials'][name]['name']
                for name in (spec['vof']['primary'], spec['vof']['secondary'])}
    result.update(phase_domains=phases, expected_materials=expected,
                  material_names_match={k: v['material'] for k, v in phases.items()} == expected,
                  steady=rp.get('rp-unsteady?') is False)
    return result


def _read_properties(text):
    # Use PyFluent's data parser, never Scheme evaluation. Preserve duplicates for _selected.
    from ansys.fluent.core.offline import _lispy
    try:
        section = _lispy.parse(text)
    except (SyntaxError, TypeError, IndexError, RecursionError, EOFError) as exc:
        raise ValueError('invalid_rampant_variables') from exc
    if not isinstance(section, list) or len(section) != 2 or section[0] != 37:
        raise ValueError('invalid_rampant_variables')
    return section[1]


def _data_summary(case, cas, data, spec, phases):
    """Check both saved fields. This does not establish initial conditions or phase order."""
    if data != case.with_name(case.name[:-7] + '.dat.h5'):
        raise ValueError('Case and Data must share directory and stem')
    if len(phases) != 2:
        raise ValueError('two_phase_domains_required')
    with h5py.File(data, 'r') as dat:
        _, count, _ = validate_pair_header(case, cas, dat, spec['source'])
        summaries = {}
        total = np.zeros(count)
        for name, phase in phases.items():
            group = 'phase-' + str(phase['domain_id'])
            values = _phase_field(dat, group, count)
            total += values
            summaries[name] = dict(group=group, minimum=float(values.min()), maximum=float(values.max()),
                                   above_half=int((values > .5).sum()),
                                   mixed_cells=int(((values > 0) & (values < 1)).sum()))
    error = float(np.abs(total - 1).max())
    return dict(scope='field_coverage_only', cells=count, fields=summaries, max_abs_closure_error=error,
                closure_within_tolerance=error <= 1.e-7)


def inspect_case(case, spec, *, data=None):
    """Read an explicitly supplied Case. Do not open any adjacent Data unless explicitly requested."""
    case = Path(case).resolve(strict=True)
    if not case.name.endswith('.cas.h5'):
        raise ValueError('expected_cff_case')
    paths = {'case': case}
    if data is not None:
        paths['data'] = Path(data).resolve(strict=True)
    hashes = {name: sha256_file(path) for name, path in paths.items()}
    with h5py.File(case, 'r') as cas:
        settings = cas['settings']
        version = settings['Version'].asstr()[0]
        origin = settings['Origin'].asstr()[0]
        if settings['Solver'].asstr()[0] != 'ANSYS_FLUENT':
            raise ValueError('expected_fluent_case')
        match = re.fullmatch(r'ANSYS_FLUENT (\d+\.\d+) Build (\d+)', origin)
        build = match[2] if match and match[1] == version else None
        raw = settings['Rampant Variables']
        if raw.shape != (1,):
            raise ValueError('invalid_rampant_variables')
        result = compare_case_properties(_read_properties(raw.asstr()[0]), spec)
        mesh = cas['meshes/1']
        result.update(case_version=version, case_build=build, hashes=hashes,
                      dimension=_scalar(mesh.attrs['dimension']), cells=_scalar(mesh.attrs['cellCount']))
        if data is not None and result['model'] == 'vof':
            result['phase_fields'] = _data_summary(case, cas, paths['data'], spec, result['phase_domains'])
    if any(sha256_file(path) != hashes[key] for key, path in paths.items()):
        raise ValueError('case_or_data_changed_during_inspection')
    return result


def native_check(run_dir, case, *, data=None):
    from .profile import DEFAULT_PROFILE, verify_profile

    run = Path(run_dir).resolve(strict=True)
    if run.parent.name != 'runs' or not (run / '.evidence/state.db').is_file():
        raise ValueError('registered_regional_run_required')
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    verify_live_project(store, integrity)
    spec = integrity['spec']
    if not spec.get('vof'):
        raise ValueError('vof_spec_required')
    inputs = run.parent.parent / 'inputs'
    source = resolve_confined_path(run.parent.parent / spec['source']['rel_path'], [inputs], must_exist=True)
    if sha256_file(source) != spec['source']['sha256']:
        raise ValueError('vof_source_digest_mismatch')
    result = inspect_case(case, spec, data=data)
    profile = verify_profile(DEFAULT_PROFILE, expected_tools_path=DEFAULT_PROFILE.with_name('expected-tools.json'))
    build_matches = (profile.get('verdict') == 'EVIDENCE-COMPLETE' and profile.get('service_pack') == 0
                     and profile.get('product_version') == '24.2.0' and result['case_version'] == '24.2'
                     and bool(result['case_build']) and str(profile.get('build_id')) == result['case_build'])
    binding = profile.get('operation_evidence', {}).get('reason')
    checks = dict(profile_build=build_matches, profile_binding=binding == 'binding_matched',
                  active_vof=result['model'] == 'vof', steady=result['steady'],
                  native_values=result['values_consistent'], phase_material_names=result['material_names_match'],
                  dimension=result['dimension'] == spec['source']['dimension'],
                  cells=spec['source'].get('cell_count') in (None, result['cells']))
    if data is not None:
        checks['phase_field_closure'] = result.get('phase_fields', {}).get('closure_within_tolerance', False)
    blockers = [name for name, matches in checks.items() if not matches]
    return dict(result, scope='offline_native_vof_diagnostic', status='blocked' if blockers else 'ok',
                mismatches=blockers, spec_sha256=integrity['spec_sha256'], profile_build_matches=build_matches,
                profile_binding=binding, profile_sha256=profile.get('profile_sha256'),
                unverified=['cutoff_mapping', 'primary_phase_order', 'mesh_identity', 'patch_readback', 'runtime_settings'],
                live_solve=False, runtime_verified=False)
