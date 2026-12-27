"""Freeze a generated SI mesh and its recipe as a three-dimensional steady SST project."""
import json
from pathlib import Path
import tempfile

from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.security import atomic_write_text
from omp_platform.store import sha256_file
from omp_platform.tx.simulation_spec import normalize_project


def sst_spec(source, recipe, grid, *, resources):
    rho, mu = recipe['density_kg_m3'], recipe['viscosity_pa_s']
    boundaries = {'wall': dict(kind='wall', zone='walls')}
    for zone, speed in recipe['inlets'].items():
        boundaries[zone] = dict(kind='velocity-inlet', zone=zone, velocity_m_s=speed,
                                turbulence_intensity=recipe['intensity'], viscosity_ratio=recipe['viscosity_ratio'])
    for zone, pressure in recipe['outlets'].items():
        if zone in boundaries:
            raise ValueError('duplicate_port_role')
        boundaries[zone] = dict(kind='pressure-outlet', zone=zone, gauge_pressure=dict(
            value=pressure, unit='Pa', origin='Specified pressure reference', confirmed=True),
            turbulence_intensity=recipe['intensity'], viscosity_ratio=recipe['viscosity_ratio'])
    measurements = {zone: dict(kind='surface', interior_zone=zone, field='pressure_pa',
                               reduction='area_average', absolute_tol=1e-6, relative_tol=1e-4)
                    for zone in grid.get('taps_m', {})}
    equations = ['continuity', 'x-velocity', 'y-velocity', 'z-velocity', 'k', 'omega']
    schemes = dict.fromkeys(['mom', 'k', 'omega'], 'second-order-upwind')
    schemes['pressure'] = 'second-order'
    controls = {}
    if recipe.get('courant_number') is not None:
        controls['courant_number'] = recipe['courant_number']
    stage = dict(iterations=recipe['iterations'], discretization=schemes,
                 monitor=dict(batch_iterations=10, min_span_iterations=50, consecutive=3, window=2, relative_tol=.001))
    if recipe.get('relaxation') is not None:
        stage['relaxation'] = recipe['relaxation']
    if controls and recipe.get('coupling', 'Coupled') != 'Coupled':
        raise ValueError('flow_courant_number_requires_coupled')
    return dict(schema_version=2, source=dict(source, kind='mesh', dimension=3, coord_unit='m'),
                confirmed=True, origin='Registered constant-property internal flow',
                physics=dict(time_mode='steady', solver='pressure-based', turbulence='sst-k-omega',
                             energy=False, operating_pressure_pa=101325.),
                materials=dict(medium=dict(name='medium', density_kg_m3=rho, viscosity_pa_s=mu)),
                regions=dict(passage='medium'), boundaries=boundaries,
                characteristic_length=dict(value=recipe['diameter_m'], unit='m',
                                           origin='Reference inlet diameter', confirmed=True),
                measurements=measurements,
                solution=dict(initialization='hybrid', coupling=recipe.get('coupling','Coupled'), pseudo_time_method='off', **controls,
                              residual_criteria=dict.fromkeys(equations, recipe['residual_limit']),
                              stages=[stage]),
                acceptance=dict(mass_balance_rel_tol=.001), resources=resources)


def register_flow(output, mesh, recipe, grid, resources, files):
    output = output.resolve()
    if output.exists() or 'inputs' in (s.lower() for s in output.parts):
        raise ValueError('expected_new_project_outside_inputs')
    source = dict(rel_path='inputs/geometry/'+mesh.name, sha256=sha256_file(mesh), cell_count=grid['cell_count'])
    raw = sst_spec(source, recipe, grid, resources=resources)
    normalize_project(raw)
    record = dict(recipe=recipe, grid=grid, mesh_sha256=source['sha256'])
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.flow-') as tmp:
        # A reused mesh may live under immutable inputs. Stage the new recipe separately.
        plan = Path(tmp)/'discretization.json'
        with plan.open('x', encoding='utf8') as stream:
            json.dump(record, stream, indent=2, allow_nan=False)
        project = Path(init_project(Path(tmp), output.name, title='3D internal flow',
                                physics_regime='steady-internal')['project_dir'])
        for src, category, expected in [*files, (mesh, 'geometry', source['sha256']), (plan, 'reference', sha256_file(plan))]:
            if register_input_file(project, src, category=category)['sha256'] != expected:
                raise ValueError('input_changed_during_meshing')
        atomic_write_text(project/'project.json', json.dumps(raw, indent=2, allow_nan=False))
        project.rename(output)
    return init_project_run(output, decision='Verify flow split, friction and near-wall resolution', run_id=output.name)
