"""Grid-convergence and independent theory/experiment checks over verified Run evidence.

No Fluent sessions are launched and caller metrics are never accepted in place of
hashed Run receipts. Three cold regional runs share the same frozen physics and
phase-to-metric definitions, varying only the declared mesh family and cell count.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..physics.scales import classify_gci_sequence, compute_gci, evaluate_gci_iteration_pairs
from ..security import atomic_write_text, resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.case_spec_ir import is_finite_number
from ..tx.engineering import Engineering, FIELDS
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .solve_evidence import evidence_check, verified_solution


def _metric_lookup(contract, name):
    if name in contract['metrics']:
        metric = contract['metrics'][name]
        field = metric['field']
        if field not in FIELDS:
            raise ValueError('unknown_metric_field:' + field)
        return field, FIELDS[field]
    if 'engineering' in contract and name in contract['engineering']['derived']:
        row = contract['engineering']['derived'][name]
        return 'derived', row['unit']
    raise ValueError('unfrozen_study_metric:' + name)


def _iteration_span(receipt, spec, name, final):
    """Use one complete, uninterrupted terminal window from the last stage."""
    size = spec['solution']['stages'][-1]['monitor']['window']
    stages = receipt.get('stages')
    if (not isinstance(stages, list) or not stages or not isinstance(stages[-1], dict)
            or len(stages) != len(spec['solution']['stages'])):
        return None
    batches = stages[-1].get('batches')
    if type(size) is not int or size < 1 or not isinstance(batches, list) or len(batches) < size:
        return None
    differences = []
    for index, batch in enumerate(batches[-size:]):
        if not isinstance(batch, dict) or batch.get('decision') == 'recover' or (index and batch.get('window_reset')):
            return None
        values = batch.get('observables')
        if not isinstance(values, dict) or not is_finite_number(values.get(name)):
            return None
        differences.append(abs(values[name] - final))
    span = max(differences)
    return span if is_finite_number(span) else None


def _run_observation(run, name):
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok'] or not integrity.get('spec'):
        raise ValueError('unverified_spec_snapshot')
    spec = integrity['spec']
    check = evidence_check(store, spec)
    if check['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('unqualified_run_evidence:' + check.get('reason', check['verdict']))
    receipt, source = verified_solution(store, verify_fields=True)
    values = check['regional']['observables']
    field, unit = _metric_lookup(spec, name)
    if name in spec['metrics']:
        metric = spec['metrics'][name]
        if metric['scope'] == 'region' and metric['field'] in (
            'temperature_k', 'volume_m3', 'source_power_w', 'temperature_integral_k_m3'
        ):
            role = metric['role']
            row = check['regional']['regions'][role]
            field_map = {'min':'min_k', 'max':'max_k', 'volume_average':'volume_average_k',
                         'integral':'volume_m3' if metric['field'] == 'volume_m3' else 'volume_average_k'}
            if metric['field'] == 'source_power_w':
                value = check['regional']['source_power_w'][role]
            elif metric['field'] == 'temperature_integral_k_m3':
                value = row['volume_average_k'] * row['volume_m3']
            else:
                value = row[field_map[metric['reduction']]]
            if not math.isclose(value, values[name], rel_tol=1e-9, abs_tol=1e-12):
                raise ValueError('region_metric_replay_mismatch:' + name)
        else:
            value = values[name]
    else:
        value = values[name]
    if not is_finite_number(value):
        raise ValueError('nonfinite_study_value')
    # Effective representative spacing h proportional to (volume / cells)^(1/d).
    volume_sum = sum(row['volume_m3'] for row in check['regional']['regions'].values())
    cells = receipt['pair']['cell_count']
    dim = spec['source']['dimension']
    h = (volume_sum / cells) ** (1.0 / dim) if volume_sum > 0 else (1.0 / cells) ** (1.0 / dim)
    tx = next(row for row in store.list_transactions() if row['tx_id'] == source['tx_id'])
    span = _iteration_span(receipt, spec, name, value)
    # Zone numbers may change after remeshing. Roles and their named targets must agree.
    zones = {role: binding['zone'] for role, binding in spec.get('bindings', {}).items()}
    signature = dict(dimension=dim, physics=spec['physics'], materials=spec['materials'],
                     regions=spec['regions'], region_bindings=spec['region_bindings'],
                     interfaces=spec['interfaces'], interface_bindings=spec['interface_bindings'],
                     boundaries=spec['boundaries'], bindings=zones, sources=spec.get('sources'),
                     metrics=spec['metrics'], periodic_pairs=spec.get('periodic_pairs'),
                     named_expressions=spec.get('named_expressions'), udf=spec.get('udf'),
                     porous=spec.get('porous'), engineering=spec.get('engineering'),
                     source=dict(dimension=dim, planar_depth_m=spec['source'].get('planar_depth_m')),
                     metric=name, field=field, unit=unit)
    return dict(run_dir=str(run.resolve()), run_id=store.get_run_meta(flush_projections=False)['run_id'],
                tx_id=source['tx_id'], receipt_sha256=source['receipt_sha256'],
                cas_sha256=receipt['cas_sha256'], dat_sha256=receipt['dat_sha256'],
                cells=cells, h_m=h, value=value, unit=unit, field=field,
                iteration_range=span, iteration_ok=span is not None, signature=signature, tx_preview=tx['preview_sha256'])


def three_mesh_gci(runs, metric, *, gci_limit_pct=5.0, min_ratio=1.1, max_iteration_fraction=.25):
    """Order three cold verified regional runs coarse to fine by cell count.

    Never sorts an arbitrary collection when sizes are insufficiently separated.
    """
    if len(runs) != 3 or gci_limit_pct <= 0 or min_ratio <= 1 or not 0 < max_iteration_fraction < 1:
        raise ValueError('Three explicit runs and positive GCI thresholds required')
    rows = [_run_observation(Path(run), metric) for run in runs]
    if len({json.dumps(r['signature'], sort_keys=True) for r in rows}) != 1:
        raise ValueError('incompatible_physics_or_metric_across_grids')
    rows.sort(key=lambda row: row['cells'])
    if len({r['cells'] for r in rows}) != 3 or not (rows[0]['h_m'] > rows[1]['h_m'] > rows[2]['h_m'] > 0):
        raise ValueError('non_monotone_mesh_sizes')
    values = [r['value'] for r in rows]
    h = [r['h_m'] for r in rows]
    r21, r32 = h[1] / h[2], h[0] / h[1]
    result = dict(coarse_to_fine=rows, r21=r21, r32=r32, h_m=h, values=values,
                  mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, meets_limit=None)
    if min(r21, r32) < min_ratio:
        return dict(result, reason='insufficient_refinement_ratio')
    if any(r.get('iteration_ok') is not True or not is_finite_number(r.get('iteration_range'))
           or r['iteration_range'] < 0 for r in rows):
        return dict(result, reason='missing_iteration_evidence')
    result['sequence'] = classify_gci_sequence(values[0], values[1], values[2])
    pairs = evaluate_gci_iteration_pairs(
        values, [r['iteration_range'] for r in rows], max_iteration_fraction,
        index_key='pair', allowed_key='allowed_change',
    )
    result['iteration_pairs'] = pairs
    if not all(p['resolved'] for p in pairs):
        return dict(result, reason='iteration_scatter_dominates_grid_change')
    try:
        grid = compute_gci(values[0], values[1], values[2], r21, r32)
    except (OverflowError, ZeroDivisionError):
        return dict(result, reason='ill_conditioned_order')
    if grid['mode'] != 'gci_valid':
        grid.pop('phi_ext_21', None)
        return dict(result, **grid)
    fine = grid['gci_fine_pct'] <= gci_limit_pct
    medium = grid['gci_medium_pct'] <= gci_limit_pct
    return dict(result, **grid, meets_limit=fine and medium, fine_meets_limit=fine, medium_meets_limit=medium,
                gci_limit_pct=gci_limit_pct, grid_indices_order='rows_are_sorted_by_increasing_cell_count')


def independent_validation(expected, *, theory=True):
    """Compare frozen theory or experimental records against verified Run values."""
    results = []
    for row in expected:
        obs = _run_observation(Path(row['run']), row['metric'])
        if obs['unit'] != row['unit']:
            raise ValueError('validation_unit_mismatch:' + row['metric'])
        target = row['target']
        if not isinstance(target, (int, float)) or not math.isfinite(target):
            raise ValueError('Invalid external target')
        absolute, relative = row.get('abs_tol', 0.), row.get('rel_tol', 0.)
        if (not isinstance(absolute, (int, float)) or not isinstance(relative, (int, float))
                or not math.isfinite(absolute) or not math.isfinite(relative) or min(absolute, relative) < 0
                or not (absolute or relative)):
            raise ValueError('Positive finite validation tolerances required')
        tolerance = max(absolute, relative * abs(target))
        diff = abs(obs['value'] - target)
        results.append(dict(metric=row['metric'], run_id=obs['run_id'], unit=row['unit'], simulated=obs['value'],
                            reference=target, source_type=row['source_type'], abs_error=diff,
                            rel_error=diff / abs(target) if target else None, tolerance=tolerance, ok=diff <= tolerance))
    passed = bool(results) and all(r['ok'] for r in results)
    field = [r for r in results if r['source_type'] == 'experiment']
    return dict(verdict=MECHANICAL_MAX_VERDICT.value if passed else Verdict.FAIL.value, checks=results,
                credibility_level=2 if not field else 3, max_verdict=MECHANICAL_MAX_VERDICT.value,
                limitation=None if field else '无现场实验数据，验证等级封顶 Level 2，仅限理论解或基准文献对照。')


def validate_registered(study, document_path, *, sha256=None, gci_limit_pct=5.0):
    """Public offline entry used by CLI; reads a registered comparison specification."""
    path = resolve_confined_path(document_path, [Path(study).resolve().parent.parent] if 'runs' in Path(study).parts
                                  else [Path(study).resolve()], must_exist=True)
    digest = sha256_file(path)
    if sha256 is not None and digest != sha256:
        raise ValueError('study_validation_document_changed')
    spec = json.loads(path.read_bytes(), object_pairs_hook=_unique_fields)
    kind = spec['kind']
    if kind == 'gci':
        result = three_mesh_gci(spec['runs'], spec['metric'], gci_limit_pct=gci_limit_pct,
                                min_ratio=spec.get('min_ratio', 1.1),
                                max_iteration_fraction=spec.get('max_iteration_fraction', .25))
    elif kind == 'validation':
        result = independent_validation(spec['checks'], theory=spec.get('theory', True))
    else:
        raise ValueError('Unknown validation kind: ' + kind)
    return dict(result, document_sha256=digest, document=str(path.resolve()), runs_mutated=False)
