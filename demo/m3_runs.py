"""Isolated public OCC inputs. All Fluent operations use the production dispatcher."""
import argparse
import json
import math
from pathlib import Path
import tempfile

from demo.tier_b_inputs import prepare_project
from demo.tier_b_live import ROOT, _call
from omp_platform.project import init_project, register_input_file
from pyfluent_mcp_compat.server import OmpMcpServer


def prepare():
    import gmsh
    root = Path(tempfile.mkdtemp(prefix='m3-', dir=ROOT/'.runs'))
    server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[root])
    definition = next((ROOT/'tier-b').glob('02-*'))
    external = prepare_project(root, definition)
    base = json.loads((external/'project.json').read_bytes())
    for route in ('watertight','gmsh','external'):
        spec = json.loads(json.dumps(base))
        spec['resources'].update(max_wall_seconds=900, min_free_disk_gb=1.)
        recipe = dict(profile='internal-steady-rans', max_cells=150000, min_size_m=.003,
                      max_size_m=.012, first_height_m=.00015, growth=1.2, layers=5, tolerance=.01,
                      remaining_attempts=1, target_p95=1.)
        spec['mesh'] = recipe
        if route == 'external':
            project = external
            recipe.update(method='external-mesh-import', producer_tool='tier_b_inputs',topology='hex')
        else:
            project = Path(init_project(root,route)['project_dir'])
            register_input_file(project, definition/'prompt.md',category='prompts')
            step = root/(route+'.step')
            gmsh.initialize()
            try:
                gmsh.option.setNumber('General.Terminal',0)
                occ = gmsh.model.occ
                if route == 'watertight':
                    a = occ.addBox(0,-40,-40,600,80,80)
                    b = occ.addBox(160,-200,-40,80,160,80)
                    occ.fuse([(3,a)],[(3,b)])
                    recipe.update(method='fluent-watertight-polyhexcore', remaining_wall='walls', selectors={
                        'cold_inlet':[dict(centroid_m=[0.,0.,0.],normal=[-1.,0.,0.])],
                        'hot_inlet':[dict(centroid_m=[.2,-.2,0.],normal=[0.,-1.,0.])],
                        'outlet':[dict(centroid_m=[.6,0.,0.],normal=[1.,0.,0.])]})
                    spec['acceptance']['species_absolute_tol_kg_s']=1.e-12
                    limits=dict.fromkeys(['continuity','x-velocity','y-velocity','z-velocity','k','omega','h2o','o2'],.001)
                    spec['solution']['stages'][0]['monitor']=dict(batch_iterations=10,window=2,consecutive=2,
                        absolute_tol_kg_s=1.e-10,relative_tol=.001,residual_limits=limits,max_sample_age_s=60)
                else:
                    a = math.radians(30)
                    direction=[math.cos(a),math.sin(a),0.]
                    occ.addCylinder(73,-81,97,*[x*500 for x in direction],25)
                    spec['boundaries']={r:spec['boundaries'][old] for r,old in [('supply','cold_inlet'),('exit','outlet'),('liner','walls')]}
                    for i,bc in enumerate(spec['boundaries'].values()):
                        bc['zone']=f'patch{i+1}'
                    spec.pop('solution')
                    spec['characteristic_length']['value']=.05
                    recipe.update(method='gmsh-hxt-bl-poly',remaining_wall='liner', tolerance=.03,
                                  max_size_m=.006,first_height_m=.0006,layers=3,selectors={
                                      'supply':[dict(normal=[-x for x in direction])], 'exit':[dict(normal=direction)]})
                occ.synchronize()
                gmsh.write(str(step))
            finally:
                gmsh.finalize()
            ref=register_input_file(project,step)
            spec['source']=dict(kind='step',coord_unit='mm',dimension=3,rel_path=ref['rel_path'],sha256=ref['sha256'])
        spec['origin']='M3 software regression only: '+route
        (project/'project.json').write_text(json.dumps(spec,indent=2),encoding='utf-8')
        run=project/'runs'/(root.name+'-'+route)
        args={'run_dir':str(run)}
        _call(server,'create_run',**args,decision=spec['origin'])
        _call(server,'set_workflow_phase',**args,layer='frame')
        actions=['mesh','qualify']+(['solve'] if route=='watertight' else [])
        proposal=server.call_tool('grant_manage',dict(args,action='propose',scope='write-approved',allow_actions=actions))
        print(run,proposal['challenge_nonce'],flush=True)


def execute(run, solve):
    run=run.resolve()
    if not run.is_relative_to(ROOT/'.runs'):
        raise ValueError('public runs only')
    server=OmpMcpServer(backend_mode='pyfluent',allowed_roots=[run.parent.parent])
    args={'run_dir':str(run)}
    status=_call(server,'run_status',**args)
    _call(server,'set_workflow_phase',**args,layer='solve' if solve else 'mesh')
    if solve:
        print(_call(server,'solve_control',**args,action='submit'))
    else:
        request=dict(args,patch={'build_mesh':True})
        preview=_call(server,'cfd_transaction',**request,dry_run=True)
        print(_call(server,'cfd_transaction',**request,preview_sha256=preview['preview_sha256'],
                    idempotency_key=f"mesh-{len(status['transactions'])}"))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',type=Path)
    p.add_argument('--solve',action='store_true')
    args=p.parse_args()
    if args.run:
        execute(args.run,args.solve)
    else:
        prepare()
