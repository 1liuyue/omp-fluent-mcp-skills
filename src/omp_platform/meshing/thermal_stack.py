"""Infer a prismatic series assembly from an audited SI STEP inspection.

The caller supplies the oriented process axis and the material order. Geometry
alone cannot distinguish a hot end from a cold end or identify a material.
"""
from __future__ import annotations

import math

from pydantic import Field, model_validator

from ..tx.spec_fields import _Strict, unit_direction


class LayerMaterial(_Strict):
    conductivity_w_m_k: float = Field(gt=0)


class StackRequest(_Strict):
    direction: list[float] = Field(min_length=3, max_length=3)
    materials: list[LayerMaterial] = Field(min_length=2)
    hot_k: float = Field(gt=0)
    cold_k: float = Field(gt=0)

    @model_validator(mode='after')
    def oriented(self):
        if self.hot_k <= self.cold_k:
            raise ValueError('hot_k must exceed cold_k')
        self.direction = unit_direction(self.direction, 'direction')
        return self


def _vector(values):
    if (not isinstance(values, list) or len(values) != 3
            or not all(type(x) in (int, float) and math.isfinite(x) for x in values)):
        raise ValueError('invalid_geometric_vector')
    return values


def _positive(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError('invalid_geometric_measure')
    return value


def _section_geometry(inspection, request):
    if (inspection.get('status') != 'ok' or inspection.get('coord_unit') != 'm'
            or not inspection.get('sha256')):
        raise ValueError('require_audited_si_geometry')
    axis = request.direction
    bodies = {str(t): b for t, b in inspection['bodies'].items()}
    n = len(request.materials)
    if len(bodies) != n or len(inspection['bodies']) != n:
        raise ValueError('material_region_count_mismatch')

    def project(v):
        return math.fsum(x * y for x, y in zip(_vector(v), axis, strict=True))

    # Relabel by physical position. The STEP entity numbers and insertion order are irrelevant.
    order = sorted(bodies, key=lambda t: project(bodies[t]['centroid_m']))
    index = {t: i for i, t in enumerate(order)}
    sections = {}
    sides = [0] * n
    for tag, face in inspection['faces'].items():
        if not face.get('planar') or str(face.get('id')) != str(tag):
            raise ValueError('unsupported_or_unidentified_surface')
        owners = [str(t) for t in face['owners']]
        if len(owners) not in (1, 2) or any(t not in index for t in owners):
            raise ValueError('unknown_face_owner')
        _positive(face['area_m2'])
        _vector(face['centroid_m'])
        internal = len(owners) == 2
        normal = _vector(face.get('plane_normal' if internal else 'outward_normal'))
        if not math.isclose(math.hypot(*normal), 1., abs_tol=1e-8):
            raise ValueError('invalid_unit_normal')
        cosine = project(normal)
        lo, hi = min(index[t] for t in owners), max(index[t] for t in owners)
        if not internal and abs(cosine) <= 1e-7:
            sides[lo] += 1
            continue
        if not math.isclose(abs(cosine), 1., abs_tol=1e-12, rel_tol=0.):
            raise ValueError('oblique_or_tapered_surface')
        if internal:
            if hi != lo + 1:
                raise ValueError('non_series_contact')
            cut = hi
        else:
            cut = 0 if cosine < 0 else n
            if lo != (0 if cut == 0 else n-1):
                raise ValueError('unexpected_end_or_partial_contact')
        if cut in sections:
            raise ValueError('ambiguous_cross_section')
        sections[cut] = face
    if len(sections) != n+1 or min(sides) < 3:
        raise ValueError('incomplete_cross_sections_or_walls')
    area = sections[0]['area_m2']
    lengths = []
    ordered = [bodies[t] for t in order]
    for i, body in enumerate(ordered):
        left, right = sections[i], sections[i+1]
        a, b = left['centroid_m'], right['centroid_m']
        delta = [y-x for x, y in zip(a, b, strict=True)]
        length = _positive(project(delta))
        center = [(x+y)/2 for x, y in zip(a, b, strict=True)]
        tol = max(1e-10, length * 1e-7)
        if (not math.isclose(area, right['area_m2'], rel_tol=1e-7)
                or not math.isclose(_positive(body['volume_m3']), length * area, rel_tol=1e-7)
                or math.dist(delta, [x*length for x in axis]) > tol
                or math.dist(center, body['centroid_m']) > tol):
            raise ValueError('inconsistent_prismatic_section')
        lengths.append(length)
    return ordered, sections, lengths


def stack_bindings(inspection, request):
    """Produce geometry-only constraints, reproducible on a fresh OCC import."""
    bodies, sections, lengths = _section_geometry(inspection, request)
    n = len(bodies)
    selectors = {}
    for name, end in (('hot', 0), ('cold', n)):
        f = sections[end]
        selectors[name] = [dict(area_m2=f['area_m2'], normal=f['outward_normal'], centroid_m=f['centroid_m'])]
    return dict(volumes={f'layer{i}': dict(volume_m3=b['volume_m3'], centroid_m=b['centroid_m'])
                         for i, b in enumerate(bodies)},
                selectors=selectors, remaining_walls={f'layer{i}': f'outer{i}' for i in range(n)},
                lengths_m=lengths, area_m2=sections[0]['area_m2'])
