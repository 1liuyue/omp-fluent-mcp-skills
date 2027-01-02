"""Read-only terminal solve observations. No Fluent session, caller metrics or mutable projections."""
from __future__ import annotations

import json
import math

from omp_platform.security import resolve_confined_path
from omp_platform.store import FINAL_SOLUTION_FILES, RunStore, sha256_file
from omp_platform.tx import reconcile_post_solve
from omp_platform.tx.far_field import far_field_mass_flux
from omp_platform.tx.case_spec_ir import is_finite_number
from omp_platform.verdicts import Verdict
from .trn_parser import parse_transient_trn


def verified_solution(store: RunStore, *, verify_fields: bool) -> tuple[dict, dict]:
    from .facts import RunFacts
    if store.has_unresolved_transactions():
        raise ValueError('unresolved_transaction')
    txs = []
    for tx in store.list_transactions():
        if tx['layer'] != 'solve' or tx['outcome'] == 'rollback_verified':
            continue
        if tx['outcome'] != 'committed':
            raise ValueError(tx['outcome'])
        txs.append(tx)
    if not txs:
        raise ValueError('no_committed_solve')
    tx = txs[-1]
    readback = json.loads(tx['readback_json'] or '{}')
    if (readback.get('final_verified') is not True
            or json.loads(tx['request_json']).get('patch') != {'solve_spec': True}):
        raise ValueError('latest_solve_has_no_verified_final')
    records = {}
    hashes = readback.get('final_artifacts')
    for row in store.list_artifacts():
        role = row['role']
        if role not in FINAL_SOLUTION_FILES:
            continue
        if (role in records or row['pruned'] or row['rel_path'] != FINAL_SOLUTION_FILES[role]
                or row['producer'] != 'cfd_transaction' or
                (hashes is not None and (not isinstance(hashes, dict) or hashes.get(role) != row['sha256']))):
            raise ValueError(f'changed_or_unbound:{role}')
        path = resolve_confined_path(store.run_dir / row['rel_path'], [store.run_dir], must_exist=True)
        if path.stat().st_size != row['size_bytes']:
            raise ValueError(f'changed_or_unbound:{role}')
        if verify_fields or role == 'reload_receipt':
            observed = store.file_digest(path, sha256_file) if isinstance(store, RunFacts) else sha256_file(path)
            if observed != row['sha256']:
                raise ValueError(f'changed_or_unbound:{role}')
        records[role] = row
    if records.keys() != FINAL_SOLUTION_FILES.keys():
        raise ValueError('incomplete_solution_artifacts')
    receipt = json.loads((store.run_dir / records['reload_receipt']['rel_path']).read_bytes())
    if not all(receipt.get(k) is True for k in ('finite_ok', 'reloaded', 'final_verified')):
        raise ValueError('incomplete_reload')
    for name, role in [('cas_sha256', 'final_case'), ('dat_sha256', 'final_data')]:
        if receipt[name] != records[role]['sha256']:
            raise ValueError('artifact_pair_mismatch')
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok'] or not integrity.get('anchored') or not integrity.get('spec'):
        raise ValueError('invalid_specification')
    if 'conservation' in readback or 'conservation' in receipt:
        from .conservation import audit_v4_conservation

        def finite(value):
            if isinstance(value, dict):
                return bool(value) and all(map(finite, value.values()))
            if isinstance(value, list):
                return bool(value) and all(map(finite, value))
            return is_finite_number(value)

        observations = receipt.get('observations')
        if (not isinstance(observations, dict) or observations.keys() != integrity['spec']['observations'].keys()
                or not all(map(finite, observations.values())) or observations != readback.get('observations')):
            raise ValueError('invalid_observation')
        if (receipt['fluxes'] != readback.get('fluxes')
                or receipt.get('conservation') != readback.get('conservation')
                or receipt.get('conservation') != audit_v4_conservation(integrity, receipt['fluxes'])):
            raise ValueError('invalid_conservation_evidence')
    from ..store._publication import verified_group
    group = verified_group(store, 'solution', tx_id=tx['tx_id'])
    if not group and ('publication_version' in readback or 'publication_origin' in receipt):
        raise ValueError('publication_binding_invalid')
    from ..tx.binding import verify_recorded_preview
    if verify_recorded_preview(store, tx, json.loads(tx['request_json']), integrity):
        if not group or readback.get('publication_version') != 1:
            raise ValueError('unbound_terminal_preview')
    if group:
        if receipt.get('publication_origin') != {k: group[k] for k in ('tx_id', 'run_id', 'snapshot_sha256')}:
            raise ValueError('solution_origin_mismatch')
        if group['dependencies']['source_sha256'] != readback.get('source_sha256'):
            raise ValueError('solution_input_mismatch')
    from ..tx.measurements import verify_measurement_receipt, verify_measurement_values
    targets = integrity['spec'].get('measurements')
    if targets:
        verify_measurement_receipt(targets, receipt.get('methods', {}))
        for stage in receipt['stages']:
            for row in stage.get('batches', []):
                if 'step_count' in row:
                    verify_measurement_values(targets, row.get('measurements'))
    source = integrity['spec']['source']
    if integrity['spec'].get('study_point', {}).get('parent_id'):
        from ..studies.study import warm_source
        _, source = warm_source(store, integrity['spec'])
    elif (integrity['spec'].get('mesh_intent') or {}).get('recipe'):
        from ..meshing.binding import selected_mesh
        _,source = selected_mesh(store,integrity['spec'])
    if readback.get('source_sha256') != source['sha256']:
        raise ValueError('source_mismatch')
    if source.get('kind') == 'case_data' and readback.get('data_sha256') != source['data_sha256']:
        raise ValueError('restart_data_mismatch')
    if len(receipt['stages']) != readback['stages_verified'] or not receipt['stages']:
        raise ValueError('missing_stages')
    parts = [row for row in txs if row['idempotency_key'].startswith(tx['idempotency_key'] + ':part:')]
    if parts:
        committed = []
        previous = None
        restored = False
        for part in parts:
            state = json.loads(part['readback_json'])
            restore = json.loads(part['request_json']).get('operation') == 'restore'
            if (part['preview_sha256'] != tx['preview_sha256'] or
                    (previous and part['checkpoint_ref'] != previous and not restore)):
                raise ValueError('segment_chain_mismatch')
            # Restore and configure can both commit without producing a batch.
            # The first resumed sample in the same stage must start a new window.
            restored = restored or restore
            for row in state['batches']:
                if row['tx_id'] != part['tx_id']:
                    raise ValueError('segment_owner_mismatch')
                if restored and committed and row['stage'] == committed[-1]['stage'] and row.get('window_reset') is not True:
                    raise ValueError('inconsistent_resume_window')
                restored = False
                committed.append(row)
            previous = state['resume_ref']
        if (tx['checkpoint_ref'] != previous or not committed or
                committed != [row for stage in receipt['stages'] for row in stage['batches']]):
            raise ValueError('segment_receipt_mismatch')
    return receipt, {'tx_id': tx['tx_id'], 'recorded_utc': tx['updated_utc'],
                     'receipt_sha256': records['reload_receipt']['sha256'], 'fields_rehashed': verify_fields}


def verified_job_solution(store: RunStore) -> tuple[dict, dict]:
    """Verify the terminal solve and the exact authorization pinned at worker claim."""
    from ..store._transactions import _owner
    receipt, source = verified_solution(store, verify_fields=True)
    job = store.get_kv("solve_job") or {}
    tx = next(row for row in store.list_transactions() if row["tx_id"] == source["tx_id"])
    if (job.get("state") != "completed" or job.get("detail") != tx["tx_id"]
            or job.get("job_id") != tx["idempotency_key"]
            or job.get("preview_sha256") != tx["preview_sha256"]):
        raise ValueError("job_transaction_mismatch")
    if (not job.get("grant_id") or not job.get("worker")
            or store.get_kv("task_tx:" + tx["tx_id"]) != _owner(job)
            or store.get_kv("task_owner:" + job["worker"]) != _owner(job)):
        raise ValueError("job_authorization_mismatch")
    return receipt, source


def setup_snapshot(store: RunStore) -> dict:
    """Expose only the reloaded, artifact-bound observations, never requested values."""
    try:
        # ArtifactView has just checked the field files. Recheck only the receipt here.
        receipt, source = verified_solution(store, verify_fields=False)
        last = receipt['methods']['settings_audit'][-1]
        if last['phase'] != 'final_reload' or not last.get('observed_setup'):
            raise ValueError('missing_reloaded_settings')
        return dict(status='ok', source=source, phase=last['phase'], observed=last['observed_setup'],
                    controls=last['controls'])
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return dict(verdict=Verdict.UNKNOWN.value, reason=str(exc))


def terminal_observation(store: RunStore) -> dict:
    try:
        receipt, source = verified_solution(store, verify_fields=False)
        return {'source': source, 'stages': receipt['stages'], 'fluxes': receipt['fluxes'], 'live': False}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'live': False, 'verdict': Verdict.UNKNOWN.value, 'reason': str(exc)}


def _balance_limits(spec):
    acceptance = spec["acceptance"]
    limits = {f"{name}_balance_rel_tol": value for name, value in acceptance["relative_tolerances"].items()}
    for key, field in (("energy", "energy_balance_abs_tol_w"), ("species", "species_absolute_tol_kg_s")):
        if key in acceptance["conservation_tolerances"]:
            limits[field] = acceptance["conservation_tolerances"][key]
    if "energy_reference_w" in acceptance:
        limits["energy_reference_w"] = acceptance["energy_reference_w"]
    return limits


def conservation_metrics(spec: dict, fluxes: dict, *, include_reacting_enthalpy: bool = False) -> dict:
    """Steady signed boundary fluxes, positive into the domain. Reacting flows audit total mass & valid species fractions."""
    zones = {binding['zone']: spec['expanded_boundaries'][role]['kind'] for role, binding in spec['expanded_boundaries'].items()
             if spec['expanded_boundaries'][role]['kind'] not in {'wall', 'symmetry', 'axis'}}
    walls = {binding['zone'] for role, binding in spec['expanded_boundaries'].items()
             if spec['expanded_boundaries'][role]['kind'] == 'wall' and spec['physics']['thermal']['enabled']}
    if not zones or set(fluxes) != set(zones) | walls:
        raise ValueError('incomplete_surface_coverage')
    reacting = spec['physics']['species']['reactions'] in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
    has_far_field = any(kind == 'pressure-far-field' for kind in zones.values())
    names = spec['physics']['species']['components']
    flows, species = [], {name: [] for name in names}
    for zone, kind in zones.items():
        mass = fluxes[zone]['mass_flow_kg_s']
        if not is_finite_number(mass):
            raise ValueError(f'invalid_or_reversed_flux:{zone}')
        if kind != 'pressure-far-field' and (mass <= 0 if kind.endswith('inlet') else mass >= 0):
            raise ValueError(f'invalid_or_reversed_flux:{zone}')
        flows.append(mass)
        if names:
            y = fluxes[zone]['fractions']
            if (set(y) != set(names) or any(not is_finite_number(v) or not 0 <= v <= 1 for v in y.values())
                    or abs(math.fsum(y.values()) - 1) > 1e-6):
                raise ValueError(f'invalid_mass_fractions:{zone}')
            for name in names:
                species[name].append(mass * y[name])
    if has_far_field:
        incoming = far_field_mass_flux(spec)
    else:
        incoming = math.fsum(x for x in flows if x > 0)
        if not incoming:
            raise ValueError('zero_inlet_mass')
    result = {'mass_balance_rel_err': abs(math.fsum(flows)) / incoming}
    if not reacting:
        for name, values in species.items():
            injected = math.fsum(x for x in values if x > 0)
            result['species:' + name] = abs(math.fsum(values)) / injected if injected else None
            if not injected:
                result['absolute:' + name] = abs(math.fsum(values))
    if spec['physics']['thermal']['enabled']:
        heat = {z: v['heat_rate_w'] for z, v in fluxes.items()}
        if not all(is_finite_number(q) for q in heat.values()):
            raise ValueError('invalid_heat_flux')
        imbalance = abs(math.fsum(heat.values()))
        limits = _balance_limits(spec)
        if 'energy_balance_abs_tol_w' in limits:
            result['energy_balance_abs_err_w'] = imbalance
        if reacting and (include_reacting_enthalpy or 'energy_balance_rel_tol' in limits):
            reference = math.fsum(abs(q) * .5 for q in heat.values())
            result['total_enthalpy_balance_rel_err'] = imbalance / reference if reference > 0 else None
        if 'energy_balance_rel_tol' in limits or (not reacting and 'energy_balance_abs_tol_w' not in limits):
            reference = limits.get('energy_reference_w')
            if reference is None:
                reference = (math.fsum(abs(q) * .5 for q in heat.values()) if reacting
                             else math.fsum(abs(heat[z]) for z in walls))
            if not is_finite_number(reference) or reference < 0:
                raise ValueError('invalid_energy_reference')
            result['energy_balance_rel_err'] = imbalance / reference if reference else None
    return result


def transient_conservation_audit(
    spec: dict,
    fluxes: dict,
    *,
    storage_rate_kg_s: float | None = None,
    storage_energy_rate_w: float | None = None,
    time_window_s: float | None = None,
) -> dict:
    """Transient conservation audit separating boundary net transport from control-volume storage (dm/dt, dE/dt).

    Honest-evidence rule: when storage evidence (`storage_rate_kg_s` or `storage_energy_rate_w`) is
    missing (`None`), returns `UNKNOWN` with explicit reason — NEVER defaults storage to zero.
    Sign convention (Fluent): inlet mass/heat flux into the domain is positive, outlet is negative,
    so integral control-volume balance is `dm/dt = sum(m_dot_boundary)` and `dE/dt = sum(Q_dot_boundary)`.
    """
    zones = {
        binding['zone']: spec['expanded_boundaries'][role]['kind']
        for role, binding in spec['expanded_boundaries'].items()
        if spec['expanded_boundaries'][role]['kind'] not in {'wall', 'symmetry', 'axis'}
    }
    walls = {
        binding['zone']
        for role, binding in spec['expanded_boundaries'].items()
        if spec['expanded_boundaries'][role]['kind'] == 'wall' and spec['physics']['thermal']['enabled']
    }
    if not zones or set(fluxes) != set(zones) | walls:
        raise ValueError('incomplete_surface_coverage')

    has_far_field = any(kind == 'pressure-far-field' for kind in zones.values())
    flows: list[float] = []
    for zone in zones:
        mass = fluxes[zone]['mass_flow_kg_s']
        if not is_finite_number(mass):
            raise ValueError(f'invalid_transient_flux:{zone}')
        flows.append(float(mass))

    boundary_net_mass_kg_s = math.fsum(flows)
    if has_far_field:
        ref_mass = far_field_mass_flux(spec)
    else:
        pos = math.fsum(x for x in flows if x > 0)
        ref_mass = pos if pos > 0 else math.fsum(abs(x) for x in flows) * 0.5
    if not is_finite_number(ref_mass) or ref_mass <= 0:
        raise ValueError('zero_transient_reference_flux')

    tolerances = _balance_limits(spec)
    mass_tol = tolerances.get('mass_balance_rel_tol')
    matrix: list[dict] = []
    if storage_rate_kg_s is None:
        matrix.append(
            {
                'metric': 'transient_mass_closure_rel_err',
                'observed': None,
                'tolerance': mass_tol,
                'verdict': Verdict.UNKNOWN.value,
                'reason': 'missing_transient_storage_evidence',
                'boundary_net_mass_kg_s': boundary_net_mass_kg_s,
                'storage_rate_kg_s': None,
                'basis': 'dm_dt_equals_boundary_net_transport',
            }
        )
    else:
        if not is_finite_number(storage_rate_kg_s):
            raise ValueError('invalid_transient_storage_rate')
        imbalance = abs(float(storage_rate_kg_s) - boundary_net_mass_kg_s)
        rel_err = imbalance / ref_mass
        if not math.isfinite(rel_err):
            raise ValueError('invalid_transient_mass_ratio')
        verdict = (
            Verdict.UNKNOWN.value
            if not is_finite_number(mass_tol) or mass_tol < 0
            else (Verdict.EVIDENCE_COMPLETE.value if rel_err <= float(mass_tol) else Verdict.FAIL.value)
        )
        matrix.append(
            {
                'metric': 'transient_mass_closure_rel_err',
                'observed': rel_err,
                'tolerance': mass_tol,
                'verdict': verdict,
                'boundary_net_mass_kg_s': boundary_net_mass_kg_s,
                'storage_rate_kg_s': float(storage_rate_kg_s),
                'imbalance_kg_s': imbalance,
                'basis': 'dm_dt_equals_boundary_net_transport',
            }
        )

    boundary_net_heat_w: float | None = None
    if spec['physics']['thermal']['enabled']:
        heat = {z: fluxes[z]['heat_rate_w'] for z in fluxes}
        if not all(is_finite_number(q) for q in heat.values()):
            raise ValueError('invalid_heat_flux')
        boundary_net_heat_w = math.fsum(float(q) for q in heat.values())
        if storage_energy_rate_w is not None and not is_finite_number(storage_energy_rate_w):
            raise ValueError('invalid_transient_energy_storage_rate')
        error_w = None if storage_energy_rate_w is None else abs(storage_energy_rate_w - boundary_net_heat_w)
        if error_w is not None and not math.isfinite(error_w):
            raise ValueError('invalid_transient_energy_imbalance')
        absolute = tolerances.get('energy_balance_abs_tol_w')
        relative = tolerances.get('energy_balance_rel_tol')
        limits = []
        if absolute is not None:
            limits.append(('transient_energy_closure_abs_err_w', absolute, 1.0))
        if relative is not None or absolute is None:
            reference = tolerances.get('energy_reference_w')
            if reference is None:
                reference = math.fsum(abs(q) * .5 for q in heat.values())
            limits.append(('transient_energy_closure_rel_err', relative, reference))

        for metric, tolerance, denominator in limits:
            row = dict(metric=metric, tolerance=tolerance, observed=None, verdict=Verdict.UNKNOWN.value,
                       boundary_net_heat_w=boundary_net_heat_w, storage_energy_rate_w=storage_energy_rate_w,
                       imbalance_w=error_w, basis='dE_dt_equals_boundary_net_heat')
            if error_w is None:
                row['reason'] = 'missing_transient_energy_storage_evidence'
            elif not is_finite_number(tolerance) or tolerance < 0:
                row['reason'] = 'invalid_transient_energy_tolerance'
            elif not is_finite_number(denominator) or denominator <= 0:
                row['reason'] = 'zero_transient_energy_reference'
            else:
                observed = error_w / denominator
                if not math.isfinite(observed):
                    raise ValueError('invalid_transient_energy_ratio')
                row.update(observed=observed, verdict=(
                    Verdict.EVIDENCE_COMPLETE.value if observed <= tolerance else Verdict.FAIL.value))
            matrix.append(row)

    verdicts = {r['verdict'] for r in matrix}
    if Verdict.FAIL.value in verdicts:
        overall = Verdict.FAIL.value
        reason = 'transient_conservation_imbalance'
    elif Verdict.UNKNOWN.value in verdicts:
        overall = Verdict.UNKNOWN.value
        reason = next((r.get('reason', 'missing_transient_storage_evidence') for r in matrix if r['verdict'] == Verdict.UNKNOWN.value), 'missing_transient_storage_evidence')
    else:
        overall = Verdict.EVIDENCE_COMPLETE.value
        reason = 'transient_conservation_verified'

    return {
        'overall_verdict': overall,
        'reason': reason,
        'basis': 'transient_control_volume_storage_vs_boundary_transport',
        'boundary_net_mass_kg_s': boundary_net_mass_kg_s,
        'storage_rate_kg_s': float(storage_rate_kg_s) if storage_rate_kg_s is not None else None,
        'reference_mass_flux_kg_s': ref_mass,
        'boundary_net_heat_w': boundary_net_heat_w,
        'storage_energy_rate_w': float(storage_energy_rate_w) if storage_energy_rate_w is not None else None,
        'time_window_s': float(time_window_s) if time_window_s is not None else None,
        'matrix': matrix,
    }


def _port_integral_scale(spec: dict) -> float:
    if spec['source'].get('two_dim_space') == 'axisymmetric':
        return 2.0 * math.pi
    return spec['source'].get('integral_scale', 1.0)


def audit_run_flux(store: RunStore, spec: dict) -> dict:
    try:
        receipt, source = verified_solution(store, verify_fields=True)
        if 'conservation' in receipt:
            report = receipt['conservation']
            matrix = []
            for name, row in report['checks'].items():
                relative = 'relative_tolerance' in row and (
                    'tolerance' not in row or row['absolute_error'] <= row['tolerance'])
                matrix.append(dict(metric=name, verdict=row['verdict'],
                                   observed=row.get('relative_error' if relative else 'absolute_error'),
                                   tolerance=row.get('relative_tolerance' if relative else 'tolerance'),
                                   reason=row.get('reason')))
            return dict(report, source=source, matrix=matrix, basis='case_graph_conservation')
        if spec['physics']['flow']['solver'] == 'none':
            from .conservation import verify_solid_heat
            return dict(verify_solid_heat(spec, receipt, store.run_dir / 'solve/final'), source=source)
        terminal_stage = receipt['stages'][-1] if receipt.get('stages') else {}
        if terminal_stage.get('mode') == 'transient' or spec['physics']['flow']['time_mode'] == 'transient':
            storage = receipt.get('transient_storage') or {}
            tr_report = transient_conservation_audit(
                spec,
                receipt['fluxes'],
                storage_rate_kg_s=storage.get('storage_rate_kg_s'),
                storage_energy_rate_w=storage.get('storage_energy_rate_w'),
                time_window_s=storage.get('time_window_s'),
            )
            return {**tr_report, 'source': source}
        metrics = conservation_metrics(spec, receipt['fluxes'], include_reacting_enthalpy=True)
        report = reconcile_post_solve(spec, metrics)
        if any(bc['kind'] == 'pressure-far-field' for bc in spec['expanded_boundaries'].values()):
            report['reference_mass_flux_kg_s'] = far_field_mass_flux(spec)
        reacting = spec['physics']['species']['reactions'] in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
        if not reacting:
            for name in spec['physics']['species']['components']:
                absolute = metrics['species:' + name] is None and 'species_absolute_tol_kg_s' in _balance_limits(spec)
                tol = _balance_limits(spec).get('species_absolute_tol_kg_s' if absolute else 'species_balance_rel_tol')
                value = metrics[('absolute:' if absolute else 'species:') + name]
                result = Verdict.UNKNOWN if value is None or tol is None else (
                    Verdict.EVIDENCE_COMPLETE if value <= tol else Verdict.FAIL)
                report['matrix'].append({'metric': 'species:' + name, 'observed': value, 'tolerance': tol,
                                         'verdict': result.value, 'basis': 'absolute_kg_s' if absolute else 'inlet_species_mass_flow'})
        elif ('total_enthalpy_balance_rel_err' in metrics
              and not {'energy_balance_rel_tol', 'energy_balance_abs_tol_w'} & _balance_limits(spec).keys()):
            tol = _balance_limits(spec).get('energy_balance_rel_tol', 0.01)
            value = metrics['total_enthalpy_balance_rel_err']
            result = Verdict.UNKNOWN if value is None or tol is None else (
                Verdict.EVIDENCE_COMPLETE if value <= tol else Verdict.FAIL)
            report['matrix'].append({'metric': 'total_enthalpy_balance_rel_err', 'observed': value, 'tolerance': tol,
                                     'verdict': result.value, 'basis': 'reacting_total_enthalpy_closure'})
        verdicts = {r['verdict'] for r in report['matrix']}
        for outcome in (Verdict.FAIL, Verdict.UNKNOWN):
            if outcome.value in verdicts:
                report['overall_verdict'] = outcome.value
                break
        basis = 'N/A'
        if reacting and 'energy_balance_rel_tol' not in _balance_limits(spec) and 'energy_balance_abs_tol_w' not in _balance_limits(spec):
            basis = 'reacting_total_enthalpy_closure'
        elif reacting and 'energy_balance_rel_err' in metrics and 'energy_reference_w' not in _balance_limits(spec):
            basis = 'reacting_total_enthalpy_closure'
        elif 'energy_balance_rel_err' in metrics:
            basis = ('signed_total_heat_rate_over_frozen_reference' if 'energy_reference_w' in _balance_limits(spec)
                     else 'signed_total_heat_rate_over_absolute_wall_load')
        elif 'energy_balance_abs_err_w' in metrics:
            basis = 'absolute_net_heat_rate_w'
        return {**report, 'source': source, 'basis': 'steady_signed_advective_flux', 'metrics': metrics,
                'energy_basis': basis, 'energy_reference_w': _balance_limits(spec).get('energy_reference_w')}
    except (KeyError, TypeError, OSError, ValueError, OverflowError) as exc:
        return {'overall_verdict': Verdict.UNKNOWN.value, 'reason': str(exc), 'matrix': []}


def _check_warnings(expected, recorded):
    if json.dumps(expected, sort_keys=True, allow_nan=False) != json.dumps(recorded, sort_keys=True, allow_nan=False):
        raise ValueError('transcript_warning_mismatch')


def _replay_transient_batch(transcript, row, cfg, limits=None, previous_step=None, *,
                            previous_residuals=None, rejected=None, warnings=None):
    from ..convergence.criteria import validate_step_residuals
    parsed = parse_transient_trn(transcript, max_iter_per_step=cfg['iterations'],
                                 previous_residuals=previous_residuals)
    if parsed['iteration_evidence_errors']:
        raise ValueError('invalid_transient_iteration_evidence:' + parsed['iteration_evidence_errors'][0])
    if 'repeated_initial_rows' in row and (type(row['repeated_initial_rows']) is not int
                                           or row['repeated_initial_rows'] != parsed['repeated_initial_rows']):
        raise ValueError('transient_iteration_echo_count_mismatch')
    if warnings is not None and parsed['pathology_warnings']:
        warnings.append(parsed['pathology_warnings'])
    if rejected is not None:
        if (row['all_inner_converged'] is not parsed['all_steps_converged']
                or row['unconverged_steps'] != parsed['unconverged_steps']):
            raise ValueError('transient_convergence_marker_mismatch')
        rejected.extend(parsed['unconverged_steps'])
    if ((rejected is None and not parsed['all_steps_converged']) or parsed['fatal_signals'] or parsed['divergence_flags']
            or parsed['non_finite_row_count'] or parsed['time_step_count'] != row['step_count']
            or parsed['residual_row_count'] != row['inner_iterations']
            or parsed['last_coupled_residuals'] != row['last_residuals']):
        raise ValueError('transient_batch_replay_mismatch')
    dt = cfg['time_step_s']
    for step in parsed['steps']:
        validate_step_residuals(step, limits)
        if previous_step is not None and step['step_index'] != previous_step + 1:
            raise ValueError('transient_step_index_mismatch')
        previous_step = step['step_index']
    for offset, step in enumerate(reversed(parsed['steps'])):
        if (not 0 < step['inner_iterations'] <= cfg['iterations']
                or not is_finite_number(step['flow_time_s'])
                or not math.isclose(step['flow_time_s'], row['flow_time_s'] - offset * dt,
                                    rel_tol=1e-5, abs_tol=dt * 1e-5)):
            raise ValueError('transient_time_replay_mismatch')
    return previous_step


def _first_order_balances(spec, stage, cfg):
    """Audit every recorded backward-Euler step, including the initial handoff."""
    dt = cfg['time_step_s']
    previous = stage['initial_inventory']
    for row in stage['batches']:
        current = row['inventory']
        rates = {}
        for key, rate in (('mass_kg', 'storage_rate_kg_s'), ('energy_j', 'storage_energy_rate_w')):
            if is_finite_number(previous.get(key)) and is_finite_number(current.get(key)):
                rates[rate] = (current[key] - previous[key]) / dt
        yield transient_conservation_audit(spec, row['fluxes'], time_window_s=dt, **rates)
        previous = current


def replay_steady_batch(transcript, row, cfg, *, stage_index, batch_number, completed):
    """Bind a measured sample to the raw iteration rows, budget and stage that produced it."""
    from .trn_parser import stage_result

    remaining = cfg['iterations'] - completed
    requested = min(remaining, cfg['monitor']['batch_iterations'])
    if (requested <= 0 or row.get('stage') != stage_index or row.get('batch') != batch_number
            or type(row.get('completed')) is not int or not 0 < row['completed'] <= requested
            or row.get('remaining') != remaining - row['completed']):
        raise ValueError('invalid_batch_progress')
    actual = stage_result(transcript, requested)
    _check_warnings(actual['pathology'], row.get('pathology'))
    if any(actual[k] != row.get(k) for k in ('completed', 'initial_iteration', 'last', 'stop')):
        raise ValueError('steady_transcript_mismatch')
    return actual['last']


def verify_steady_reload(controller, stage, fluxes, measurements=None):
    """Use the same frozen thresholds in live reload verification and offline replay."""
    terminal = stage['last']
    check = controller.sample(terminal['values'], fluxes, 0., iteration=terminal['iter'], measurements=measurements)
    if not check['balanced'] and stage['stop'] == 'converged':
        raise ValueError('reload_balance_mismatch')
    for name, value in check['observables'].items():
        before = stage['batches'][-1]['observables'][name]
        obs = controller.policy['observables'][name]
        if abs(value - before) > obs['absolute_tol'] + obs['relative_tol'] * abs(before):
            raise ValueError('reload_observable_mismatch:' + name)
    if 'reload_metrics' in stage and stage['reload_metrics'] != check['metrics']:
        raise ValueError('reload_metrics_mismatch')
    return check['metrics']


def evidence_check(store, spec, *, include_figures=True):
    """Default is the strict historical composite. Numerical replay excludes only publication."""
    from ..convergence.transient_metrics import StatisticsUnverified
    from .facts import RunFacts
    from .delivery import verify_figure_bundle
    from ..ir.figure_intent import obligations
    from .sections import closed_farfield_roundoff, port_flux_check
    if store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get('halted'):
        return {'verdict':Verdict.BLOCKED.value, 'reason':'unresolved_or_halted'}
    report = audit_run_flux(store, spec)
    result = {'verdict':report['overall_verdict'], 'balance':report, 'figures':[]}
    if not report.get('source'):
        if report.get('reason'):
            result['reason'] = report['reason']
        return result
    try:
        receipt, source = verified_solution(store, verify_fields=False)
        if source['tx_id'] != report['source']['tx_id']:
            raise ValueError('changed_solution')
        if spec.get('measurements'):
            from ..tx.measurements import measurement_contract
            result['measurements'] = {
                name: dict(value=receipt['methods']['measurements'][name], unit=measurement_contract(entry)[1],
                           zones=entry['zones'])
                for name, entry in spec['measurements'].items()
            }
        final = store.run_dir / 'solve/final'
        external = receipt['fluxes']
        if 'conservation' in receipt:
            result['observations'] = receipt['observations']
            external = {spec['expanded_boundaries'][role]['zone']:
                        dict(mass_flow_kg_s=value * _port_integral_scale(spec))
                        for role, value in receipt['fluxes'].get('mass', {}).get('fluxes', {}).items()}
        solid = spec['physics']['flow']['solver'] == 'none'
        if solid:
            result['regional'] = report
        ports = {} if solid else port_flux_check(final / 'final.cas.h5', final / 'final.dat.h5', external,
                                integral_scale=_port_integral_scale(spec))
        result['ports'] = ports
        if not solid and spec['physics']['thermal']['enabled'] and 'conservation' not in receipt:
            result['thermal'] = receipt['fluxes']
            streams = [row for row in receipt['fluxes'].values() if 'mass_flow_kg_s' in row]
            def mean_temperature(sign):
                rows = [row for row in streams if row['mass_flow_kg_s']*sign > 0]
                return math.fsum(row['temperature_k']*row['mass_flow_kg_s'] for row in rows)/math.fsum(row['mass_flow_kg_s'] for row in rows)
            # A closed far-field surface only reports net flow. Its two stream
            # temperatures cannot be inferred from the signed surface total.
            if any(r['mass_flow_kg_s'] > 0 for r in streams) and any(r['mass_flow_kg_s'] < 0 for r in streams):
                result['temperature_rise_k'] = mean_temperature(-1)-mean_temperature(1)
            elif not any(b['kind'] == 'pressure-far-field' for b in spec['expanded_boundaries'].values()):
                raise ValueError('missing_inlet_or_outlet_stream')
        closed_loop = bool(spec.get('closed_sections')) and not ports
        if not solid:
            failed = [z for z, row in ports.items() if not row['matches']]
            result['port_audit'] = dict(
                status=('closed_sections' if closed_loop else 'no_native_ports' if not ports
                        else 'net_mismatch' if failed else 'matched'),
                failed_zones=failed, integral_scale=_port_integral_scale(spec),
                boundary_kinds={r['zone']: r['kind'] for r in spec['expanded_boundaries'].values()},
                closed_sections_declared=bool(spec.get('closed_sections')),
                time_s=receipt['stages'][-1].get('flow_time_end_s') if receipt.get('stages') else None)
        if not solid and not closed_loop and (not ports or not all(p['matches'] for p in ports.values())):
            proof = closed_farfield_roundoff(final / 'final.cas.h5', final / 'final.dat.h5', spec, ports, external)
            if not proof:
                raise ValueError('surface_integral_mismatch')
            result['farfield_roundoff'] = proof
        from ..convergence.criteria import convergence_plan
        plans = convergence_plan(spec)
        result['stages'] = []
        gated = False
        point = spec.get('study_point', {})
        for index, (stage, cfg) in enumerate(zip(receipt['stages'], spec['execution']['stages'], strict=True)):
            result['stages'].append({'completed':stage['completed'], 'stop':stage['stop'], 'last':stage['last']})
            batches = stage.get('batches', [])
            summary = result['stages'][-1]
            summary.update(plan=plans[index], convergence=Verdict.UNKNOWN.value)
            if (stage.get('mode') or 'steady') != plans[index]['mode']:
                raise ValueError('stage_mode_mismatch')
            if stage.get('mode') == 'transient':
                if stage.get('stop') != 'time_steps_completed' or not batches:
                    raise ValueError('incomplete_transient_stage')
                if stage.get('steps_completed') != cfg.get('steps'):
                    raise ValueError('transient_step_count_mismatch')
                th_rel = stage.get('time_history_rel_path')
                th_sha = stage.get('time_history_sha256')
                if not th_rel or not th_sha:
                    raise ValueError('missing_transient_time_history')
                if isinstance(store, RunFacts):
                    store.watch(th_rel)
                th_path = resolve_confined_path(store.run_dir / th_rel, [store.run_dir], must_exist=True)
                if sha256_file(th_path) != th_sha:
                    raise ValueError('transient_time_history_sha_mismatch')
                history = [json.loads(line) for line in th_path.read_text(encoding='utf-8').splitlines()]
                if [row for row in history if row['stage'] == index] != batches:
                    raise ValueError('transient_history_rows_mismatch')
                elapsed_steps = 0
                previous_step = None
                previous_residuals = None
                rejected = []
                warnings = []
                for batch_number, row in enumerate(batches, 1):
                    chunk = row['step_count']
                    limit = cfg.get('batch_time_steps') or cfg.get('transient_monitor', {}).get('batch_time_steps') or cfg['steps']
                    if (row['batch'] != batch_number or type(chunk) is not int or chunk <= 0
                            or chunk != min(limit, cfg['steps'] - elapsed_steps) or row['steps_parsed'] != chunk):
                        raise ValueError('transient_step_count_mismatch')
                    elapsed_steps += chunk
                    if (row.get('total_steps_completed') != elapsed_steps or row.get('time_step_s') != cfg['time_step_s']
                            or row.get('remaining_steps') != cfg['steps'] - elapsed_steps):
                        raise ValueError('transient_history_clock_mismatch')
                    expected_time = stage['flow_time_start_s'] + elapsed_steps * cfg['time_step_s']
                    if not math.isclose(row['flow_time_s'], expected_time, rel_tol=1e-9, abs_tol=cfg['time_step_s'] * 1e-6):
                        raise ValueError('transient_flow_time_mismatch')
                    if isinstance(store, RunFacts):
                        store.watch(row['transcript'])
                    transcript = resolve_confined_path(store.run_dir / row['transcript'], [store.run_dir], must_exist=True)
                    if sha256_file(transcript) != row['transcript_sha256']:
                        raise ValueError('transient_batch_transcript_mismatch')
                    previous_step = _replay_transient_batch(
                        transcript, row, cfg, cfg['residual_targets'], previous_step,
                        previous_residuals=previous_residuals, rejected=rejected, warnings=warnings)
                    previous_residuals = row['last_residuals']
                _check_warnings(warnings, stage.get('pathology'))
                if (stage['completed'] != sum(b['inner_iterations'] for b in batches)
                        or stage['last'] != batches[-1]['last_residuals']
                        or stage['flow_time_end_s'] != batches[-1]['flow_time_s']
                        or stage['time_step_s'] != cfg['time_step_s']):
                    raise ValueError('transient_stage_totals_mismatch')
                formulation = cfg.get('transient_formulation') or spec['physics'].get('transient_formulation')
                summary['conservation_scope'] = 'terminal' if index == len(plans) - 1 else 'unverified'
                if formulation == 'first-order-implicit' and all(row['step_count'] == 1 for row in batches):
                    summary['conservation_scope'] = 'each_step'
                    verdicts = [b['overall_verdict'] for b in _first_order_balances(spec, stage, cfg)]
                    result['stages'][-1]['step_balance_counts'] = {v: verdicts.count(v) for v in sorted(set(verdicts))}
                    if Verdict.FAIL.value in verdicts:
                        result.update(verdict=Verdict.FAIL.value, reason='transient_step_imbalance')
                    elif Verdict.UNKNOWN.value in verdicts and result['verdict'] == Verdict.EVIDENCE_COMPLETE.value:
                        result.update(verdict=Verdict.UNKNOWN.value, reason='missing_transient_step_evidence')
                if elapsed_steps != cfg['steps'] or stage.get('all_steps_converged') is not (not rejected):
                    raise ValueError('incomplete_transient_stage')
                if rejected:
                    summary['unconverged_steps'] = rejected
                if cfg.get('transient_monitor'):
                    from ..convergence.transient_metrics import replay_statistics
                    summary.update(replay_statistics(spec, cfg, stage))
                    if not summary.get('port_balance', {}).get('within_limit', True):
                        result.update(verdict=Verdict.FAIL.value, reason='transient_sample_imbalance')
                        summary['convergence'] = Verdict.FAIL.value
                        continue
                if rejected:
                    raise ValueError('transient_inner_convergence_failed')
                summary['convergence'] = Verdict.EVIDENCE_COMPLETE.value
                continue
            if not cfg.get('monitor') or not batches:
                summary['limiter'] = 'missing_monitor' if not cfg.get('monitor') else 'missing_batches'
                raise ValueError('no_monitored_convergence')
            from ..jobs.convergence import Convergence
            tracker = Convergence.from_spec(spec, index)
            step = stage['initial_iteration']
            gated = 'iteration_window' in point and stage is receipt['stages'][-1]
            history = []
            for number, row in enumerate(batches, 1):
                if isinstance(store, RunFacts):
                    store.watch(row['transcript'])
                transcript = resolve_confined_path(store.run_dir / row['transcript'], [store.run_dir], must_exist=True)
                if sha256_file(transcript) != row['sha256'] or step != row['initial_iteration']:
                    raise ValueError('batch_evidence_mismatch')
                last = replay_steady_batch(transcript, row, cfg, stage_index=index, batch_number=number,
                                           completed=step - stage['initial_iteration'])
                step += row['completed']
                if row.get('window_reset'):
                    tracker = Convergence.from_spec(spec, index)
                replay = tracker.sample(last['values'], row['fluxes'], row['age_s'], iteration=step, measurements=row.get('measurements'))
                if replay['observables'] != row.get('observables', {}):
                    raise ValueError('observable_replay_mismatch')
                version = cfg['monitor'].get('policy_version')
                if version == 3 and replay['diagnosis'] != row.get('diagnosis'):
                    raise ValueError('diagnosis_replay_mismatch')
                if version in (2, 3):
                    if any(replay.get(k) != row.get(k) for k in (
                            'stability', 'span_iterations', 'consecutive', 'residual_ratio', 'balanced', 'metrics')):
                        raise ValueError('convergence_replay_mismatch')
                decision = replay['decision']
                history.append(row)
                if gated and 'native_window' in row:
                    from .study_metrics import native_window
                    online = native_window(history, spec)
                    if online != row['native_window']:
                        raise ValueError('native_window_replay_mismatch')
                    if decision=='converged' and online['unstable']:
                        decision = 'continue'
                if gated and ('objective_values' in row or decision=='converged'):
                    from .study_metrics import objective_window
                    window = objective_window(history, point)
                    if 'objective_values' not in row or row.get('objective_window') != window:
                        raise ValueError('objective_replay_mismatch')
                    if decision=='converged' and not window['ready']:
                        decision = 'continue'
                if decision != row['decision'] or step != row['last']['iter']:
                    raise ValueError('batch_replay_mismatch')
                if decision == 'recover':
                    tracker = Convergence.from_spec(spec, index)
            _check_warnings([b['pathology'] for b in batches if b['pathology']], stage.get('pathology'))
            summary['last_checks'] = {k: replay[k] for k in (
                'residual_failures', 'balance_failures', 'span_iterations', 'consecutive', 'stability', 'reasons')
                if k in replay}
            if stage['last'] != last or stage['completed'] != step - stage['initial_iteration']:
                raise ValueError('invalid_stage_end')
            if stage['stop'] != 'converged' or decision != 'converged':
                summary['limiter'] = stage['stop'] if stage['stop'] != 'converged' else 'unverified_joint_stop'
                if not include_figures:
                    summary['verified_limit'] = (stage['stop'] == 'iteration_limit' and decision != 'converged'
                                                 and stage['completed'] == cfg['iterations'])
                raise ValueError('no_monitored_convergence')
            if index == len(receipt['stages']) - 1:
                verify_steady_reload(Convergence.from_spec(spec, index), stage,
                                     receipt['monitor_fluxes'] if 'conservation' in receipt else receipt['fluxes'],
                                     receipt['methods'].get('measurements'))
            summary['convergence'] = Verdict.EVIDENCE_COMPLETE.value
        if gated:
            from .study_metrics import measure_window
            from ..studies.study import Study, validate_binding
            _, definition = validate_binding(store, point)
            measured = measure_window(store, spec, Study.model_validate(definition['plan']), receipt, None)
            if not all(obj['iteration_ok'] for obj in measured['objectives'].values()):
                if not include_figures and measured.get('window_reason'):
                    result['missing_observation'] = True
                raise ValueError('objective_stability_not_verified')
        if include_figures and spec.get('figures'):
            result['figures'] = verify_figure_bundle(
                store, list(obligations(spec)), receipt)
    except (ValueError, KeyError, TypeError, OSError, IndexError, OverflowError) as exc:
        if not include_figures:
            if isinstance(exc, StatisticsUnverified):
                result['statistics_observation'] = exc.observation
            elif isinstance(exc, (FileNotFoundError, KeyError)):
                result['missing_observation'] = True
        result.update(reason=str(exc), verdict=Verdict.FAIL.value if result['verdict']==Verdict.FAIL.value else Verdict.UNKNOWN.value)
    return result
