"""Gmsh OCC shell → inward prism stack → capped HXT core → Fluent mixed ASCII mesh."""
from collections import Counter, defaultdict
from pathlib import Path
import math
import numpy as np


# Local Gmsh node numbering. Fluent expects winding *into* the first cell.
_FACES = {4: ((0,1,2),(0,3,1),(1,3,2),(2,3,0)),
          6: ((0,1,2),(3,5,4),(0,3,4,1),(1,4,5,2),(2,5,3,0))}
_CODES = {'wall':3,'velocity-inlet':10,'pressure-outlet':5,'mass-flow-inlet':20,'symmetry':7,'interior':2}


def _write_volume(model, params, path, ports):
    tags,coords,_ = model.mesh.getNodes()
    points = dict(zip(map(int,tags),coords.reshape(-1,3),strict=True))
    nodes,faces,types = {},{},[]
    for kind,ids,conn in zip(*model.mesh.getElements(3),strict=True):
        if kind not in _FACES:
            raise ValueError(f'unsupported_element_type:{kind}')
        if len(types)+len(ids)>params['recipe']['max_cells']:
            raise ValueError('cell_budget_exceeded')
        for row in conn.reshape(len(ids),-1):
            types.append({4:2,6:6}[kind])
            idx = [nodes.setdefault(int(tag),len(nodes)+1) for tag in row]
            for local in _FACES[kind]:
                ring = tuple(idx[j] for j in local)
                key = tuple(sorted(ring))
                if key in faces:
                    if faces[key][2]:
                        raise ValueError('non_manifold_mesh')
                    faces[key][2] = len(types)
                else:
                    faces[key] = [ring,len(types),0]
    counts = Counter(types)
    if not counts[6] or not counts[2]:
        raise ValueError('missing_prisms_or_HXT_core')
    xyz = np.asarray([points[tag] for tag in nodes])
    groups = defaultdict(list)
    surfaces = defaultdict(set)
    for _,tag in model.getEntities(2):
        for _,ids,conn in zip(*model.mesh.getElements(2,tag),strict=True):
            for row in conn.reshape(len(ids),-1):
                if all(int(n) in nodes for n in row):
                    key = tuple(sorted(nodes[int(n)] for n in row))
                    if key in faces and not faces[key][2]:
                        surfaces[key].add(tag)
    physical = defaultdict(set)
    # Discrete wall normals can shift the entire cap axially. Match whole surfaces, not
    # individual wall facets near the rim; constrain the cap back to its CAD plane.
    patches = defaultdict(set)
    for key,entities in surfaces.items():
        for entity in entities:
            patches[entity].update(key)
    for entity,index in patches.items():
        ids = np.array(sorted(index))-1
        for role,f in ports:
            normal = np.asarray(f['outward_normal'])
            deviation = (xyz[ids]-f['centroid_m'])@normal
            if np.max(abs(deviation)) < params['recipe']['tolerance']*math.sqrt(f['area_m2']):
                physical[role].add(entity)
                xyz[ids] -= deviation[:,None]*normal
    for key,(ring,c0,c1) in faces.items():
        if c1:
            groups['interior'].append((ring,c0,c1))
            continue
        hits = {r for r,_ in ports if physical[r] & surfaces[key]}
        if len(hits)>1 or not surfaces[key]:
            raise ValueError('unresolved_external_facet')
        role = next(iter(hits),params['recipe']['remaining_wall'])
        physical[role].update(surfaces[key])
        groups[params['zones'][role]].append((ring,c0,0))
    if (not all(physical.values()) or physical.keys()!=params['zones'].keys()
            or sum(map(len,physical.values()))!=len(set.union(*physical.values()))):
        raise ValueError('ambiguous_physical_groups')
    for role,entities in physical.items():
        model.addPhysicalGroup(2,sorted(entities),name=params['zones'][role])
    model.addPhysicalGroup(3,[t for _,t in model.getEntities(3)],name=params['region'])
    conditions = {params['zones'][k]:v for k,v in params['kinds'].items()}
    with path.open('x',encoding='ascii') as stream:
        def emit(text):
            stream.write(text+'\n')
        emit(f'(2 3)\n(10 (0 1 {len(nodes):x} 0 3))\n(12 (0 1 {len(types):x} 0 0))\n(13 (0 1 {len(faces):x} 0 0))')
        emit(f'(10 (1 1 {len(nodes):x} 1 3) (')
        np.savetxt(stream,xyz,fmt='%.15g')
        emit(f'))\n(12 (10 1 {len(types):x} 1 0) (')
        emit(' '.join(map(str,types)))
        emit('))')
        first = 1
        labels = [f"(45 (16 fluid {params['region']})())"]
        for zone_id,(name,kind) in enumerate({'interior':'interior',**conditions}.items(),17):
            last = first+len(groups[name])-1
            emit(f'(13 ({zone_id:x} {first:x} {last:x} {_CODES[kind]:x} 0) (')
            for ring,c0,c1 in groups[name]:
                emit(' '.join(f'{v:x}' for v in (len(ring),*ring,c0,c1)))
            emit('))')
            labels.append(f'(45 ({zone_id} {kind} {name})())')
            first=last+1
        emit('\n'.join(labels))
    controls=[]
    for box in params['recipe']['refinements']:
        inside=np.linalg.norm(xyz-box['center_m'],axis=1)<=box['radius_m']
        if not inside.any():
            raise ValueError('uncovered_refinement')
        controls.append(dict(**box,nodes=int(inside.sum())))
    return dict(tets=counts[2],prisms=counts[6],physical_groups={k:sorted(v) for k,v in physical.items()},
                refinements=controls)


def generate_volume(params, path: Path):
    import gmsh
    if gmsh.isInitialized():
        raise ValueError('gmsh_session_already_owned')
    gmsh.initialize(readConfigFiles=False,interruptible=False)
    try:
        cfg = params['recipe']
        m = gmsh.model
        m.add('fluid-domain')
        for key,value in {'General.Terminal':0,'General.NumThreads':1,'Geometry.ExtrudeReturnLateralEntities':0,
                          'Mesh.MeshSizeMin':cfg['min_size_m'],'Mesh.MeshSizeMax':cfg['max_size_m'],
                          'Mesh.Algorithm3D':10}.items():
            gmsh.option.setNumber(key,value)
        gmsh.option.setString('Geometry.OCCTargetUnit','M')
        solids = m.occ.importShapes(params['source_path'])
        m.occ.synchronize()
        if len(solids)!=1 or solids[0][0]!=3:
            raise ValueError('expected_one_OCC_volume')
        ports = [(role,f) for role,faces in params['cad']['roles'].items() if params['kinds'][role]!='wall' for f in faces]
        opened = set()
        for _,f in ports:
            if not f['planar'] or f['loops']!=1:
                raise ValueError('Gmsh caps require simple planar openings')
            matches = [s for s in m.getEntities(2) if math.dist(m.occ.getCenterOfMass(*s),f['centroid_m']) < 1e-7
                       and math.isclose(m.occ.getMass(*s),f['area_m2'],rel_tol=1e-6)]
            if len(matches)!=1 or matches[0] in opened:
                raise ValueError('non_unique_OCC_cap')
            opened.add(matches[0])
        m.occ.remove(solids)
        m.occ.remove(list(opened))
        m.occ.synchronize()
        fields = []
        for box in cfg['refinements']:
            tag=m.mesh.field.add('Ball')
            fields.append(tag)
            for k,v in zip(('XCenter','YCenter','ZCenter','Radius','VIn','VOut'),
                           (*box['center_m'],box['radius_m'],box['size_m'],cfg['max_size_m']),strict=True):
                m.mesh.field.setNumber(tag,k,v)
        if fields:
            tag=m.mesh.field.add('Min')
            m.mesh.field.setNumbers(tag,'FieldsList',fields)
            m.mesh.field.setAsBackgroundMesh(tag)
        heights = -np.cumsum(cfg['first_height_m']*cfg['growth']**np.arange(cfg['layers']))
        entities=m.geo.extrudeBoundaryLayer(m.getEntities(2),[1]*len(heights),heights,True)
        top=[e for e in entities if e[0]==2]
        m.geo.synchronize()
        edges=[t for _,t in m.getBoundary(top)]
        loops=m.geo.addCurveLoops(edges)
        if len(loops)!=len(ports):
            raise ValueError('unmatched_opening_loops')
        shell=[t for _,t in top]+[m.geo.addPlaneSurface([loop]) for loop in loops]
        m.geo.addVolume([m.geo.addSurfaceLoop(shell)])
        m.geo.synchronize()
        m.mesh.generate(3)
        result=_write_volume(m,params,path,ports)
        gmsh.write(str(path.with_suffix('.msh2')))
        return dict(result,version=gmsh.__version__,layer_offsets_m=(-heights).tolist())
    finally:
        gmsh.finalize()


if __name__=='__main__':
    import argparse
    import json
    parser=argparse.ArgumentParser()
    parser.add_argument('--job',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    data=generate_volume(json.loads(args.job.read_bytes()),args.out.parent/'hybrid.msh')
    args.out.write_text(json.dumps(data,allow_nan=False),encoding='utf-8')
