"""Prepare an isothermal, unit-depth channel Run from an unlabelled SI or mm contour."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from omp_platform.meshing.channel import Contour, FlowRequest, identify_channel, write_channel_mesh
from omp_platform.project import init_project, init_project_run, register_input_file, validate_project_slug
from omp_platform.security import atomic_write_text
from omp_platform.store import sha256_file
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.spec_compiler import _unique_fields


def specification(request, channel, source, resources, iterations):
    depth = dict(value=1., unit='m', origin='Planar unit depth', confirmed=True)
    taps = {name: dict(kind='surface', interior_zone=zone, field='pressure_pa', reduction='area_average',
                       absolute_tol=1.e-7, relative_tol=1.e-5)
            for name, zone in [('p_up', 'upstream'), ('p_down', 'downstream')]}
    return dict(schema_version=2, source=dict(source, kind='mesh', dimension=2, coord_unit='m',
                planar_depth=depth, reference_depth=depth), confirmed=True, origin='Prescribed laminar channel benchmark',
                physics=dict(time_mode='steady', solver='pressure-based', two_dim_space='planar',
                             turbulence='laminar', energy=False, operating_pressure_pa=101325.),
                materials=dict(liquid=dict(name='liquid', density_kg_m3=request.density_kg_m3,
                                           viscosity_pa_s=request.viscosity_pa_s)),
                regions=dict(passage='liquid'),
                boundaries=dict(inlet=dict(kind='velocity-inlet', zone='feed', velocity_m_s=request.velocity_m_s),
                                outlet=dict(kind='pressure-outlet', zone='discharge', gauge_pressure=dict(
                                    value=0., unit='Pa', origin='Gauge reference', confirmed=True)),
                                wall=dict(kind='wall', zone='walls')),
                characteristic_length=dict(value=channel['width_m'], unit='m', origin='Inlet gap', confirmed=True),
                measurements=taps,
                solution=dict(initialization='hybrid', coupling='Coupled', pseudo_time_method='off',
                              residual_criteria=dict.fromkeys(['continuity','x-velocity','y-velocity'], 1.e-6),
                              stages=[dict(iterations=iterations,
                                           discretization=dict(mom='second-order-upwind', pressure='second-order'),
                                           monitor=dict(batch_iterations=10, min_span_iterations=50, consecutive=3,
                                                        window=2, relative_tol=1.e-5))]),
                acceptance=dict(mass_balance_rel_tol=1.e-5), resources=resources)


def prepare(contour, request_file, prompt, output, *, transverse, refinement, max_cells, resources, iterations, run_id):
    output = output.resolve()
    slug = validate_project_slug(output.name)
    if output.exists() or 'inputs' in (s.lower() for s in output.parts):
        raise ValueError('expected_new_project_outside_inputs')
    inputs = [contour, request_file, prompt]
    shape_bytes, request_bytes = contour.read_bytes(), request_file.read_bytes()
    hashes = [hashlib.sha256(data).hexdigest() for data in (shape_bytes, request_bytes)] + [sha256_file(prompt)]
    shape = Contour.model_validate(json.loads(shape_bytes, object_pairs_hook=_unique_fields))
    request = FlowRequest.model_validate(json.loads(request_bytes, object_pairs_hook=_unique_fields))
    channel = identify_channel(shape, request)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.channel-') as temp:
        work = Path(temp)
        mesh = work/'passage.msh'
        grid = write_channel_mesh(mesh, channel, transverse=transverse, refinement=refinement, max_cells=max_cells)
        record = dict(channel=channel, grid=grid, mesh_sha256=sha256_file(mesh),
                      inlet_re=request.velocity_m_s*channel['width_m']*request.density_kg_m3/request.viscosity_pa_s)
        plan = work/'discretization.json'
        plan.write_text(json.dumps(record, indent=2, allow_nan=False), encoding='utf8')
        project = Path(init_project(work, slug, title='Planar internal flow', physics_regime='steady-internal')['project_dir'])
        for src, sha, category, name in zip(inputs, hashes, ['reference','prompts','prompts'],
                                            ['contour.json','request.json',None], strict=True):
            if register_input_file(project, src, category=category, target_name=name)['sha256'] != sha:
                raise ValueError('input_changed_during_meshing')
        register_input_file(project, plan, category='reference')
        entry = register_input_file(project, mesh)
        source = dict(rel_path=entry['rel_path'], sha256=entry['sha256'], cell_count=grid['cell_count'])
        raw = specification(request, channel, source, resources, iterations)
        normalize_project(raw)
        atomic_write_text(project/'project.json', json.dumps(raw, indent=2, allow_nan=False))
        project.rename(output)
    run = init_project_run(output, decision='Verify pressure drop and grid convergence', run_id=run_id)
    return dict(run_dir=run['run_dir'], **record)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('contour', 'request_file', 'prompt', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--run-id', required=True)
    for name in ('transverse', 'refinement', 'max-cells', 'iterations', 'max-wall-seconds'):
        parser.add_argument('--'+name, type=int, required=True)
    parser.add_argument('--max-cores', type=int, default=4)
    parser.add_argument('--max-ram-gb', type=float, required=True)
    parser.add_argument('--min-free-disk-gb', type=float, required=True)
    args = vars(parser.parse_args())
    if args['max_cores'] < 1:
        parser.error('--max-cores must be positive')
    args['resources'] = {k: args.pop(k) for k in ('max_cores', 'max_wall_seconds', 'max_ram_gb', 'min_free_disk_gb')}
    print(json.dumps(prepare(**args), indent=2))
