"""Prepare independent, general P1 live-qualification Runs.

Run branches never warm-start from each other. GCI variants vary only grid cell
count and depth/thickness physical parameters. Never approves grants.
"""
import argparse
import json
from pathlib import Path
import tempfile

from omp_platform.meshing.planar import prepare_planar
from omp_platform.post.regional_reference import benchmark_inputs
from omp_platform.project import register_input_file
from omp_platform.store import sha256_file
from pyfluent_mcp_compat.server import OmpMcpServer
from demo.regional_runs import prepare
from demo.tier_b_live import _call


def _q(value, unit='m'):
    return dict(value=value, unit=unit, confirmed=True, origin='Analytic benchmark')


def _m(scope, role, field, reduction, tol, **extra):
    base = dict(scope=scope, role=role, field=field, reduction=reduction, absolute_tol=tol, relative_tol=0.)
    base.update(extra)
    return base


def stack_case(nx, ny, *, depth_m=0.002):
    """Three horizontal layers: lower (0..4 mm), heater (4..12 mm), upper (12..15 mm).

    Physical depth = 2 mm, solver reference depth = 1 m. Cold bottom 290 K, hot top 330 K.
    Total conductance per area G = 1 / (t1/k1 + t2/k2 + t3/k3 + 2*R'').
    """
    lx = 0.03
    bands = [('lower', .004, 15.0, 0., .004), ('heater', .008, 35.0, .004, .012), ('upper', .003, 20.0, .012, .015)]
    r_contact = 0.001
    area = lx * depth_m
    total_r = sum(t / k for _, t, k, _, _ in bands) + 2 * r_contact
    heat = (330. - 290.) / total_r * area

    def rect(x0, y0, x1, y1):
        return dict(box_m=[x0, y0, x1, y1])

    materials = {name: dict(kind='solid', name='mat-' + name, thermal_conductivity_w_m_k=k,
                            density_kg_m3=2000., specific_heat_j_kg_k=800.) for name, _, k, _, _ in bands}
    regions = {name: dict(kind='solid', zone=name + '-cells', material=name) for name, _, _, _, _ in bands}
    interfaces = {
        'joint1': dict(kind='thermal-contact', region_a='heater', region_b='lower', zone='j1-a', shadow_zone='j1-b',
                       connection='nonconformal', contact_resistance_m2_k_w=r_contact),
        'joint2': dict(kind='thermal-contact', region_a='upper', region_b='heater', zone='j2-a', shadow_zone='j2-b',
                       connection='nonconformal', contact_resistance_m2_k_w=r_contact),
    }
    boundaries = {
        'top-hot': dict(kind='wall', region='upper', zone='top-hot', temperature_k=330.),
        'bot-cold': dict(kind='wall', region='lower', zone='bot-cold', temperature_k=290.),
    }
    selectors = {'top-hot': [rect(0, .015, lx, .015)], 'bot-cold': [rect(0, 0, lx, 0)]}
    for name, _, _, y0, y1 in bands:
        for side, x in (('left', 0.), ('right', lx)):
            role = f'{name}-{side}'
            boundaries[role] = dict(kind='wall', region=name, zone=role, heat_flux_w_m2=0.)
            selectors[role] = [rect(x, y0, x, y1)]
    raw = dict(
        schema_version=3, execution='regional_solve', confirmed=True,
        origin='P1 non-unit depth serial conduction with exact 1D resistance reference',
        characteristic_length=_q(.004), resources=dict(max_cores=1, max_ram_gb=4., max_wall_seconds=900, min_free_disk_gb=1.),
        physics=dict(solver='conduction', time_mode='steady', energy=True), mesh_profile='cht-solid-fluid',
        materials=materials, regions=regions, interfaces=interfaces, sources={}, boundaries=boundaries,
        metrics={role: _m('interface', role, 'heat_rate_w', 'integral', 1.e-6) for role in interfaces},
        engineering=dict(derived={'total_duty': dict(expression='joint1 + joint2', unit='W',
                                                    absolute_tol=1.e-6, relative_tol=1.e-5, minimum=0.)}),
        acceptance=dict(energy_balance_abs_tol_w=1.e-6, contact_jump_abs_tol_k=1.e-5, contact_jump_rel_tol=1.e-5),
        solution=dict(initialization='standard', residual_criteria={'energy': 1.e-10},
                      stages=[
                          dict(iterations=300, discretization={'temperature': 'second-order-upwind'},
                               equations={'temperature': True},
                               monitor=dict(batch_iterations=10, min_span_iterations=30, window=2, consecutive=3)),
                          dict(iterations=300, discretization={'temperature': 'second-order-upwind'},
                               equations={'temperature': True},
                               monitor=dict(batch_iterations=10, min_span_iterations=30, window=2, consecutive=3)),
                      ]))
    # Derive vertical cell counts from layer thickness so each layer has integer rows proportional to ny/15mm.
    # Use separate integer cells per layer (1,2,1 etc.) by subdividing exact y edges via max_size.
    cfg = dict(topology='quad', planar_depth=_q(depth_m),
               max_size_m=min(lx / nx, .015 / ny), max_cells=20000,
               tolerance=0.005, min_sicn=0.1,
               regions={name: dict(add=[rect(0, y0, lx, y1)], expected_area_m2=lx * (y1 - y0))
                        for name, _, _, y0, y1 in bands},
               selectors=selectors, remaining_walls={},
               interface_selectors={'joint1': [rect(0, .004, lx, .004)], 'joint2': [rect(0, .012, lx, .012)]})
    ref = dict(areas_m2={role: area for role in interfaces},
               volumes_m3={name: (y1 - y0) * area for name, _, _, y0, y1 in bands},
               source_w={name: 0. for name in regions}, streams={}, duty_w={role: heat for role in interfaces},
               ordered_duty=[], abs_tol_w=1.e-7, rel_tol=.01, outlet_tol_k=.001)
    return raw, cfg, ref


def lid_driven_case():
    L = 0.02
    area = L * L
    depth = 1.0
    raw = dict(
        schema_version=3, execution='regional_solve', confirmed=True,
        origin='P1 closed-loop lid-driven cavity cross-section mass conservation',
        characteristic_length=_q(L), resources=dict(max_cores=1, max_ram_gb=4., max_wall_seconds=900, min_free_disk_gb=1.),
        physics=dict(solver='pressure-based', time_mode='steady', turbulence='laminar', energy=True, operating_pressure_pa=101325.),
        mesh_profile='laminar-channel',
        materials={'water': dict(kind='fluid', name='cavity-water', density_kg_m3=1000., viscosity_pa_s=.001,
                                 specific_heat_j_kg_k=4000., thermal_conductivity_w_m_k=.6)},
        regions={'fluid': dict(kind='fluid', zone='cavity-cells', material='water')},
        interfaces={}, sources={}, metrics={
            'peak_speed': _m('region', 'fluid', 'speed_m_s', 'max', .0002, relative_tol=.001),
            'bulk_t': _m('region', 'fluid', 'temperature_k', 'volume_average', .001),
        },
        boundaries={
            'lid': dict(kind='wall', region='fluid', zone='lid', temperature_k=300., wall_velocity_m_s=[.2, 0.]),
            'bottom': dict(kind='wall', region='fluid', zone='bottom', temperature_k=300.),
            'left': dict(kind='wall', region='fluid', zone='left', heat_flux_w_m2=0.),
            'right': dict(kind='wall', region='fluid', zone='right', heat_flux_w_m2=0.),
        },
        acceptance=dict(mass_balance_rel_tol=None, closed_section_abs_tol_kg_s=.002,
                        energy_balance_abs_tol_w=.001, energy_balance_rel_tol=None),
        closed_sections=[
            dict(name='vertical-cut', axis=1, origin_m=[0., L / 2]),
            dict(name='horizontal-cut', axis=0, origin_m=[L / 2, 0.]),
        ],
        solution=dict(initialization='hybrid', coupling='SIMPLE', residual_criteria={'energy': 1.e-9},
                      stages=[dict(iterations=800, monitor=dict(batch_iterations=10, min_span_iterations=50, window=2, consecutive=3))]))
    ref = dict(areas_m2={}, volumes_m3={'fluid': area * depth}, source_w={'fluid': 0.}, streams={}, duty_w={},
               ordered_duty=[], abs_tol_w=.001, rel_tol=.25, outlet_tol_k=.05,
               closed_loop_basis='lid_driven_velocity_and_zero_outer_flux',
               section_rows={'vertical-cut': dict(throughflow_ratio=.05, balance_band=.01),
                             'horizontal-cut': dict(throughflow_ratio=.05, balance_band=.01)},
               max_section_error=.002, metric_values={'peak_speed': .1})
    cfg = dict(topology='quad', max_size_m=.001, max_cells=20000, tolerance=.005, min_sicn=.1,
               regions={'fluid': dict(add=[dict(box_m=[0, 0, L, L])])},
               selectors={'lid': [dict(box_m=[0, L, L, L])], 'bottom': [dict(box_m=[0, 0, L, 0])],
                          'left': [dict(box_m=[0, 0, 0, L])], 'right': [dict(box_m=[L, 0, L, L])]})
    return raw, cfg, ref


def build_one(root, key, builder, prompt):
    raw, cfg, ref = builder()
    names = {k: root / f'{key}-{k}.json' for k in ('intent', 'recipe', 'expected')}
    for path, data in zip(names.values(), (raw, cfg, ref), strict=True):
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    project = root / f'p1-{key}'
    mesh = prepare_planar(names['recipe'], names['intent'], prompt, project)
    if mesh['status'] != 'ok':
        raise ValueError(mesh)
    register_input_file(project, names['expected'], category='reference', target_name='expected.json')
    pending = prepare(project, extra_actions=('deliver',) if key == 'stack-fine' else ())
    run = Path(pending['run_dir'])
    benchmark_inputs(run)
    server = OmpMcpServer(allowed_roots=[project], backend_mode='pyfluent')
    phase = _call(server, 'set_workflow_phase', run_dir=str(run), layer='solve')
    preview = _call(server, 'cfd_transaction', run_dir=str(run), dry_run=True, patch={'solve_spec': True})
    return dict(case=key, run_dir=str(run), cells=mesh['cell_count'],
                areas=ref['areas_m2'], reference=ref, approval_command=pending['approval_command'],
                actions=pending['actions'], preview_sha256=preview['preview_sha256'],
                spec_sha256=sha256_file(project / 'project.json'),
                memory=[x['id'] for x in phase['memory'].get('items', [])])


def prepare_suite():
    prompt = Path('demo/.runs/p0-task.txt').resolve()
    parent = Path('demo/.runs').resolve()
    root = Path(tempfile.mkdtemp(prefix='p1-qual-', dir=parent))
    rows = []
    # Depth = 2 mm => integral_scale = 0.002 (non-unit planar depth).
    for label, nx in (('stack-coarse', 8), ('stack-medium', 16), ('stack-fine', 32)):
        ny = nx // 2
        rows.append(build_one(root, label, lambda nx=nx, ny=ny: stack_case(nx, ny, depth_m=.002), prompt))
    rows.append(build_one(root, 'lid-driven', lid_driven_case, prompt))
    (root / 'review.txt').write_text('\n'.join(f"{r['case']}  {r['approval_command']}" for r in rows) + '\n', encoding='utf-8')
    return root, rows


if __name__ == '__main__':
    root, rows = prepare_suite()
    print(json.dumps(dict(root=str(root), review=str(root / 'review.txt'), runs=rows), indent=2, ensure_ascii=False))
