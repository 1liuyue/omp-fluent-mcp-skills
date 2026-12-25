"""Identity and integral checks shared by setup, reload and offline thermal replay."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass

import numpy as np

from .connectivity import check_contact_pair, face_area_blocks, nci_zones


@dataclass(frozen=True)
class Contact:
    role: str
    source_a: str
    source_b: str
    owner_a: int
    owner_b: int
    connection: str


def _parent_zone(ids, count, starts, sources):
    """pf0/pf1 store one-based global face IDs, not zone IDs or local offsets."""
    if count <= 0 or ids.shape != (count,) or ids.dtype.kind not in 'iu':
        raise ValueError('invalid_nci_parent_layout')
    pos = bisect_right(starts, int(ids[0])) - 1
    if pos < 0:
        raise ValueError('unknown_nci_parent')
    first = starts[pos]
    name, last = sources[first]
    if last - first + 1 > count:
        raise ValueError('incomplete_nci_parent_coverage:' + name)
    covered = np.zeros(last - first + 1, dtype=bool)
    for start in range(0, count, 65536):
        chunk = ids[start:start + 65536]
        if chunk.min() < first or chunk.max() > last:
            raise ValueError('mixed_nci_parent_zones:' + name)
        covered[chunk - first] = True
    if not covered.all():
        raise ValueError('incomplete_nci_parent_coverage:' + name)
    return name


def _parent_pairs(nci, contacts, faces, spans):
    sources = {}
    for c in contacts:
        if c.connection == 'nonconformal':
            for name in (c.source_a, c.source_b):
                span = spans[name][0]
                sources[span.start + 1] = (name, span.stop)
    starts = sorted(sources)
    pairs = {}
    for name, group in nci.items():
        face = faces[name]
        if face['zoneType'] != 3 or group.name.rsplit('/', 1)[1] != str(face['id']):
            raise ValueError('invalid_nci_wall:' + name)
        span = spans[name][0]
        if 'pf0' not in group or 'pf1' not in group:
            raise ValueError('missing_nci_parents:' + name)
        key = tuple(_parent_zone(group[k], span.stop - span.start, starts, sources) for k in ('pf0', 'pf1'))
        if key in pairs:
            raise ValueError('nonconformal_pair_ambiguous:' + name)
        pairs[key] = name
    return pairs


def resolve_contacts(mesh, faces, spans, contacts, depth_m, *, expected=None, temperatures=None, allow_extra_nci=False):
    """Resolve all ordered wall pairs once and stream the selected area integrals."""
    if expected is not None and (not isinstance(expected, dict) or expected.keys() != {c.role for c in contacts}):
        raise ValueError('incomplete_contact_walls')
    if not contacts:
        return {}, {}
    has_nc = any(c.connection == 'nonconformal' for c in contacts)
    nci = nci_zones(mesh, spans) if (has_nc or not allow_extra_nci) else {}
    pairs = _parent_pairs(nci, contacts, faces, spans) if nci else {}
    walls = {}
    wanted = set()
    for c in contacts:
        a, b = c.source_a, c.source_b
        nonconformal = c.connection == 'nonconformal'
        if nonconformal:
            if a == b or a in wanted or b in wanted:
                raise ValueError('invalid_contact_binding:' + c.role)
            for name, owner in ((a, c.owner_a), (b, c.owner_b)):
                face = faces[name]
                if face['zoneType'] != 24 or face['c0'] != owner or face['c1'] or face['shadowZoneId']:
                    raise ValueError('nonconformal_source_not_consumed:' + name)
            if (a, b) not in pairs or (b, a) not in pairs:
                raise ValueError('nonconformal_pair_missing:' + c.role)
            wanted.update((a, b))
            a, b = pairs.pop((a, b)), pairs.pop((b, a))
        if a == b or a in wanted or b in wanted:
            raise ValueError('invalid_contact_binding:' + c.role)
        check_contact_pair(faces, a, b, c.owner_a, c.owner_b, nonconformal=nonconformal)
        sa, sb = spans[a][0], spans[b][0]
        if sa.stop - sa.start != sb.stop - sb.start:
            raise ValueError('regional_contact_size_mismatch:' + c.role)
        if expected is not None:
            saved = expected[c.role]
            if (not isinstance(saved, dict) or saved.get('a') != a or saved.get('b') != b
                    or saved.get('connection', 'conformal') != c.connection):
                raise ValueError('invalid_contact_binding:' + c.role)
        walls[c.role] = dict(a=a, b=b, connection=c.connection)
        wanted.update((a, b))
    if pairs:
        raise ValueError('unclaimed_nci_walls')

    areas = dict.fromkeys(wanted, 0.)
    weighted = {wall[side]: 0. for wall in walls.values() for side in ('a', 'b')} if temperatures is not None else {}
    for name, start, weights in face_area_blocks(mesh, spans, nci, wanted, depth_m):
        areas[name] += float(weights.sum())
        if name in weighted:
            t = temperatures[start:start + len(weights)]
            if len(t) != len(weights) or not np.isfinite(t).all() or (t <= 0).any():
                raise ValueError('incomplete_interface_temperature:' + name)
            weighted[name] += float(np.dot(weights, t))
    readings = {}
    for c in contacts:
        wall = walls[c.role]
        a, b = wall['a'], wall['b']
        aa, ab = areas[a], areas[b]
        if not (math.isfinite(aa) and aa > 0 and math.isclose(aa, ab, rel_tol=1e-6)):
            raise ValueError('regional_interface_area_mismatch:' + c.role)
        if c.connection == 'nonconformal' and not (math.isclose(aa, areas[c.source_a], rel_tol=1e-6)
                                                  and math.isclose(ab, areas[c.source_b], rel_tol=1e-6)):
            raise ValueError('nonconformal_partial_overlap_unverified:' + c.role)
        wall['area_m2'] = .5 * (aa + ab)
        if expected is not None and ('area_m2' in expected[c.role] or c.connection == 'nonconformal'):
            saved_area = expected[c.role].get('area_m2')
            if type(saved_area) not in (float, int) or not math.isclose(wall['area_m2'], saved_area, rel_tol=1e-9):
                raise ValueError('regional_interface_area_mismatch:' + c.role)
        if temperatures is not None:
            ta, tb = weighted[a] / aa, weighted[b] / ab
            if not math.isfinite(ta) or not math.isfinite(tb):
                raise ValueError('invalid_interface_temperature:' + c.role)
            readings[c.role] = dict(side_a_k=ta, side_b_k=tb, area_a_m2=aa, area_b_m2=ab, jump_a_minus_b_k=ta-tb)
    return walls, readings
