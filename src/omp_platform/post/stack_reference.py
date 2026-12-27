"""Read-only scoring of separately committed, independent thermal references."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from pydantic import PositiveFloat

from ..meshing.thermal_stack import StackRequest
from ..project.manager import verify_live_project
from ..security import resolve_confined_path
from ..store import RunStore
from ..tx import compute_preview_sha256
from ..tx.case_spec_ir import is_finite_number
from ..tx.spec_compiler import _unique_fields
from ..tx.spec_fields import _Strict
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .regional_reference import compare
from .solve_evidence import evidence_check


class StackReference(_Strict):
    area_m2: PositiveFloat
    volumes_m3: list[PositiveFloat]
    heat_flow_w: PositiveFloat
    mean_temperatures_k: list[PositiveFloat]
    interface_temperature_k: PositiveFloat | list[PositiveFloat]


def compare_stack(spec, report, expected):
    """Evaluate signed heat transfer, both sides of each contact and every layer."""
    ref = StackReference.model_validate(expected)
    n = len(spec['regions'])
    temps = ref.interface_temperature_k
    if isinstance(temps, float):
        temps = [temps]
    if (n < 2 or len(temps) != n-1 or len(ref.volumes_m3) != n or len(ref.mean_temperatures_k) != n
            or set(spec['regions']) != {f'layer{i}' for i in range(n)}
            or set(spec['interfaces']) != {f'contact{i}' for i in range(1, n)}
            or any(r['kind'] != 'solid' for r in spec['regions'].values())):
        raise ValueError('incomplete_stack_reference')
    for i in range(1, n):
        contact = spec['interfaces'][f'contact{i}']
        if (contact['region_a'] != f'layer{i-1}' or contact['region_b'] != f'layer{i}'
                or contact['contact_resistance_m2_k_w'] != 0):
            raise ValueError('incompatible_stack_contact')
    benchmark = dict(areas_m2={k: ref.area_m2 for k in spec['interfaces']},
                     volumes_m3={f'layer{i}': v for i, v in enumerate(ref.volumes_m3)},
                     duty_w={k: ref.heat_flow_w for k in spec['interfaces']}, ordered_duty=[],
                     source_w={k: 0. for k in spec['regions']}, streams={},
                     abs_tol_w=0., rel_tol=.01, outlet_tol_k=.5)
    if any(not is_finite_number(report['interfaces'][role]['into_a_w']) for role in spec['interfaces']):
        raise ValueError('invalid_stack_measurement')
    checks = compare(spec, benchmark, report)
    if any(not is_finite_number(c['observed']) for c in checks.values()):
        raise ValueError('invalid_stack_measurement')
    for i, target in enumerate(ref.mean_temperatures_k):
        name = f'mean{i}'
        metric = spec['metrics'][name]
        if any(metric[k] != v for k, v in dict(scope='region', role=f'layer{i}', field='temperature_k',
                                                reduction='volume_average').items()):
            raise ValueError('unexpected_temperature_monitor')
        observed = report['observables'][name]
        if not is_finite_number(observed):
            raise ValueError('missing_volume_temperature')
        checks[name] = dict(observed=observed, expected=target, tolerance=.5, ok=abs(observed-target) <= .5)
    for i, target in enumerate(temps, 1):
        role = f'contact{i}'
        pair = report['interface_temperature_k'][role]
        for side in ('a', 'b'):
            for key, expected_value, tol in ((f'side_{side}_k', target, .5),
                                             (f'area_{side}_m2', ref.area_m2, ref.area_m2 * 1.e-6)):
                observed = pair[key]
                if not is_finite_number(observed):
                    raise ValueError('missing_interface_measurement')
                checks[role + ':' + key] = dict(observed=observed, expected=expected_value, tolerance=tol,
                                               ok=abs(observed-expected_value) <= tol)
    return checks


def _completed_job(store, anchor):
    """Bind the comparison to the live Worker and its original permission interval."""
    job = store.get_kv('solve_job')
    if not job or job['state'] != 'completed' or store.has_unresolved_transactions():
        raise ValueError('completed_stack_worker_required')
    method = store.qualification_method(job)
    if method not in ('oob-cli', 'oob-tty', 'oob-hmac-token'):
        raise ValueError('missing_stack_grant_provenance')
    txs = [t for t in store.list_transactions() if t['status'] == 'committed' and t['layer'] == 'solve']
    if len(txs) < 2 or json.loads(txs[0]['request_json']).get('operation') != 'setup':
        raise ValueError('missing_committed_regional_setup')
    tx = txs[-1]
    request = json.loads(tx['request_json'])
    ctx = request['context']
    host = ctx['capabilities']
    run_id = store.get_run_meta(flush_projections=False)['run_id']
    binding = dict(request, layer='solve', run_id=run_id, spec_sha256=anchor['spec_sha256'],
                   snapshot_sha256=anchor['snapshot_file_sha256'], backend='pyfluent-' + host['product_version'])
    if (tx['tx_id'] != job['detail'] or tx['idempotency_key'] != job['job_id']
            or tx['preview_sha256'] != job['preview_sha256'] or run_id != store.run_dir.name
            or compute_preview_sha256(binding) != tx['preview_sha256']
            or ctx.get('regional_setup') is not True or request['patch'] != {'solve_spec': True}
            or host['mode'] != 'solver' or host['dimension'] != 3):
        raise ValueError('stack_job_binding_mismatch')
    return dict(job_id=job['job_id'], tx_id=tx['tx_id'], approval_method=method,
                independent_approval=store.has_qualification_approval(job))


def _verify_stack_inputs(project, anchor, step_sha256, request_sha256):
    """Require the pinned STEP and request to describe the mesh and the frozen solve."""
    manifest = (project/'inputs/input_manifest.json').read_bytes()
    if hashlib.sha256(manifest).hexdigest() != anchor['input_manifest_sha256']:
        raise ValueError('stack_manifest_changed')
    entries = json.loads(manifest, object_pairs_hook=_unique_fields)['entries']

    def registered(category, *, digest=None, path=None):
        rows = [e for e in entries if e['category'] == category
                and (digest is None or e['sha256'] == digest) and (path is None or e['rel_path'] == path)]
        if len(rows) != 1:
            raise ValueError('held_out_input_mismatch')
        return rows[0]

    def read_json(row):
        path = resolve_confined_path(project/row['rel_path'], [project/'inputs'], must_exist=True)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError('held_out_input_changed')
        return json.loads(data, object_pairs_hook=_unique_fields)

    spec = anchor['spec']
    source = spec['source']
    registered('geometry', digest=step_sha256)
    registered('geometry', digest=source['sha256'], path=source['rel_path'])
    mesh = read_json(registered('reference', path='inputs/reference/regional-mesh.json'))
    if (source['kind'] != 'mesh' or mesh['input_sha256'] != step_sha256
            or mesh['mesh_sha256'] != source['sha256']):
        raise ValueError('stack_mesh_binding_mismatch')
    request = StackRequest.model_validate(read_json(registered('prompts', digest=request_sha256)))
    walls = spec['boundaries']
    selectors = mesh['recipe']['selectors']
    n = len(request.materials)
    if (spec['physics']['solver'] != 'conduction' or len(spec['regions']) != n
            or walls['hot']['temperature_k'] != request.hot_k or walls['cold']['temperature_k'] != request.cold_k
            or walls['hot']['region'] != 'layer0' or walls['cold']['region'] != f'layer{n-1}'):
        raise ValueError('stack_request_mismatch')
    for name, sign in (('hot', -1), ('cold', 1)):
        end, = selectors[name]
        delta = math.dist(end['normal'], [sign*x for x in request.direction])
        if not math.isfinite(delta) or delta > 2.e-6:
            raise ValueError('stack_direction_mismatch')
    for i, material in enumerate(request.materials):
        region = spec['regions'][f'layer{i}']
        k = spec['materials'][region['material']]['thermal_conductivity_w_m_k']
        if k != material.conductivity_w_m_k or walls[f'outer{i}']['heat_flux_w_m2'] != 0:
            raise ValueError('stack_material_or_wall_mismatch')


def assess_stack(run, reference_file, *, answer_sha256, step_sha256, request_sha256):
    """Require a verified final solution before opening the answer supplied by the custodian."""
    run = Path(run).resolve(strict=True)
    if not (run/'.evidence/state.db').is_file():
        raise ValueError('missing_run_store')
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    spec = anchor['spec']
    if spec.get('execution') != 'regional_solve':
        raise ValueError('expected_regional_solve')
    _verify_stack_inputs(run.parent.parent, anchor, step_sha256, request_sha256)
    job = _completed_job(store, anchor)
    evidence = evidence_check(store, spec)
    if evidence['verdict'] != MECHANICAL_MAX_VERDICT.value:
        return dict(verdict=evidence['verdict'], reason=evidence.get('reason'), answer_opened=False)
    if evidence['balance']['source']['tx_id'] != job['tx_id']:
        raise ValueError('stack_solution_changed')
    data = Path(reference_file).read_bytes()
    if hashlib.sha256(data).hexdigest() != answer_sha256:
        raise ValueError('independent_answer_mismatch')
    checks = compare_stack(spec, evidence['balance'], json.loads(data, object_pairs_hook=_unique_fields))
    passed = all(v['ok'] for v in checks.values())
    return dict(verdict=MECHANICAL_MAX_VERDICT.value if passed else Verdict.FAIL.value, answer_opened=True,
                job=job, answer_sha256=answer_sha256, checks=checks, snapshot_sha256=anchor['snapshot_file_sha256'])
