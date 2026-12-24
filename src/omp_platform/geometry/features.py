"""Read-only geometry features for a confirmed fluid solid; no CAD document mutation."""
import json
import math
from pathlib import Path
import subprocess

from .step_audit import audit_step_file
from ..security import build_minimal_env
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT


# FreeCAD's OCCT reader normalizes STEP lengths to mm. Never apply the STEP scale twice.
_EXTRACT = '''
import Part, json, os
shape = Part.read(os.environ['OMP_STEP_INPUT'])
solids = shape.Solids
result = dict(solid_count=len(solids), valid=shape.isValid(), faces=[], separations=[],
              components=[dict(id=i, shells=len(s.Shells), volume_m3=s.Volume*1e-9)
                          for i,s in enumerate(solids,1)])
for i,solid in enumerate(solids,1):
    for j,face in enumerate(solid.Faces,1):
        planar = isinstance(face.Surface,Part.Plane)
        u,v,w,h=face.ParameterRange
        probe=face.valueAt((u+v)/2,(w+h)/2)
        if not face.isInside(probe,1e-6,True):
            nodes,tris=face.tessellate(max(face.BoundBox.DiagonalLength/200,1e-6))
            a,b,c=max(tris,key=lambda t:(nodes[t[1]]-nodes[t[0]]).cross(nodes[t[2]]-nodes[t[0]]).Length)
            probe=face.valueAt(*face.Surface.parameter((nodes[a]+nodes[b]+nodes[c])/3))
        normal=face.normalAt(*face.Surface.parameter(probe))
        result['faces'].append(dict(id=f'{i}:{j}', area_m2=face.Area*1e-6,
            centroid_m=[v*1e-3 for v in face.CenterOfMass], planar=planar,
            surface=type(face.Surface).__name__, probe_m=[v*1e-3 for v in probe],
            bbox_m=[[getattr(face.BoundBox,k+end)*1e-3 for k in 'XYZ'] for end in ('Min','Max')],
            connected_solid=i, outward_normal=list(normal) if planar else None, loops=len(face.Wires)))
        if planar:
            for k,other in enumerate(solid.Faces[:j-1],1):
                if not isinstance(other.Surface,Part.Plane) or normal.dot(other.normalAt(0,0))>-.99999999:
                    continue
                delta=(other.CenterOfMass-face.CenterOfMass).dot(normal)
                if abs(delta)<1e-7:
                    continue
                shifted=face.copy()
                shifted.translate(normal*delta)
                overlap=shifted.common(other)
                if overlap.Area>1e-10:
                    result['separations'].append(dict(faces=[f'{i}:{k}',f'{i}:{j}'], distance_m=abs(delta)*1e-3,
                        overlap_m2=overlap.Area*1e-6,kind='fluid_gap_candidate' if delta<0 else 'thin_wall_candidate'))
result['min_planar_gap_m']=min((p['distance_m'] for p in result['separations'] if p['kind']=='fluid_gap_candidate'),default=None)
result['volume_m3']=sum(s.Volume for s in solids)*1e-9
result['closed']=all(s.isClosed() for s in solids)
result['extent_m']=[v*1e-3 for v in (shape.BoundBox.XLength,shape.BoundBox.YLength,shape.BoundBox.ZLength)]
print('OMP_FEATURES='+json.dumps(result,allow_nan=False))
'''


def match_faces(faces, selectors):
    """Only an explicit face ID or an unambiguous constrained face can bind a port."""
    if not isinstance(selectors, dict):
        raise ValueError('expected named port constraints')
    candidates = {}
    for role, rule in selectors.items():
        if not role or not isinstance(rule, dict) or not rule or rule.keys() - {'id','area_m2','normal','centroid_m','surface'}:
            raise ValueError('Expected a named face selector')
        if 'area_m2' in rule and (type(rule['area_m2']) not in (int,float) or not 0<rule['area_m2']<math.inf):
            raise ValueError('expected positive area in square metres')
        for key in ('normal','centroid_m'):
            if key in rule and (not isinstance(rule[key], list) or len(rule[key]) != 3 or
                                not all(type(x) in (float,int) and math.isfinite(x) for x in rule[key])):
                raise ValueError('invalid three-dimensional face constraint')
        choices = []
        for face in faces:
            if not face['planar'] and ('normal' in rule or not ('surface' in rule or 'id' in rule)):
                continue
            if 'surface' in rule and rule['surface'] != face.get('surface'):
                continue
            if 'id' in rule and rule['id'] != face['id']:
                continue
            if 'area_m2' in rule and not math.isclose(face['area_m2'], rule['area_m2'], rel_tol=1e-6):
                continue
            if 'normal' in rule and math.dist(face['outward_normal'], rule['normal']) > 1e-6:
                continue
            if 'centroid_m' in rule and math.dist(face['centroid_m'], rule['centroid_m']) > 1e-8:
                continue
            choices.append(face['id'])
        candidates[role] = choices
    unique = {role:ids[0] for role,ids in candidates.items() if len(ids)==1}
    complete = bool(unique) and len(set(unique.values())) == len(unique) == len(candidates)
    matches = {key for ids in candidates.values() for key in ids}
    return dict(status='matched' if complete else 'confirmation_required', candidates=candidates,
                bindings=unique if complete else {},
                alternatives=[] if complete else [f for f in faces if f['id'] in matches])


def inspect_fluid(step, executable, selectors):
    step = Path(step).resolve(strict=True)
    audit = audit_step_file(step)
    if audit['verdict'] != MECHANICAL_MAX_VERDICT.value or audit['length_unit'] == 'unknown':
        return dict(status='blocked', reason='step_or_units_unconfirmed', audit=audit)
    if not executable or not Path(executable).is_file():
        return dict(status='unavailable', reason='freecadcmd_not_found', audit=audit)
    try:
        proc = subprocess.run([str(executable), '-c', _EXTRACT], env=build_minimal_env(extra={'OMP_STEP_INPUT': str(step)}),
                              capture_output=True, timeout=90, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return dict(status='blocked', reason='cad_timeout', audit=audit)
    messages = [line.split(b'OMP_FEATURES=',1)[1] for line in proc.stdout.splitlines() if b'OMP_FEATURES=' in line]
    if proc.returncode or len(messages)!=1 or sha256_file(step) != audit['sha256']:
        return dict(status='blocked', reason='unverified_geometry_read', audit=audit)
    geometry = json.loads(messages[0])
    if not geometry['valid'] or not geometry['closed'] or geometry['solid_count'] != 1 or geometry['volume_m3'] <= 0:
        return dict(status='blocked', reason='expected_one_closed_fluid_solid', geometry=geometry, audit=audit)
    matched = match_faces(geometry['faces'], selectors)
    return dict(**matched, geometry=geometry, audit=audit, frame='OCCT_global_SI',
                connected_ports=sorted(matched['bindings']))
