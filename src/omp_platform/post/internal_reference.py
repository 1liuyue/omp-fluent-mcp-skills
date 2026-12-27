"""Blind scoring of port recognition or smooth-pipe friction against committed reference data."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Literal

from pydantic import Field, PositiveFloat

from ..tx.spec_compiler import _unique_fields
from ..tx.spec_fields import _Strict
from .friction import compare_friction


class ReferencePort(_Strict):
    role: Literal['inlet','outlet']
    center_m: list[float] = Field(min_length=3, max_length=3)
    outward_unit_normal: list[float] = Field(min_length=3, max_length=3)
    area_m2: PositiveFloat


class DomainReference(_Strict):
    salt_hex: str | None = None
    volume_m3: PositiveFloat
    ports: list[ReferencePort] = Field(min_length=2)


def committed(path, expected_sha256):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('reference_commitment_mismatch')
    return json.loads(raw, object_pairs_hook=_unique_fields)


def compare_geometry(geometry, answer, *, center_tol_m=1e-6, relative_tol=1e-4, normal_tol=1e-4):
    truth = DomainReference.model_validate(answer)
    ports = geometry['ports']
    if (len(ports) != len(truth.ports) or
            not all(math.isfinite(v) and v>0 for v in (center_tol_m,relative_tol,normal_tol))):
        raise ValueError('invalid_geometry_comparison')
    used = set()
    reports = {}
    for name, p in ports.items():
        matches = [i for i,r in enumerate(truth.ports) if math.dist(p['centroid_m'], r.center_m) < center_tol_m]
        if len(matches) != 1 or matches[0] in used:
            raise ValueError('port_reference_not_one_to_one')
        used.add(matches[0])
        row = truth.ports[matches[0]]
        if not math.isclose(math.hypot(*row.outward_unit_normal), 1., abs_tol=1e-7):
            raise ValueError('reference_normal_is_not_unit_length')
        role = {'velocity-inlet':'inlet','pressure-outlet':'outlet'}[p['kind']]
        area_error = abs(p['area_m2']/row.area_m2-1)
        direction_error = math.dist(p['outward_normal'], row.outward_unit_normal)
        reports[name] = dict(center_error_m=math.dist(p['centroid_m'], row.center_m), role_matches=role==row.role,
                             normal_error=direction_error, area_relative_error=area_error,
                             matches=role==row.role and area_error<relative_tol and direction_error<normal_tol)
    dv = abs(geometry['volume_m3']/truth.volume_m3-1)
    return dict(ports=reports, volume_relative_error=dv,
                matches=dv<relative_tol and all(p['matches'] for p in reports.values()))


def score_experiment(observations, answer, *, relative_tol=.05, reynolds_tol=.001, min_r_squared=.999):
    cases = answer['cases']
    if not cases or len(cases) != len(observations) or not answer.get('source'):
        raise ValueError('incomplete_experimental_series')
    matched = set()
    results = {}
    for row in observations:
        name = row['run_id']
        fit = row['fit']
        if not fit or name in results or row['stop'] != 'converged' or row['wall_resolved'] is not True:
            raise ValueError('unqualified_series_member')
        candidates = [i for i,c in enumerate(cases)
                      if type(c['re_D']) in (int,float) and c['re_D']>0 and abs(fit['re_D']/c['re_D']-1)<=reynolds_tol]
        if len(candidates) != 1 or candidates[0] in matched:
            raise ValueError('missing_or_ambiguous_reynolds_number')
        matched.add(candidates[0])
        ref = cases[candidates[0]]
        result = compare_friction(fit, ref, relative_tol=relative_tol, reynolds_tol=reynolds_tol,
                                  min_r_squared=min_r_squared)
        results[name] = dict(reference=ref, predicted=fit, **result)
    return dict(source=answer['source'], relative_tol=relative_tol, reynolds_tol=reynolds_tol,
                min_r_squared=min_r_squared, cases=results,
                all_within_tolerance=all(r['within_tolerance'] for r in results.values()))
