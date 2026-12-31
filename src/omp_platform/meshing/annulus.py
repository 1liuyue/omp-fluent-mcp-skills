"""Geometric certificate shared by STEP routing, replay and forced Gmsh jobs."""
import math

import numpy as np

from ..geometry.features import match_faces


def _point(values):
    if len(values) != 3 or not all(type(x) in (float, int) and math.isfinite(x) for x in values):
        raise ValueError('invalid_annular_point')
    return np.asarray(values, dtype=float)


def _same(value, expected):
    return type(value) in (float, int) and math.isclose(value, expected, rel_tol=1e-6)


def _section(face):
    rims = face['circular_rims']
    if (face['planar'] is not True or type(face['loops']) is not int or face['loops'] != 2
            or face['surface'] != 'Plane'
            or rims.keys() != {'inner', 'outer'}):
        raise ValueError('invalid_annular_cap')
    for rim in rims.values():
        radius = rim['radius_m']
        if (type(radius) not in (int, float) or not 0 < radius < math.inf
                or not _same(rim['perimeter_m'], math.tau * radius)):
            raise ValueError('invalid_annular_rim')
    outer, inner = rims['outer'], rims['inner']
    a, b = _point(outer['center_m']), _point(inner['center_m'])
    R, r = outer['radius_m'], inner['radius_m']
    n = _point(face['outward_normal'])
    p = _point(face['probe_m'])
    area = math.pi * (R**2 - r**2)
    if (R <= r or not _same(face['area_m2'], area)
            or not _same(face['perimeter_m'], math.tau * (R + r))
            or not _same(face['hydraulic_diameter_m'], 2 * (R - r))
            or math.dist(_point(face['centroid_m']), (R**2*a - r**2*b)/(R**2 - r**2)) > 1e-8
            or abs(math.hypot(*n) - 1) > 1e-7 or abs((a-b) @ n) > 1e-8
            or abs((p-a) @ n) > 1e-8 or math.dist(p, a) >= R or math.dist(p, b) <= r):
        raise ValueError('inconsistent_annular_section')
    return a, b, R, r, n


def _verify(cad, recipe, kinds, ports, source):
    walls = [f for role, group in cad['roles'].items() if kinds[role] == 'wall' for f in group]
    if (len(ports) != 2 or len(walls) != 2 or cad['source_sha256'] != source['sha256']
            or cad['length_unit'] != source['coord_unit']
            or len({f['id'] for f in ports + walls}) != 4):
        raise ValueError('invalid_annular_domain')
    start, end = ports
    selectors = {f'{role}:{i}': rule for role, rules in recipe['selectors'].items()
                 for i, rule in enumerate(rules)}
    assigned = {f'{role}:{i}': face['id'] for role, group in cad['roles'].items()
                if role != recipe['remaining_wall'] for i, face in enumerate(group)}
    if match_faces(ports + walls, selectors)['bindings'] != assigned:
        raise ValueError('inconsistent_annular_roles')
    a, b, R, r, normal = _section(start)
    c, d, outer, inner, axis = _section(end)
    length = math.dist(a, c)
    shift = length * axis
    if (not length > 0 or math.dist(normal, -axis) > 1e-7
            or math.dist(c-a, shift) > 1e-8 or math.dist(d-b, shift) > 1e-8
            or not _same(R, outer) or not _same(r, inner)
            or not _same(cad['volume_m3'], length * start['area_m2'])):
        raise ValueError('inconsistent_annular_axis')
    by_id = {f['id']: f for f in walls}
    for side, center, radius in [('outer', a, R), ('inner', b, r)]:
        wall = by_id.pop(start['circular_rims'][side]['wall_id'])
        if (end['circular_rims'][side]['wall_id'] != wall['id']
                or wall['surface'] != 'Cylinder' or wall['planar'] is not False
                or not _same(wall['area_m2'], math.tau * radius * length)
                or math.dist(_point(wall['centroid_m']), center + shift/2) > 1e-8):
            raise ValueError('inconsistent_annular_wall')
    thickness = recipe['first_height_m'] * math.fsum(recipe['growth']**i for i in range(recipe['layers']))
    clearance = min(R-r-math.dist(a, b), outer-inner-math.dist(c, d))
    if (not _same(cad['total_thickness_m'], thickness) or clearance <= 2*thickness
            or math.isclose(clearance, 2*thickness, rel_tol=1e-12)):
        return 'annular_layer_clearance'
    for ball in recipe['refinements']:
        # Distance to the finite core. The inflated bore is strictly nested
        # inside the eroded outer circle, so at most one radial bound is active.
        delta = _point(ball['center_m']) - a
        z = delta @ axis
        radial = delta - z*axis
        gap = max(0., math.hypot(*radial) - (R-thickness), r+thickness - math.dist(radial, b-a))
        if math.hypot(gap, max(0., -z, z-length)) >= ball['radius_m']:
            return 'refinement_outside_annular_core'
    return None


def cap_exclusions(cad, recipe, kinds, source):
    openings = [(role, face) for role, group in cad['roles'].items() if kinds[role] != 'wall'
                for face in group]
    issues = ['requires_simple_planar_cap:' + role for role, face in openings
              if face['planar'] is not True or type(face['loops']) is not int or face['loops'] != 1
              or 'circular_rims' in face]
    if not issues:
        return []
    try:
        reason = _verify(cad, recipe, kinds, [f for _, f in openings], source)
    except (KeyError, AttributeError, TypeError, ValueError, ArithmeticError):
        return issues
    return [reason] if reason else []
