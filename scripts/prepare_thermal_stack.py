"""Offline STEP-to-Run preparation for constant-section solid conduction stacks."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from omp_platform.geometry.step_audit import audit_step_file
from omp_platform.meshing.regional import prepare_regional_mesh
from omp_platform.meshing.thermal_stack import StackRequest, stack_bindings
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.security import atomic_write_text
from omp_platform.store import sha256_file
from omp_platform.tx.spec_compiler import _unique_fields


def specification(source, request, bindings, *, divisions, max_cells, resources, iterations):
    """Compile a source specification and a separate, geometrically constrained mesh recipe."""
    n = len(request.materials)
    lengths = bindings['lengths_m']
    scale = min(*lengths, math.sqrt(bindings['area_m2']))
    if divisions < 2:
        raise ValueError('require_at_least_two_cells_per_layer')
    cfg = dict(max_size_m=scale/divisions, max_cells=max_cells, min_sicn=.1,
               tolerance=1.e-6, optimize_netgen=True,
               **{k: bindings[k] for k in ('volumes', 'selectors', 'remaining_walls')})
    spec = dict(schema_version=3, execution='regional_solve', confirmed=True,
                origin='Prescribed steady conduction verification problem', source=source,
                physics=dict(time_mode='steady', solver='conduction', energy=True),
                materials={}, regions={}, boundaries={}, interfaces={}, metrics={},
                characteristic_length=dict(value=math.fsum(lengths), unit='m', origin='SI STEP inspection', confirmed=True),
                solution=dict(initialization='standard', residual_criteria={'energy': 1.e-10},
                              stages=[dict(iterations=iterations, monitor=dict(batch_iterations=10,
                                           min_span_iterations=50, window=2, consecutive=3))]),
                acceptance=dict(energy_balance_abs_tol_w=1.e-4), resources=resources)
    for i, material in enumerate(request.materials):
        region, mat, wall = f'layer{i}', f'mat{i}', f'outer{i}'
        spec['materials'][mat] = dict(name=mat, kind='solid',
                                       thermal_conductivity_w_m_k=material.conductivity_w_m_k)
        spec['regions'][region] = dict(kind='solid', material=mat, zone=region)
        spec['boundaries'][wall] = dict(kind='wall', region=region, zone=wall, heat_flux_w_m2=0.)
        spec['metrics'][f'mean{i}'] = dict(scope='region', role=region, field='temperature_k',
                                          reduction='volume_average', absolute_tol=.001, relative_tol=0.)
        if i:
            link = f'contact{i}'
            spec['interfaces'][link] = dict(kind='thermal-contact', connection='nonconformal',
                                             region_a=f'layer{i-1}', region_b=region, zone=link+'a',
                                             shadow_zone=link+'b', contact_resistance_m2_k_w=0.)
            spec['metrics'][f'heat{i}'] = dict(scope='interface', role=link, field='heat_rate_w',
                                               reduction='integral', absolute_tol=1.e-5, relative_tol=.0001)
    for name, i, kelvin in [('hot', 0, request.hot_k), ('cold', n-1, request.cold_k)]:
        spec['boundaries'][name] = dict(kind='wall', region=f'layer{i}', zone=name, temperature_k=kelvin)
    return spec, cfg


def prepare(step, request_file, destination, *, divisions, max_cells, resources, iterations, run_id):
    """Create a new isolated project pair. Never touch the input files or authorize a solve."""
    request_bytes = request_file.read_bytes()
    request_sha = hashlib.sha256(request_bytes).hexdigest()
    request = StackRequest.model_validate(json.loads(request_bytes, object_pairs_hook=_unique_fields))
    step_sha = sha256_file(step)
    audit = audit_step_file(step)
    if audit['length_unit'] not in ('mm', 'm') or audit['sha256'] != step_sha:
        raise ValueError('unverified_step_source')
    destination.mkdir(parents=True, exist_ok=False)
    base = Path(init_project(destination, 'geometry', title='Conduction stack', physics_regime='steady-thermal')['project_dir'])
    entry = register_input_file(base, step)
    prompt = register_input_file(base, request_file, category='prompts')
    if entry['sha256'] != step_sha or prompt['sha256'] != request_sha:
        raise ValueError('input_changed')
    source = dict(kind='step', rel_path=entry['rel_path'], sha256=step_sha, dimension=3,
                  coord_unit=audit['length_unit'])
    atomic_write_text(base/'project.json', json.dumps(dict(schema_version=3, source=source)))
    inspection = prepare_regional_mesh(base, inspect=True)
    if inspection.get('sha256') != step_sha:
        raise ValueError('inspection_not_confirmed')
    bindings = stack_bindings(inspection, request)
    spec, recipe = specification(source, request, bindings, divisions=divisions, max_cells=max_cells,
                                 resources=resources, iterations=iterations)
    path = destination/'recipe.json'
    for target, value in [(destination/'geometry.json', inspection), (base/'project.json', spec), (path, recipe)]:
        atomic_write_text(target, json.dumps(value, indent=2, allow_nan=False))
    result = prepare_regional_mesh(base, recipe_path=path, child='meshed')
    if result.get('status') != 'ok':
        raise ValueError('mesh_unavailable')
    child = Path(result['project_dir'])
    run = init_project_run(child, decision='Validate thermal stack against independently held reference', run_id=run_id)
    summary = dict(run_dir=run['run_dir'], source_sha256=step_sha, request_sha256=request_sha,
                   recipe_sha256=sha256_file(path), mesh=result['mesh'], regions=result['regions'],
                   native_quality=result['native_quality'])
    atomic_write_text(destination/'prepared.json', json.dumps(summary, indent=2, allow_nan=False))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step', type=Path)
    parser.add_argument('request', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--divisions', type=int, required=True)
    parser.add_argument('--max-cells', type=int, required=True)
    parser.add_argument('--iterations', type=int, required=True)
    parser.add_argument('--max-cores', type=int, default=4)
    parser.add_argument('--max-ram-gb', type=float, required=True)
    parser.add_argument('--max-wall-seconds', type=int, required=True)
    parser.add_argument('--min-free-disk-gb', type=float, required=True)
    args = parser.parse_args()
    if args.max_cores < 1:
        parser.error('--max-cores must be positive')
    limits = dict(max_cores=args.max_cores, max_ram_gb=args.max_ram_gb, max_wall_seconds=args.max_wall_seconds,
                  min_free_disk_gb=args.min_free_disk_gb)
    print(json.dumps(prepare(args.step, args.request, args.destination, divisions=args.divisions,
                             max_cells=args.max_cells, resources=limits, iterations=args.iterations,
                             run_id=args.run_id), indent=2))
