"""Inspect an external VOF pair in an isolated SP0 solver. No setup, initialization, or iterations."""
from __future__ import annotations

import math
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
import time

from omp_platform.store import sha256_file
from .backends.pyfluent_backend import PyFluentBackend
from .backends.vof_binding import inspect_phase_binding
from .backends.vof_controls import inspect_native_controls
from .backends.vof_cutoff import inspect_cutoff, compare_cutoff
from .vof_native import inspect_case, verified_spec


@contextmanager
def _workspace(result):
    # On Windows the solver may release its transcript handle shortly after session.exit().
    root = Path(tempfile.mkdtemp(prefix='omp_vof_reopen_'))
    try:
        yield root
    finally:
        for attempt in range(61):
            try:
                shutil.rmtree(root)
            except OSError as exc:
                if attempt < 60:
                    time.sleep(.5)
                    continue
                result.update(status='blocked', cleanup='incomplete', cleanup_error=type(exc).__name__)
            else:
                result['cleanup'] = 'removed'
            break


def _counter(session):
    iterations = session.rp_vars('number-of-iterations')
    time = session.rp_vars('flow-time')
    if type(iterations) is not int or iterations < 0 or type(time) not in (float, int) or not math.isfinite(time):
        raise ValueError('vof_invalid_solver_counters')
    return dict(iterations=iterations, flow_time_s=time)


def _readback(session, spec, saved, directory, result):
    before = _counter(session)
    native = inspect_native_controls(session, spec)
    result.update(native=native, counters=before)
    if native['model'] != 'vof':
        raise ValueError('vof_not_active_after_reopen')
    binding = inspect_phase_binding(session, spec)
    result['phase_binding'] = binding
    cutoff = inspect_cutoff(session, native['controls'], directory)
    result['cutoff'] = cutoff
    if hasattr(session.settings, 'results'):
        from .backends.vof_runtime import inspect_vof_runtime
        result['vof_runtime'] = inspect_vof_runtime(session, directory, spec=spec)
        detailed = result['vof_runtime'].get('reported_limits')
        if detailed and cutoff['state'] in ('ambiguous_defaults', 'candidate_only', 'value_corroborated'):
            extra = compare_cutoff(native['controls'], cutoff['other_limits'], report=detailed)
            cutoff['independent']['multiphase_summary'] = detailed
            if cutoff['state'] != 'value_corroborated' or extra['state'] != 'value_corroborated':
                cutoff['state'] = extra['state']
    if (native != inspect_native_controls(session, spec) or binding != inspect_phase_binding(session, spec)
            or before != _counter(session)):
        raise ValueError('vof_state_changed_during_inspection')
    drift = [name for name, observed in native['controls'].items()
             if 'raw' not in observed or type(observed['raw']) is not type(saved['controls'][name].get('raw'))
             or observed['raw'] != saved['controls'][name]['raw']]
    # Join saved IDs by name only after obtaining an independent runtime order.
    order = binding['order']
    if order['roles'] and set(order['roles'].values()) == set(saved['phase_domains']):
        order['case_groups'] = {role: 'phase-' + str(saved['phase_domains'][label]['domain_id'])
                                for role, label in order['roles'].items()}
    from .backends.vof_runtime import corroborate_materials
    verified_by_fields = corroborate_materials(binding, saved, result.get('vof_runtime', {}))
    result['zone_material_evidence'] = dict(settings_match=binding['material_names_match'],
                                            named_phase_fields_match=verified_by_fields)
    hint = saved['phase_order'].get('residual_secondary')
    checks = dict(native_values=native['values_consistent'], saved_controls=not drift,
                  saved_residual=not hint or hint == order.get('residual_secondary'),
                  phase_order=order['matches_spec'] is True,
                  zone_materials=binding['material_names_match'] or verified_by_fields,
                  vent_backflow=binding['backflow_matches'],
                  cutoff_value=cutoff['state'] == 'value_corroborated',
                  saved_materials=saved['material_names_match'], steady=saved['steady'],
                  saved_zone_bindings=all(saved['saved_zones'][k] for k in (
                      'matches_spec', 'matches_domains', 'matches_regions')),
                  live_properties=binding['properties_match'], saved_properties=saved['phase_fields']['properties_match'])
    # The named-field service, when present, must agree even with active Settings selectors.
    if getattr(session, 'fields', None) is not None:
        checks['named_phase_fields'] = verified_by_fields
        runtime = result.get('vof_runtime', {})
        checks['native_phase_closure'] = all(
            runtime.get('native_fields:' + zone, {}).get('fraction_check', {}).get('within_tolerance') is True
            for zone in spec['region_bindings'].values())
    mismatches = [key for key, ok in checks.items() if not ok]
    return dict(status='blocked' if mismatches else 'ok', mismatches=mismatches,
                saved_control_drift=drift, counters_unchanged=True, live_observed=True)


def vof_reopen_check(run_dir, case, data, *, dimension=3, processor_count=1):
    """Read-only variant of reopen-check. The external files never replace registered inputs."""
    from .profile import DEFAULT_PROFILE, verify_profile

    integrity = verified_spec(run_dir)
    spec = integrity['spec']
    if dimension != spec['source']['dimension'] or processor_count != 1:
        raise ValueError('vof_readback_requires_matching_dimension_and_one_core')
    profile = verify_profile(DEFAULT_PROFILE, expected_tools_path=DEFAULT_PROFILE.with_name('expected-tools.json'))
    if (profile.get('verdict') != 'EVIDENCE-COMPLETE' or profile.get('product_version') != '24.2.0'
            or profile.get('service_pack') != 0 or profile.get('operation_evidence', {}).get('reason') != 'binding_matched'):
        raise ValueError('vof_sp0_profile_unconfirmed')
    case, data = (Path(p).resolve(strict=True) for p in (case, data))
    saved = inspect_case(case, spec, data=data)
    if (saved['model'] != 'vof' or len(saved['phase_domains']) != 2
            or not saved.get('phase_fields', {}).get('closure_within_tolerance')):
        raise ValueError('vof_pair_unconfirmed')
    result = dict(scope='external_vof_readback', status='blocked', qualified=False, live_solve=False,
                  writable=False, live_observed=False, license_probe='UNKNOWN', iterations_requested=0,
                  spec_sha256=integrity['spec_sha256'], profile_sha256=profile.get('profile_sha256'),
                  hashes=saved['hashes'], case_version=saved['case_version'], case_build=saved['case_build'],
                  saved_phase_fields=saved['phase_fields'], saved_domains=saved['phase_domains'],
                  saved_zones=saved['saved_zones'],
                  unverified=['cutoff_mapping', 'mesh_identity', 'patch_readback', 'solver_qualification'])
    paths = dict(case=case, data=data)
    with _workspace(result) as root:
        copies = dict(case=root / 'reopen.cas.h5', data=root / 'reopen.dat.h5')
        for key, path in paths.items():
            shutil.copyfile(path, copies[key])
            if sha256_file(copies[key]) != saved['hashes'][key]:
                raise ValueError('vof_copy_digest_mismatch')
        service = PyFluentBackend(dimension=dimension, processor_count=1, work_dir=root, start_timeout=240)
        stage = 'launch'
        try:
            service.connect()
            session = service._require_session()
            stage = 'probe'
            if session.health_check.is_serving is not True:
                raise ValueError('server_not_serving')
            result['license_probe'] = 'PROBE_PASS'
            build = str(session.application_runtime.get_build_info().build_id)
            version = session.get_fluent_version().value
            result.update(build_id=build, product_version=version)
            stage = 'build'
            if build != str(profile['build_id']) or version != profile['product_version']:
                raise ValueError('vof_sp0_build_mismatch')
            stage = 'read_case_data'
            session.settings.file.read_case_data(file_name=str(copies['case']))
            stage = 'readback'
            result.update(_readback(session, spec, saved, root, result))
        except Exception as exc:
            # Never echo a launcher/RPC exception, which can contain connection credentials.
            result.update(status='blocked', failed_stage=stage, error_type=type(exc).__name__)
            if isinstance(exc, ValueError) and str(exc) in (
                    'vof_state_changed_during_inspection', 'vof_not_active_after_reopen',
                    'vof_model_changed_during_readback', 'vof_invalid_solver_counters'):
                result['reason'] = str(exc)
        finally:
            result['session_exited'] = service.disconnect()['exited']
            if not result['session_exited']:
                result['status'] = 'blocked'
    if any(sha256_file(p) != saved['hashes'][key] for key, p in paths.items()):
        raise ValueError('vof_source_changed')
    return result
