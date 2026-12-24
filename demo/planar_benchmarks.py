"""Prepare planar heat and drag references. Never approve or submit a Run."""
import argparse
import json
from pathlib import Path
import tempfile

from omp_platform.meshing.planar import prepare_planar
from omp_platform.post.regional_reference import benchmark_inputs
from omp_platform.project import register_input_file
from pyfluent_mcp_compat.server import OmpMcpServer
from demo.regional_runs import prepare
from demo.tier_b_live import _call


def _quantity(value, unit):
    return dict(value=value, unit=unit, origin='Analytic reference', confirmed=True)


def _metric(scope, role, field, reduction, tol, **kwargs):
    return dict(scope=scope, role=role, field=field, reduction=reduction, absolute_tol=tol, relative_tol=0., **kwargs)


def inputs(key):
    drag = key == 'drag'
    if key not in ('quad', 'tri', 'drag'):
        raise ValueError(key)
    raw = dict(schema_version=3, execution='regional_solve', confirmed=True, origin='Unit-depth source validation',
               resources=dict(max_cores=1, max_ram_gb=2., max_wall_seconds=900, min_free_disk_gb=1.),
               acceptance=dict(energy_balance_abs_tol_w=1.e-4), characteristic_length=_quantity(.004, 'm'),
               solution=dict(initialization='hybrid' if drag else 'standard', residual_criteria={'energy':1.e-10},
                             stages=[dict(iterations=600, monitor=dict(batch_iterations=10, min_span_iterations=50,
                                                                       window=2, consecutive=3))]))
    cfg = dict(topology='tri' if key == 'tri' else 'quad', max_size_m=.0005, max_cells=20000,
               tolerance=.005, min_sicn=.1)
    ref = dict(areas_m2={}, volumes_m3={}, streams={}, duty_w={}, source_w={}, ordered_duty=[],
               abs_tol_w=.0001, rel_tol=.005, outlet_tol_k=.001)
    if drag:
        # With symmetry on both long sides the uniform plug has no shear: dp = beta * U * L.
        cfg.update(regions={'stream':dict(add=[dict(box_m=[0,0,.04,.004])])},
                   selectors={'feed':[dict(box_m=[0,0,0,.004])], 'exit':[dict(box_m=[.04,0,.04,.004])],
                              'slip':[dict(box_m=[0,0,.04,0]), dict(box_m=[0,.004,.04,.004])]},
                   sources=dict(drag_kg_m3_s={'stream':10000.}))
        raw['acceptance']['mass_balance_rel_tol'] = .001
        raw.update(physics=dict(solver='pressure-based', time_mode='steady', turbulence='laminar', energy=True,
                                operating_pressure_pa=101325.), mesh_profile='laminar-channel',
                   materials={'liquid':dict(kind='fluid', name='liquid', density_kg_m3=1000., viscosity_pa_s=.001,
                                            thermal_conductivity_w_m_k=.6, specific_heat_j_kg_k=4000.)},
                   regions={'stream':dict(kind='fluid', zone='stream', material='liquid')},
                   boundaries={'feed':dict(region='stream', zone='feed', kind='velocity-inlet', velocity_m_s=.05, temperature_k=300.),
                               'exit':dict(region='stream', zone='exit', kind='pressure-outlet', gauge_pressure=_quantity(0.,'Pa'), temperature_k=300.),
                               'slip':dict(region='stream', zone='slip', kind='symmetry')},
                   metrics={'dp':_metric('boundary','feed','pressure_pa','area_average',.001,reference_role='exit'),
                            'out':_metric('boundary','exit','temperature_k','mass_weighted_average',.001)})
        ref.update(volumes_m3={'stream':.00016}, source_w={'stream':0.}, pressure_drop_pa={'stream':20.},
                   streams={'stream':dict(mass_kg_s=.2, capacity_w_k=800., inlet_k=300.)})
    else:
        # Adiabatic except at the sink: the entire 1 W must cross the contact.
        cfg.update(regions={'hot':dict(add=[dict(box_m=[0,0,.01,.004])]),
                            'base':dict(add=[dict(box_m=[0,.004,.01,.008])])},
                   selectors={'sink':[dict(box_m=[0,.008,.01,.008])]}, remaining_walls={'hot':'shell','base':'sides'},
                   refinements=[dict(box_m=[0,.003,.01,.005], size_m=.00025)])
        if key == 'quad':
            cfg['sources'] = dict(energy_regions=['hot'])
        raw.update(physics=dict(solver='conduction', time_mode='steady', energy=True),
                   materials={'metal':dict(kind='solid', name='metal', thermal_conductivity_w_m_k=10.,
                                           density_kg_m3=2700., specific_heat_j_kg_k=900.)},
                   regions={r:dict(kind='solid', zone=r+'-cells', material='metal') for r in ('hot','base')},
                   interfaces={'joint':dict(region_a='hot',region_b='base',kind='thermal-contact',connection='nonconformal',
                                            zone='joint-a',shadow_zone='joint-b',contact_resistance_m2_k_w=.002)},
                   sources={'heater':dict(kind='energy', region='hot', power_density_w_m3=25000.)},
                   boundaries={'shell':dict(kind='wall',region='hot',zone='shell',heat_flux_w_m2=0.),
                               'sides':dict(kind='wall',region='base',zone='sides',heat_flux_w_m2=0.),
                               'sink':dict(kind='wall',region='base',zone='sink',temperature_k=300.)},
                   metrics={'duty':_metric('interface','joint','heat_rate_w','integral',1.e-5),
                            'peak':_metric('region','hot','temperature_k','max',.001)})
        ref.update(volumes_m3={'hot':.00004,'base':.00004}, source_w={'hot':1.,'base':0.},
                   areas_m2={'joint':.01}, duty_w={'joint':1.})
    return raw, cfg, ref


def build(root, key, prompt):
    raw, cfg, ref = inputs(key)
    intent, recipe, expected = [root/(key+'-'+s+'.json') for s in ('physics','grid','expected')]
    for path, data in zip((intent,recipe,expected),(raw,cfg,ref),strict=True):
        with path.open('x',encoding='utf-8') as out:
            json.dump(data,out,indent=2,allow_nan=False)
    project = root/('planar-'+key)
    mesh = prepare_planar(recipe, intent, prompt, project)
    if mesh['status'] != 'ok':
        raise ValueError(mesh)
    register_input_file(project, expected, category='reference', target_name='expected.json')
    return project, mesh


def prepare_suite(root, prompt):
    projects = [build(root, key, prompt) for key in ('quad','tri','drag')]
    output = []
    for project, mesh in projects:
        pending = prepare(project)
        run = Path(pending['run_dir'])
        benchmark_inputs(run)
        server = OmpMcpServer(allowed_roots=[project],backend_mode='pyfluent')
        phase = _call(server, 'set_workflow_phase', run_dir=str(run), layer='solve')
        preview = _call(server, 'cfd_transaction', run_dir=str(run), dry_run=True, patch={'solve_spec':True})
        output.append(dict(**pending, cells=mesh['cell_count'], regions=mesh['regions'],
                           memory=[x['id'] for x in phase['memory'].get('items',[])],
                           preview_sha256=preview['preview_sha256']))
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prompt',required=True,type=Path)
    args = parser.parse_args()
    parent = Path(__file__).resolve().parent/'.runs'
    parent.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=parent,prefix='p0-'))
    runs = prepare_suite(root,args.prompt)
    (root/'review.txt').write_text('\n'.join(row['approval_command'] for row in runs)+'\n',encoding='utf-8')
    print(json.dumps(dict(root=str(root), runs=runs),indent=2))
