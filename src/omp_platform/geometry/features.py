"""Inspect a CAD domain without changing the source. Optionally stage a separate STEP draft."""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

from .iges_audit import audit_iges_file
from .step_audit import audit_step_file
from ..security import build_minimal_env
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT


# The OCCT reader normalizes imported lengths to mm. Never apply the source scale twice.
_EXTRACT = '''
import Part, json, math, os
shape = Part.read(os.environ['OMP_STEP_INPUT'])
original = dict(solids=len(shape.Solids), shells=len(shape.Shells), faces=len(shape.Faces),
                valid=shape.isValid(), sewn=False, cavities=[])
def reject(reason):
    print('OMP_FEATURES='+json.dumps(dict(blocked=reason, source=original),allow_nan=False),flush=True)
    raise SystemExit(0)
if not original['valid'] or not original['faces']:
    reject('invalid_or_empty_cad')
if not shape.Solids and os.environ['OMP_CAD_FORMAT']=='IGES':
    area = shape.Area
    shape.sewShape()
    if (not shape.isValid() or len(shape.Shells)!=1 or not shape.Shells[0].isClosed()
            or len(shape.Shells[0].Faces)!=original['faces']
            or not math.isclose(shape.Shells[0].Area,area,rel_tol=1e-8)):
        reject('iges_requires_closed_surface_set')
    shape = Part.makeSolid(shape.Shells[0])
    original['sewn']=True
if not shape.Solids or sum(len(s.Faces) for s in shape.Solids)!=len(shape.Faces):
    reject('missing_solid_or_unbound_faces')
if any(not s.isValid() or not s.isClosed() or not s.Volume>0 for s in shape.Solids):
    reject('unverified_solid')
voids=[]
for i,body in enumerate(shape.Solids,1):
    outer=body.OuterShell
    for j,shell in enumerate(body.Shells,1):
        if not shell.isSame(outer):
            cavity=Part.makeSolid(shell)
            if not shell.isClosed() or not cavity.isValid() or not cavity.Volume>0:
                reject('unverified_inner_shell')
            voids.append(cavity)
            original['cavities'].append(dict(body=i,shell=j,volume_m3=cavity.Volume*1e-9))
if os.environ['OMP_CAD_DOMAIN']=='cavity':
    if len(shape.Solids)!=1 or len(voids)!=1:
        reject('expected_unique_cavity_in_single_body')
    body=shape.Solids[0]
    enclosing=Part.makeSolid(body.OuterShell)
    shape=voids[0]
    if (not enclosing.isValid() or not math.isclose(enclosing.Volume-body.Volume,shape.Volume,rel_tol=1e-8)
            or not math.isclose(enclosing.common(shape).Volume,shape.Volume,rel_tol=1e-8)
            or body.common(shape).Volume>1e-9*shape.Volume):
        reject('unverified_cavity_partition')
if os.environ.get('OMP_DRAFT_STEP'):
    if len(shape.Solids)!=1 or len(shape.Solids[0].Shells)!=1:
        reject('ambiguous_draft_domain')
    shape.exportStep(os.environ['OMP_DRAFT_STEP'])
    reread=Part.read(os.environ['OMP_DRAFT_STEP'])
    if (not reread.isValid() or len(reread.Solids)!=1 or len(reread.Solids[0].Shells)!=1
            or not reread.Solids[0].isClosed() or len(reread.Faces)!=len(shape.Faces)
            or not math.isclose(reread.Volume,shape.Volume,rel_tol=1e-8)
            or not math.isclose(reread.Area,shape.Area,rel_tol=1e-8)
            or (reread.Solids[0].CenterOfMass-shape.Solids[0].CenterOfMass).Length>1e-7
            or not math.isclose(reread.common(shape).Volume,shape.Volume,rel_tol=1e-8)):
        reject('unverified_draft_round_trip')
    shape=reread
solids = shape.Solids
result = dict(source=original, solid_count=len(solids), valid=shape.isValid(), faces=[], separations=[],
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
            perimeter=sum(w.Length for w in face.Wires)
            if not perimeter>0 or not face.Area>0:
                reject('invalid_planar_section')
            result['faces'][-1].update(perimeter_m=perimeter*1e-3,
                hydraulic_diameter_m=4*face.Area/perimeter*1e-3)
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


def inspect_fluid(step, executable, selectors, *, cavity=False, draft_project=None):
    step = Path(step).resolve(strict=True)
    suffix = step.suffix.lower()
    if suffix not in ('.step', '.stp', '.igs', '.iges'):
        return dict(status='blocked', reason='unsupported_cad_format')
    iges = suffix in ('.igs', '.iges')
    audit = audit_iges_file(step) if iges else audit_step_file(step)
    if audit['verdict'] != MECHANICAL_MAX_VERDICT.value or audit['length_unit'] == 'unknown':
        return dict(status='blocked', reason=audit['reason'] if iges else 'step_or_units_unconfirmed', audit=audit)
    if not executable or not Path(executable).is_file():
        return dict(status='unavailable', reason='freecadcmd_not_found', audit=audit)
    env = dict(OMP_STEP_INPUT=str(step), OMP_CAD_FORMAT='IGES' if iges else 'STEP',
               OMP_CAD_DOMAIN='cavity' if cavity else 'body')
    if draft_project is None:
        return _inspect(executable, selectors, env, audit)
    root = Path(draft_project).resolve(strict=True)
    work = root/'work/geometry'
    if (root.parent.name != 'projects' or work.resolve(strict=True) != work
            or any(p.lower() == 'inputs' for p in root.parts)
            or step.parent not in (root/'inputs/geometry', work)
            or json.loads((root/'project.json').read_bytes()).get('project_slug') != root.name):
        raise ValueError('draft_requires_same_project_geometry')
    target = work / (env['OMP_CAD_DOMAIN'] + '-' + audit['sha256'][:16] + '.step')
    if target.exists() or target.is_symlink():
        raise ValueError('geometry_draft_exists')
    with tempfile.TemporaryDirectory(dir=work, prefix='.extract-') as tmp:
        draft = Path(tmp)/'domain.step'
        result = _inspect(executable, selectors, dict(env, OMP_DRAFT_STEP=str(draft)), audit)
        if result['status'] in ('matched', 'confirmation_required'):
            if draft.is_symlink() or not draft.is_file() or draft.resolve().parent != Path(tmp).resolve():
                return dict(status='blocked', reason='missing_geometry_draft', audit=audit)
            record = audit_step_file(draft)
            if record['verdict'] != MECHANICAL_MAX_VERDICT.value or sha256_file(step) != audit['sha256']:
                return dict(status='blocked', reason='invalid_geometry_draft', audit=audit)
            os.link(draft, target)
            result['draft'] = dict(path=str(target), sha256=record['sha256'], length_unit=record['length_unit'],
                                   promoted=False, requires_geometry_signoff=True)
        return result


def _inspect(executable, selectors, env, audit):
    try:
        proc = subprocess.run([str(executable), '-c', _EXTRACT], env=build_minimal_env(extra=env),
                              capture_output=True, timeout=90, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return dict(status='blocked', reason='cad_timeout', audit=audit)
    messages = [line.split(b'OMP_FEATURES=',1)[1] for line in proc.stdout.splitlines() if b'OMP_FEATURES=' in line]
    if proc.returncode or len(messages)!=1 or sha256_file(Path(env['OMP_STEP_INPUT'])) != audit['sha256']:
        return dict(status='blocked', reason='unverified_geometry_read', audit=audit)
    geometry = json.loads(messages[0])
    if 'blocked' in geometry:
        return dict(status='blocked', reason=geometry['blocked'], geometry=geometry, audit=audit)
    volume = geometry.get('volume_m3')
    if (geometry.get('valid') is not True or geometry.get('closed') is not True
            or type(geometry.get('solid_count')) is not int or geometry['solid_count'] != 1
            or type(volume) not in (int, float) or not 0 < volume < math.inf or not geometry.get('faces')):
        return dict(status='blocked', reason='expected_one_closed_fluid_solid', geometry=geometry, audit=audit)
    if env['OMP_CAD_DOMAIN'] == 'cavity':
        original = geometry.get('source') or {}
        cavities = original.get('cavities') or []
        if (original.get('solids') != 1 or len(cavities) != 1
                or not math.isclose(volume, cavities[0]['volume_m3'], rel_tol=1e-8)):
            return dict(status='blocked', reason='inconsistent_cavity_readback', audit=audit)
    matched = match_faces(geometry['faces'], selectors)
    return dict(**matched, geometry=geometry, audit=audit, frame='OCCT_global_SI', domain=env['OMP_CAD_DOMAIN'],
                connected_ports=sorted(matched['bindings']))
