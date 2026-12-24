"""Public 3-D regional qualification cases. No live solver or approval on preparation."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from itertools import product
import json
import math
from pathlib import Path
import tempfile

import numpy as np

from demo.regional_runs import prepare, submission_context, submit
from demo.tier_b_inputs import _quantity, write_blocks
from demo.tier_b_live import ROOT, _call
from omp_platform.meshing.h5_audit import evaluate_mesh_quality
from omp_platform.post.regional_reference import assess, benchmark_inputs
from omp_platform.project import init_project, register_input_file
from pyfluent_mcp_compat.server import OmpMcpServer


@dataclass(frozen=True)
class Layer:
    name: str
    thickness: float
    conductivity: float
    power_w: float = 0.
    inlet_k: float | None = None


@dataclass(frozen=True)
class Stack:
    layers: tuple[Layer, ...]
    # One tuple per junction, with one resistance per equal-width strip.
    junctions: tuple[tuple[float, ...], ...]
    lower_k: float | None = None
    upper_k: float | None = None
    length: float = .04
    width: float = .008
    speed: float = .2


CASES = {
    'a': Stack((Layer('hot', .004, 10.), Layer('cold', .004, 20.)), ((.002,),), 320., 295.),
    'b': Stack((Layer('stream', .008, .026, inlet_k=300.), Layer('plate', .004, 20., .04)), ((.0002,),)),
    'c': Stack((Layer('lower', .004, 10.), Layer('upper', .004, 20.)), ((.001, .004),), 320., 295.),
    'd': Stack((Layer('first', .004, 12., .6), Layer('second', .004, 8., .4), Layer('sink', .004, 20.)),
               ((.001,), (.002,)), upper_k=295.),
    'e': Stack((Layer('warm', .008, .026, inlet_k=320.), Layer('partition', .004, 5.),
                Layer('cool', .008, .026, inlet_k=290.)), ((.0002,), (.0005,))),
}


def _classify(label, below, above, fluid, nz):
    def face(pos, axis, sign):
        if axis == 1:
            bands = below if sign < 0 else above
            if bands:
                return bands[pos[2] * len(bands) // nz]
        if axis == 0 and fluid:
            return label + ('-in' if sign < 0 else '-out')
        return label + '-shell'
    return face


def _metric(scope, role, field, reduction, tol, **kwargs):
    return dict(scope=scope, role=role, field=field, reduction=reduction, absolute_tol=tol, relative_tol=0., **kwargs)


def _build(stack, path):
    """Build along y; flows run along x. Adjacent layers have different x subdivisions."""
    layers = stack.layers
    if len(stack.junctions) != len(layers)-1 or not all(stack.junctions):
        raise ValueError('Each layer junction requires at least one contact')
    nz = math.lcm(8, *(len(r) for r in stack.junctions))
    area = stack.length * stack.width
    materials, regions, boundaries, interfaces, sources, metrics = {}, {}, {}, {}, {}, {}
    below, above = [[] for _ in layers], [[] for _ in layers]
    zones, blocks = {}, []
    reference = dict(volumes_m3={}, areas_m2={}, source_w={}, streams={}, duty_w={}, ordered_duty=[],
                     abs_tol_w=1.e-4, rel_tol=.005, outlet_tol_k=.1)
    for i, resistances in enumerate(stack.junctions):
        for j, resistance in enumerate(resistances):
            role = f'bond-{i+1}-{j+1}'
            a, b = role+'-a', role+'-b'
            above[i].append(a)
            below[i+1].append(b)
            zones[a] = zones[b] = 'wall'
            interfaces[role] = dict(kind='thermal-contact', region_a=layers[i].name, region_b=layers[i+1].name,
                                    zone=a, shadow_zone=b, connection='nonconformal', contact_resistance_m2_k_w=resistance)
            metrics[role] = _metric('interface', role, 'heat_rate_w', 'integral', 1.e-5)
            reference['areas_m2'][role] = area / len(resistances)
    y = 0.
    aspect, min_volume = 1., math.inf
    for i, layer in enumerate(layers):
        name = layer.name
        fluid = layer.inlet_k is not None
        kind = 'fluid' if fluid else 'solid'
        volume = layer.thickness * area
        reference['volumes_m3'][name] = volume
        reference['source_w'][name] = layer.power_w
        regions[name] = dict(kind=kind, zone='zone-'+name, material=name)
        mat = dict(kind=kind, name='mat-'+name, thermal_conductivity_w_m_k=layer.conductivity)
        materials[name] = mat
        if fluid:
            mat.update(density_kg_m3=1.2, specific_heat_j_kg_k=1005., viscosity_pa_s=1.8e-5)
            inlet, outlet = name+'-in', name+'-out'
            boundaries[inlet] = dict(kind='velocity-inlet', region=name, zone=inlet,
                                     velocity_m_s=stack.speed, temperature_k=layer.inlet_k)
            boundaries[outlet] = dict(kind='pressure-outlet', region=name, zone=outlet,
                                      gauge_pressure=_quantity(0., 'Pa'), temperature_k=layer.inlet_k)
            metrics[name+'-dp'] = _metric('boundary', inlet, 'pressure_pa', 'area_average', 1.e-4, reference_role=outlet)
            metrics[name+'-tout'] = _metric('boundary', outlet, 'temperature_k', 'mass_weighted_average', .001)
            mdot = mat['density_kg_m3'] * stack.speed * stack.width * layer.thickness
            reference['streams'][name] = dict(inlet_k=layer.inlet_k, mass_kg_s=mdot,
                                              capacity_w_k=mdot * mat['specific_heat_j_kg_k'])
        else:
            mat.update(density_kg_m3=2700., specific_heat_j_kg_k=900.)
            metrics[name+'-peak'] = _metric('region', name, 'temperature_k', 'max', .001)
        if layer.power_w:
            sources['heater-'+name] = dict(kind='energy', region=name, power_density_w_m3=layer.power_w / volume)
        shell = name+'-shell'
        boundaries[shell] = dict(kind='wall', region=name, zone=shell, heat_flux_w_m2=0.)
        for bands, temp, end in ((below[i], stack.lower_k, 'bottom'), (above[i], stack.upper_k, 'top')):
            if not bands and temp is not None:
                bands.append(end)
                boundaries[end] = dict(kind='wall', region=name, zone=end, temperature_k=temp)
        shape = (24 + 3*(i % 2), 8 if fluid else 4, nz)
        axes = (np.linspace(0., stack.length, shape[0]+1), np.linspace(y, y+layer.thickness, shape[1]+1),
                np.linspace(0., stack.width, shape[2]+1))
        y += layer.thickness
        widths = [np.diff(axis) for axis in axes]
        if any(not np.isfinite(w).all() or w.min() <= 0 for w in widths):
            raise ValueError('Invalid block dimensions')
        min_volume = min(min_volume, math.prod(float(w.min()) for w in widths))
        aspect = max(aspect, max(float(w.max()) for w in widths) / min(float(w.min()) for w in widths))
        blocks.append((regions[name]['zone'], kind, axes, product(*(range(n) for n in shape)),
                       _classify(name, below[i], above[i], fluid, nz)))
    zones.update({name: bc['kind'] for name, bc in boundaries.items()})
    count = write_blocks(path, blocks, zones)
    # Exact for positive Cartesian tensor products, not native Fluent quality observations.
    quality = dict(min_cell_volume=min_volume, max_aspect_ratio=aspect, min_orthogonal_quality=1., max_skewness=0.)
    if evaluate_mesh_quality(quality, profile='laminar-channel')['overall_verdict'] != 'EVIDENCE-COMPLETE':
        raise ValueError('Cartesian mesh quality rejected')
    reference['cartesian_geometry'] = quality
    streams = reference['streams']
    if not streams and stack.lower_k is not None and stack.upper_k is not None and not sources:
        if all(len(r) == 1 for r in stack.junctions):
            resistance = sum(l.thickness / l.conductivity for l in layers) + sum(r[0] for r in stack.junctions)
            reference['duty_w'] = dict.fromkeys(interfaces, area * (stack.lower_k - stack.upper_k) / resistance)
        else:
            # Lateral conduction couples strips: do not apply a one-dimensional resistor formula per strip.
            reference['ordered_duty'] = sorted(interfaces, key=lambda k: interfaces[k]['contact_resistance_m2_k_w'])
    elif stack.lower_k is None and len(streams) <= 1:
        for key, contact in interfaces.items():
            index = next(i for i, l in enumerate(layers) if l.name == contact['region_a'])
            if streams:
                reference['duty_w'][key] = -sum(l.power_w for l in layers[index+1:])
            else:
                reference['duty_w'][key] = sum(l.power_w for l in layers[:index+1])
    physics = dict(solver='conduction', time_mode='steady', energy=True)
    limits = dict(energy_balance_abs_tol_w=reference['abs_tol_w'])
    if streams:
        reference['stream_basis'] = 'uniform-cartesian-inlet-conduction'
        physics.update(solver='pressure-based', turbulence='laminar', operating_pressure_pa=101325.)
        limits['mass_balance_rel_tol'] = .001
    spec = dict(schema_version=3, execution='regional_solve', origin='3D Cartesian thermal qualification', confirmed=True,
                physics=physics, materials=materials, regions=regions, interfaces=interfaces, sources=sources,
                boundaries=boundaries, metrics=metrics, acceptance=limits, characteristic_length=_quantity(stack.width, 'm'),
                resources=dict(max_cores=1, max_ram_gb=2., min_free_disk_gb=1., max_wall_seconds=900),
                solution=dict(initialization='hybrid' if streams else 'standard', residual_criteria={'energy': 1.e-10},
                              stages=[dict(iterations=600, monitor=dict(batch_iterations=10, min_span_iterations=50,
                                                                      window=2, consecutive=3))]))
    return spec, count, reference


def project_for(root, key, prompt):
    project = Path(init_project(root, 'regional-'+key, physics_regime='steady-thermal')['project_dir'])
    path = project/'work/geometry/grid.msh'
    spec, count, ref = _build(CASES[key], path)
    entry = register_input_file(project, path)
    spec['source'] = dict(kind='mesh', dimension=3, coord_unit='m', cell_count=count,
                          rel_path=entry['rel_path'], sha256=entry['sha256'])
    register_input_file(project, prompt, category='prompts')
    expected = project/'work/expected.json'
    expected.write_text(json.dumps(ref, indent=2, allow_nan=False), encoding='utf-8')
    register_input_file(project, expected, category='reference')
    (project/'project.json').write_text(json.dumps(spec, indent=2, allow_nan=False), encoding='utf-8')
    return project


def submit_batch(paths):
    """Preflight the explicit list before any enqueue. Recheck authority on each submit."""
    runs = [path.resolve(strict=True) for path in paths]
    if not runs or len(set(runs)) != len(runs):
        raise ValueError('Supply distinct benchmark Run paths')
    for run in runs:
        submission_context(run)
        benchmark_inputs(run)
    for run in runs:
        flux = submit(run)
        if flux['overall_verdict'] != 'EVIDENCE-COMPLETE':
            yield dict(run_dir=str(run), verdict=flux['overall_verdict'], reason=flux.get('reason', 'Flux audit failed'))
            return
        result = assess(run)
        yield result
        if result['verdict'] != 'EVIDENCE-COMPLETE':
            return


def prepare_suite(root, keys, prompt):
    output = []
    for key in keys:
        project = project_for(root, key, prompt)
        pending = prepare(project)
        server = OmpMcpServer(allowed_roots=[project], backend_mode='pyfluent')
        args = dict(run_dir=pending['run_dir'])
        phase = _call(server, 'set_workflow_phase', **args, layer='solve')
        preview = _call(server, 'cfd_transaction', **args, dry_run=True, patch={'solve_spec': True})
        ref = json.loads((project/'inputs/reference/expected.json').read_bytes())
        spec = json.loads((project/'project.json').read_bytes())
        output.append(dict(case=key, **pending, cells=spec['source']['cell_count'],
                           preview_sha256=preview['preview_sha256'], unverified=preview['context']['unverified_operations'],
                           memory=[x['id'] for x in phase['memory'].get('items', [])],
                           quality=ref['cartesian_geometry'], expected_w=ref['duty_w']))
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', nargs='+', choices=CASES)
    mode.add_argument('--assess', type=Path, metavar='RUN')
    mode.add_argument('--submit', type=Path, nargs='+', metavar='RUN', help='Run independently approved benchmarks in order')
    parser.add_argument('--prompt', type=Path, help='Original task file to register for each new project')
    args = parser.parse_args()
    if args.prepare:
        if not args.prompt or not args.prompt.is_file() or len(set(args.prepare)) != len(args.prepare):
            parser.error('Supply --prompt and distinct case keys')
        output = ROOT/'.runs'
        output.mkdir(exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='regional-3d-', dir=output))
        result = prepare_suite(root, args.prepare, args.prompt)
        commands = root/'review.txt'
        commands.write_text('\n'.join(f"{r['case'].upper()}  {r['approval_command']}" for r in result) + '\n', encoding='utf-8')
        print(json.dumps(dict(review=str(commands), runs=result), indent=2, allow_nan=False))
    else:
        try:
            results = submit_batch(args.submit) if args.submit else [assess(args.assess.resolve(strict=True))]
            for result in results:
                print(json.dumps(result, indent=2, allow_nan=False), flush=True)
                if result['verdict'] != 'EVIDENCE-COMPLETE':
                    raise SystemExit(1)
        except (ValueError, FileNotFoundError) as exc:
            parser.error(str(exc))
