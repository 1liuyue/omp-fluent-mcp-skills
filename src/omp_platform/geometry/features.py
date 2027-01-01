"""Inspect a CAD domain without changing the source. Optionally stage a separate STEP draft."""
from collections import deque
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .iges_audit import audit_iges_file
from .step_audit import audit_step_file
from ..security import build_minimal_env
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT


_EXTRACT = "import os, runpy; runpy.run_path(os.environ['OMP_CAD_READER'], run_name='__main__')"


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


def _point(point):
    # The worker converts metres to millimetres before invoking OCCT.
    if (not isinstance(point, (list, tuple)) or len(point) != 3 or
            any(type(v) not in (int, float) or not abs(v) < sys.float_info.max / 1000 for v in point)):
        raise ValueError('invalid_cavity_point_m')
    return [float(v) if v else 0.0 for v in point]


def inspect_fluid(step, executable, selectors, *, cavity=False, passage=False, draft_project=None,
                  cavity_point_m=None):
    if cavity and passage:
        raise ValueError('conflicting_cad_domains')
    if cavity_point_m is not None:
        if not cavity:
            raise ValueError('cavity_point_requires_sealed_cavity')
        cavity_point_m = _point(cavity_point_m)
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
               OMP_CAD_READER=str(Path(__file__).resolve().with_name('freecad_worker.py')),
               OMP_CAD_DOMAIN='cavity' if cavity else 'passage' if passage else 'body')
    tag = ''
    if cavity_point_m is not None:
        encoded = json.dumps(cavity_point_m, allow_nan=False, separators=(',', ':'))
        env['OMP_CAVITY_POINT_M'] = encoded
        tag = '-' + hashlib.sha256(encoded.encode('ascii')).hexdigest()[:16]
    if draft_project is None:
        return _inspect(executable, selectors, env, audit)
    root = Path(draft_project).resolve(strict=True)
    work = root/'work/geometry'
    if (root.parent.name != 'projects' or work.resolve(strict=True) != work
            or any(p.lower() == 'inputs' for p in root.parts)
            or step.parent not in (root/'inputs/geometry', work)
            or json.loads((root/'project.json').read_bytes()).get('project_slug') != root.name):
        raise ValueError('draft_requires_same_project_geometry')
    target = work / (env['OMP_CAD_DOMAIN'] + '-' + audit['sha256'][:16] + tag + '.step')
    if target.exists() or target.is_symlink():
        raise ValueError('geometry_draft_exists')
    with tempfile.TemporaryDirectory(dir=work, prefix='.extract-') as tmp:
        draft = Path(tmp)/'domain.step'
        result = _inspect(executable, selectors, dict(env, OMP_DRAFT_STEP=str(draft)), audit)
        if result['status'] == 'matched' or (not passage and result['status'] == 'confirmation_required'):
            if draft.is_symlink() or not draft.is_file() or draft.resolve().parent != Path(tmp).resolve():
                return dict(status='blocked', reason='missing_geometry_draft', audit=audit)
            record = audit_step_file(draft)
            if record['verdict'] != MECHANICAL_MAX_VERDICT.value or sha256_file(step) != audit['sha256']:
                return dict(status='blocked', reason='invalid_geometry_draft', audit=audit)
            os.link(draft, target)
            result['draft'] = dict(path=str(target), sha256=record['sha256'], length_unit=record['length_unit'],
                                   promoted=False, requires_geometry_signoff=True)
        return result


def _verified_cavity(source, volume, point, draft):
    """Cross-check the selected host/shell even for equally sized voids."""
    if not isinstance(source, dict) or source.get('valid') is not True:
        return False
    n, entries, count = source.get('solids'), source.get('cavities'), source.get('shells')
    if (type(n) is not int or n < 1 or not isinstance(entries, list) or not entries
            or type(count) is not int or count != n + len(entries)):
        return False
    shells = {}
    hits = []
    for entry in entries:
        if not isinstance(entry, dict):
            return False
        host, shell, size = entry.get('body'), entry.get('shell'), entry.get('volume_m3')
        if (type(host) is not int or not 1 <= host <= n or type(shell) is not int
                or shell < 1 or shell in shells.setdefault(host, set())
                or type(size) not in (float, int) or not 0 < size < math.inf):
            return False
        shells[host].add(shell)
        if point is not None:
            if type(entry.get('contains_point')) is not bool:
                return False
            if entry['contains_point']:
                hits.append(entry)
    if any(max(local) > len(local) + 1 for local in shells.values()):
        return False
    if point is None:
        if n != 1 or len(entries) != 1 or 'selection' in source or 'requested_point_m' in source:
            return False
        selected = entries[0]
    else:
        selection = source.get('selection')
        if (not isinstance(selection, dict) or len(hits) != 1
                or any(type(selection.get(k)) is not int or selection[k] != hits[0][k] for k in ('body', 'shell'))):
            return False
        try:
            if _point(selection.get('point_m')) != point:
                return False
        except ValueError:
            return False
        for prefix in (('', 'source_') if draft else ('',)):
            gap, tol = selection.get(prefix + 'clearance_m'), selection.get(prefix + 'tolerance_m')
            if (type(gap) not in (float, int) or type(tol) not in (float, int)
                    or not 1e-10 <= tol < gap < math.inf):
                return False
        selected = hits[0]
    return math.isclose(volume, selected['volume_m3'], rel_tol=1e-8)


def _passage_faces(geometry):
    """Verify the worker's geometric partition before allowing any port roles."""
    source = geometry['source']
    openings = geometry['openings']
    ids = openings['face_ids']
    faces = geometry['faces']
    if (not isinstance(ids, list) or len(ids) < 2 or len(set(ids)) != len(ids)
            or len(ids) != source['rim_count'] or source['bounded_regions'] != 1
            or len({f['id'] for f in faces}) != len(faces)
            or not math.isclose(geometry['volume_m3'], source['passage_volume_m3'], rel_tol=1e-8)):
        raise ValueError('inconsistent_passage_topology')
    ports = [f for f in faces if f['id'] in ids]
    walls = [f for f in faces if f['id'] not in ids]
    if (len(ports) != len(ids) or not walls or any(f['planar'] is not True or f['loops'] != 1 for f in ports)
            or any(type(f['area_m2']) not in (int, float) or not 0 < f['area_m2'] < math.inf for f in faces)
            or not math.isclose(math.fsum(f['area_m2'] for f in walls), openings['wall_area_m2'], rel_tol=1e-8)):
        raise ValueError('inconsistent_passage_coverage')
    return ports


def _opening_assignment(candidates):
    """Find a perfect matching, then identify faces on alternating cycles."""
    bindings, owner = {}, {}

    def augment(role):
        # Search for a free opening, allowing earlier choices to move.
        queue, parent = deque([role]), {}
        while queue:
            current = queue.popleft()
            for face in candidates[current]:
                if face in parent:
                    continue
                parent[face] = current
                if face in owner:
                    queue.append(owner[face])
                    continue
                while face is not None:
                    current = parent[face]
                    previous = bindings.get(current)
                    bindings[current] = face
                    owner[face] = current
                    face = previous
                return True
        return False

    if not all(augment(role) for role in candidates):
        return {}, set()

    # Contract each matched edge. A face can change owner iff another
    # candidate of its owner leads back to it through other matched pairs.
    edges = {face: set(candidates[role]) - {face} for face, role in owner.items()}
    ambiguous = set()
    for start in edges:
        pending, seen = edges[start].copy(), set()
        while pending:
            face = pending.pop()
            if face == start:
                ambiguous.add(start)
                break
            seen.add(face)
            pending.update(edges[face] - seen)
    return ({} if ambiguous else bindings), ambiguous


def _match_openings(faces, selectors):
    """Only verified passage caps have a closed, mutually exclusive role inventory."""
    def usable(face):
        for key in ('outward_normal', 'centroid_m'):
            if key == 'centroid_m' and key not in face:
                continue
            vector = face.get(key)
            if (not isinstance(vector, list) or len(vector) != 3 or
                    not all(type(v) in (int, float) and math.isfinite(v) for v in vector)):
                return False
        return math.isclose(math.hypot(*face['outward_normal']), 1., abs_tol=1e-6)

    eligible = [face for face in faces if usable(face)]
    result = match_faces(eligible, selectors)
    candidates = result['candidates']
    bindings, ambiguous = {}, set()
    if len(candidates) == len(faces) == len(eligible) and all(candidates.values()):
        bindings, ambiguous = _opening_assignment(candidates)
    if bindings:
        result.update(status='matched', bindings=bindings, alternatives=[])
    else:
        result.update(status='confirmation_required', reason='all_openings_require_unique_roles',
                      bindings={}, alternatives=[f for f in faces if not ambiguous or f['id'] in ambiguous])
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
    point = None
    if 'OMP_CAVITY_POINT_M' in env:
        try:
            point = _point(geometry['source']['requested_point_m'])
        except (TypeError, ValueError, KeyError):
            point = None
        if point != json.loads(env['OMP_CAVITY_POINT_M']):
            return dict(status='blocked', reason='inconsistent_cavity_readback', audit=audit)
    if 'blocked' in geometry:
        return dict(status='blocked', reason=geometry['blocked'], geometry=geometry, audit=audit)
    volume = geometry.get('volume_m3')
    if (geometry.get('valid') is not True or geometry.get('closed') is not True
            or type(geometry.get('solid_count')) is not int or geometry['solid_count'] != 1
            or type(volume) not in (int, float) or not 0 < volume < math.inf or not geometry.get('faces')):
        return dict(status='blocked', reason='expected_one_closed_fluid_solid', geometry=geometry, audit=audit)
    if env['OMP_CAD_DOMAIN'] == 'cavity':
        if not _verified_cavity(geometry.get('source'), volume, point, 'OMP_DRAFT_STEP' in env):
            return dict(status='blocked', reason='inconsistent_cavity_readback', audit=audit)
    passage = env['OMP_CAD_DOMAIN'] == 'passage'
    faces = _passage_faces(geometry) if passage else geometry['faces']
    matched = _match_openings(faces, selectors) if passage else match_faces(faces, selectors)
    if passage and matched['bindings'] and any('id' in rule for rule in selectors.values()) and (
            'OMP_DRAFT_STEP' in env or any(len(ids) > 1 for ids in matched['candidates'].values())):
        # A STEP export may renumber faces. An index alone cannot identify the same physical opening.
        rules = {role: {k: v for k, v in rule.items() if k != 'id'} for role, rule in selectors.items()}
        if not all(rules.values()) or _match_openings(faces, rules)['bindings'] != matched['bindings']:
            matched.update(status='confirmation_required', reason='physical_opening_anchors_required',
                           bindings={}, alternatives=faces)
    return dict(**matched, geometry=geometry, audit=audit, frame='OCCT_global_SI', domain=env['OMP_CAD_DOMAIN'],
                connected_ports=sorted(matched['bindings']))


def _domain_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_domain_field")
    return fields


def inspect_candidates(step, executable, selectors, point=None):
    """One isolated native read. No draft, project or downstream eligibility."""
    from ._candidate_units import resolve_units
    from ._domain_candidates import FLAGS, decide, validate_rules, verify

    result = dict(FLAGS, status="blocked", bindings={}, clarifications=[])
    try:
        validate_rules(selectors)
        if point is not None:
            try:
                point = _point(point)
            except ValueError:
                raise ValueError("invalid_candidate_point_m") from None
        path = Path(step).resolve(strict=True)
        if path.suffix.lower() not in (".step", ".stp"):
            raise ValueError("domain_candidates_require_step")
        audit = audit_step_file(path)
        result["source_audit"] = audit
        resolution = resolve_units(path, audit)
        result["unit_resolution"] = resolution
        if not executable or not Path(executable).is_file():
            return dict(result, status="unavailable", reason="freecadcmd_not_found")
        reader = Path(__file__).resolve().with_name("freecad_worker.py")
        with tempfile.TemporaryDirectory(prefix="omp-domains-") as home:
            env = dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "FREECAD_USER_HOME",
                                 "TEMP", "TMP"), home)
            env.update(OMP_STEP_INPUT=str(path), OMP_CAD_READER=str(reader), OMP_CAD_DOMAIN="candidates",
                       OMP_DOMAIN_POINT=json.dumps(point), OMP_CAD_FORMAT="STEP")
            proc = subprocess.run([str(Path(executable).resolve()), "-c", _EXTRACT], cwd=home,
                                  env=build_minimal_env(extra=env), capture_output=True, timeout=90,
                                  stdin=subprocess.DEVNULL)
        marker = b"OMP_FEATURES="
        if (sha256_file(path) != audit["sha256"] or proc.returncode
                or proc.stdout.count(marker) != 1 or marker in (proc.stderr or b"")):
            raise ValueError("unverified_geometry_read")
        data = json.loads(proc.stdout.split(marker)[1].splitlines()[0], object_pairs_hook=_domain_fields)
        json.dumps(data, allow_nan=False)
        if "blocked" in data:
            return dict(result, reason=str(data["blocked"]))
        verify(data, resolution, point)
        decision = decide(data.pop("sources"), data.pop("regions"), point, selectors)
        return dict(result, **decision, partition=data)
    except subprocess.TimeoutExpired:
        return dict(result, reason="cad_timeout")
    except (OSError, ValueError, ArithmeticError, TypeError, IndexError, KeyError, AttributeError,
            RecursionError) as exc:
        return dict(result, reason=str(exc) if isinstance(exc, ValueError) else "unverified_geometry_read")
