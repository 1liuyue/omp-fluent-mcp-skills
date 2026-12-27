"""Recognize round pipe ends of a single, confirmed STEP fluid solid in global SI."""
import math
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .step_audit import audit_step_file
from ..store import sha256_file


class _Input(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, strict=True)


class Inlet(_Input):
    center_m: list[float] = Field(min_length=3, max_length=3, strict=True)
    speed_m_s: float = Field(gt=0, strict=True)


class CommonPressure(_Input):
    gauge_pressure_Pa: float = Field(strict=True)


class PortRequest(_Input):
    input_unit: Literal['mm', 'm', 'cm']
    inlets: list[Inlet] = Field(min_length=1)
    outlets: CommonPressure


def bind_caps(caps, request, *, outlet_count, tolerance_m):
    """Caller confirms that every remaining circular pipe end is an outlet."""
    if type(outlet_count) is not int or outlet_count < 1 or len(caps) != len(request.inlets)+outlet_count:
        raise ValueError('unexpected_number_of_pipe_ends')
    if not math.isfinite(tolerance_m) or tolerance_m <= 0:
        raise ValueError('expected_positive_matching_tolerance')
    ports = {}
    used = set()
    for i, inlet in enumerate(request.inlets):
        matches = [j for j, c in enumerate(caps) if math.dist(c['centroid_m'], inlet.center_m) <= tolerance_m]
        if len(matches) != 1 or matches[0] in used:
            raise ValueError('ambiguous_or_missing_inlet_anchor')
        used.add(matches[0])
        ports[f'feed{i}'] = dict(caps[matches[0]], kind='velocity-inlet', speed_m_s=inlet.speed_m_s)
    others = sorted((c for j, c in enumerate(caps) if j not in used), key=lambda c: c['centroid_m'])
    for i, cap in enumerate(others):
        ports[f'exit{i}'] = dict(cap, kind='pressure-outlet', gauge_pressure_pa=request.outlets.gauge_pressure_Pa)
    return ports


def _round_cap(model, tag):
    occ = model.occ
    if model.getType(2, tag) != 'Plane' or len(occ.getCurveLoops(tag)[0]) != 1:
        return None
    edges = model.getBoundary([(2, tag)], oriented=False)
    if not edges or not all(model.getType(1, edge) == 'Circle' for _, edge in edges):
        return None
    area = occ.getMass(2, tag)
    circumference = sum(occ.getMass(1, edge) for _, edge in edges)
    if not math.isclose(circumference**2, 4*math.pi*area, rel_tol=1e-6):
        return None
    centroid = list(occ.getCenterOfMass(2, tag))
    normal = model.getNormal(tag, model.getParametrization(2, tag, centroid))
    if not math.isclose(float(np.linalg.norm(normal)), 1., abs_tol=1e-8):
        raise ValueError('invalid_normal')
    for _, edge in edges:
        adjacent = [int(i) for i in model.getAdjacencies(1, edge)[0] if i != tag]
        if len(adjacent) != 1 or model.getType(2, adjacent[0]) != 'Cylinder':
            raise ValueError('unconfirmed_circular_end')
    return dict(planar=True, loops=1, area_m2=area, diameter_m=4*area/circumference,
                centroid_m=centroid, outward_normal=normal.tolist())


def recognize_ports(step: Path, request: PortRequest, *, outlet_count, tolerance_m):
    from .occ_worker import run_occ

    return run_occ(step, request, dict(outlet_count=outlet_count, tolerance_m=tolerance_m))


def _recognize(step, request, *, outlet_count, tolerance_m):
    import gmsh

    audit = audit_step_file(step)
    if audit['reason'] != 'ok' or audit['length_unit'] != request.input_unit:
        raise ValueError('invalid_or_unconfirmed_step_unit')
    if gmsh.isInitialized():
        raise ValueError('gmsh_session_already_owned')
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.option.setString('Geometry.OCCTargetUnit', 'M')
        model = gmsh.model
        model.add('fluid')
        occ = model.occ
        solids = occ.importShapes(str(step))
        occ.synchronize()
        if len(solids) != 1 or solids[0][0] != 3 or len(occ.getSurfaceLoops(solids[0][1])[0]) != 1:
            raise ValueError('expected_one_fluid_solid_without_voids')
        volume = occ.getMass(*solids[0])
        shell = model.getBoundary(solids, oriented=False)
        if (not math.isfinite(volume) or volume <= 0 or set(shell) != set(model.getEntities(2))
                or model.getBoundary(shell, oriented=False)):
            raise ValueError('unclosed_or_extra_surfaces')
        caps = [c for _, t in shell if (c := _round_cap(model, t))]
        ports = bind_caps(caps, request, outlet_count=outlet_count, tolerance_m=tolerance_m)
        if sha256_file(step) != audit['sha256']:
            raise ValueError('step_changed_during_read')
        return dict(ports=ports, step_sha256=audit['sha256'], volume_m3=volume,
                    wall_area_m2=sum(occ.getMass(*face) for face in shell)-sum(c['area_m2'] for c in caps))
    finally:
        gmsh.finalize()
