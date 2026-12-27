"""Frozen 3D point diagnostics. No nearest-cell substitution or experimental answers."""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..eval.holdout import Digest, Key
from ..store import sha256_file
from ..verdicts import Verdict
from .internal_reference import committed
from .network_flow import network_seed
from .sections import cell_grid, probes


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


Vector = Annotated[list[float], Field(min_length=3, max_length=3)]


class VelocityPoint(_Strict):
    station_sha256: Digest
    xyz_m: Vector
    direction: Vector
    clearance_m: float = Field(gt=0)
    reduction: Literal["cell_constant_component"]
    unit: Literal["m/s"]

    @model_validator(mode="after")
    def unit_vector(self):
        if not math.isclose(math.hypot(*self.direction), 1., rel_tol=1.e-12):
            raise ValueError("unit_velocity_direction_required")
        return self

    def digest(self):
        raw = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return sha256(raw.encode()).hexdigest()


class ProbePlan(_Strict):
    snapshot_sha256: Digest
    points: dict[Key, VelocityPoint] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_points(self):
        if len({(*p.xyz_m, *p.direction) for p in self.points.values()}) != len(self.points):
            raise ValueError("duplicate_velocity_point")
        return self


def sample_components(grid, plan):
    xyz = np.array([p.xyz_m for p in plan.points.values()])
    ids, vectors, distances = probes(grid, xyz, "velocity", with_clearance=True)
    if vectors.shape != (len(xyz), 3):
        raise ValueError("three_velocity_components_required")
    rows = {}
    for i, (name, point) in enumerate(plan.points.items()):
        index = int(ids[i])
        distance = distances[i]
        if distance <= point.clearance_m:
            raise ValueError("insufficient_cell_clearance:" + name)
        component = float(vectors[i] @ point.direction)
        if not math.isfinite(component):
            raise ValueError("nonfinite_velocity_component")
        rows[name] = dict(value=component, unit=point.unit, cell_index_zero_based=index,
                          face_clearance_m=distance, definition_sha256=point.digest(),
                          station_sha256s=[point.station_sha256])
    return rows


def observe_velocity(run, native, plan_file, plan_sha256, *, solution=None, bend=False):
    raw = committed(Path(plan_file), plan_sha256)
    if bend:
        from .bend_grid import bend_level
        from .bend_probes import BendSurvey
        from .internal_flow import observe_internal_flow

        if solution is not None:
            raise ValueError("bend_requires_original_run")
        survey = BendSurvey.model_validate(raw)
        plan = survey.compile()
        (_, frame), level = bend_level(run, native)
        if frame != survey.frame.model_dump():
            raise ValueError("wrong_bend_frame")
        observation = observe_internal_flow(run)
        if (observation["wall_resolved"] is not True or not 0 <= observation["mass_error"] <= .001
                or any(observation[k] != level[k] for k in ("snapshot_sha256", "mesh_sha256", "cells"))):
            raise ValueError("unqualified_bend_source")
    else:
        plan = ProbePlan.model_validate(raw)
        observation = network_seed(run, native, solution)["observation"]
    return _read_components(solution or run, observation, plan, plan_sha256)


def _read_components(run, observation, plan, plan_sha256):
    if observation["snapshot_sha256"] != plan.snapshot_sha256:
        raise ValueError("wrong_probe_snapshot")
    if observation["stop"] != "converged" or set(observation["blockers"]) - {"flow_warnings"}:
        raise ValueError("unqualified_steady_probe_source")
    folder = Path(run).resolve(strict=True)/"solve/final"
    case, data = folder/"final.cas.h5", folder/"final.dat.h5"
    grid = cell_grid(case, data)
    if grid.n_cells != observation["cells"]:
        raise ValueError("wrong_probe_mesh")
    results = sample_components(grid, plan)
    if sha256_file(case) != observation["cas_sha256"] or sha256_file(data) != observation["dat_sha256"]:
        raise ValueError("changed_probe_fields")
    return dict(scope="steady_velocity_diagnostic", plan_sha256=plan_sha256, points=results,
                source={k: observation[k] for k in ("run_id", "snapshot_sha256", "mesh_sha256",
                         "receipt_sha256", "cas_sha256", "dat_sha256", "iterations", "blockers")},
                physical_verdict=Verdict.UNKNOWN.value)
