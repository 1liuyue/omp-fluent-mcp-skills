"""Extract existing CFF values on their real cell or face support. No solver calls."""

from __future__ import annotations

from typing import Literal

import h5py
import numpy as np
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    model_validator,
)

from .cff_pair import _scalar, validate_pair
from .cff_transfer import require_self_contained
from .connectivity import connectivity, volume_grid, zone_ranges
from .postop import PostOp, _Fields, _zones

Vector = tuple[StrictFloat, StrictFloat, StrictFloat]


class CffSource(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["cff"]
    case: str | None = None
    run: str | None = None
    coord_unit: Literal["m"]
    zone: str | None = None
    zones: tuple[str, ...] | None = None
    output_unit: Literal["degC", "°C", "kPa", "MPa"] | None = None
    boundary: str | None = None
    phase: str = Field(default="phase-1", pattern=r"^phase-[1-9][0-9]*$")
    origin_m: Vector | None = None
    normal: Vector | None = None
    seeds_m: list[Vector] | None = Field(default=None, min_length=1, max_length=128)
    step_m: StrictFloat | None = Field(default=None, gt=0)
    steps: StrictInt = Field(default=500, gt=0, le=5000)
    iso_field: str | None = None
    iso_value: StrictFloat | None = None
    time_s: StrictFloat | None = None
    pressure_reference_pa: StrictFloat | None = None
    discontinuous: bool = False

    @model_validator(mode="after")
    def validate_target(self):
        if self.zones is not None and (not self.zones or len(set(self.zones)) != len(self.zones)
                                       or self.zone or self.boundary or self.seeds_m or self.iso_field):
            raise ValueError("VIZ_INVALID_REGIONS")
        if bool(self.case) == bool(self.run):
            raise ValueError("VIZ_CFF_SOURCE")
        if (self.origin_m is None) != (self.normal is None) or (self.iso_field is None) != (
            self.iso_value is None
        ):
            raise ValueError("VIZ_INCOMPLETE_TARGET")
        if sum(x is not None for x in (self.normal, self.boundary, self.seeds_m, self.iso_field)) > 1:
            raise ValueError("VIZ_AMBIGUOUS_TARGET")
        if (self.boundary or self.seeds_m) and self.zone or self.step_m and not self.seeds_m:
            raise ValueError("VIZ_AMBIGUOUS_TARGET")
        return self


_FIELDS = {
    "speed": ("velocity", "m/s"),
    "temperature": ("SV_T", "K"),
    "pressure": ("SV_P", "Pa"),
    "absolute_pressure": ("SV_P", "Pa"),
    "density": ("SV_DENSITY", "kg/m^3"),
    "yplus": ("SV_WALL_YPLUS", "1"),
    "wall_shear": ("SV_WALL_SHEAR", "Pa"),
    "vof": ("SV_VOF", "1"),
    "species": ("SV_Y", "1"),
    "vorticity": ("SV_VORTICITY", "1/s"),
    "q_criterion": ("SV_Q_CRITERION", "1/s^2"),
}


def _read(reader, source, field, component, span):
    if field not in _FIELDS:
        raise ValueError("VIZ_UNKNOWN_FIELD")
    key, unit = _FIELDS[field]
    if field == "species":
        if not component or not component.isdecimal():
            raise ValueError("VIZ_SPECIES_INDEX_REQUIRED")
        key += f"[{int(component)}]"
    elif component and field not in ("speed", "wall_shear", "vorticity"):
        raise ValueError("VIZ_INVALID_COMPONENT")

    def scalar(name):
        return reader.raw(source.phase + "/" + name, span.start, span.stop)

    vectors = None
    if key == "velocity":
        if reader.has(source.phase + "/SV_VELOCITY"):
            vectors = scalar("SV_VELOCITY")
        else:
            vectors = np.column_stack([scalar("SV_" + d) for d in "UVW"[: reader.dim]])
        if vectors.ndim != 2 or vectors.shape[1] not in {reader.dim, 3}:
            raise ValueError("VIZ_VECTOR_DIMENSION")
        values = np.linalg.norm(vectors, axis=1)
    else:
        if key == "SV_WALL_SHEAR" and not reader.has(source.phase + "/" + key):
            values = np.column_stack([scalar(key + "_" + d) for d in "XYZ"[: reader.dim]])
        else:
            values = scalar(key)
        if field in ("wall_shear", "vorticity") and values.ndim == 2:
            vectors = values
            values = np.linalg.norm(vectors, axis=1)
        if field == "absolute_pressure":
            if source.pressure_reference_pa is None:
                raise ValueError("VIZ_PRESSURE_REFERENCE_REQUIRED")
            values = values + source.pressure_reference_pa
    if component and field != "species":
        if vectors is None or component not in ("x", "y", "z") or "xyz".index(component) >= vectors.shape[1]:
            raise ValueError("VIZ_INVALID_COMPONENT")
        values = vectors[:, "xyz".index(component)]
    if values.ndim != 1 or not np.isfinite(values).all():
        raise ValueError("VIZ_INVALID_FIELD")
    return values, unit, vectors


def _paths(case, data, source, field):
    if source.phase != "phase-1" or field not in ("speed", "temperature", "pressure", "density"):
        raise ValueError("VIZ_PATH_FIELD")
    key, unit = _FIELDS[field]
    spec = (
        {"kind": "standard", "name": "velocity_magnitude_m_s"}
        if field == "speed"
        else {"kind": "cff-svar", "name": key}
    )
    op = {
        "field": spec,
        "target": {"kind": "streamline", "seeds_m": [list(s) for s in source.seeds_m]},
        "reduction": "sample",
    }
    result = PostOp(
        case, data, sample_limit=source.steps + 1, max_steps=source.steps, step_size_m=source.step_m
    ).execute({"lines": op})["lines"]
    return result, unit


def _verify_iso_connectivity(cells, start, adjacent):
    """VTK averages every incident cell. Reject any node with separated cell fans."""
    from collections import defaultdict

    owners = defaultdict(set)
    for index, cell in enumerate(cells, start):
        for face in cell:
            for node in face:
                owners[node].add(index)
    for incident in owners.values():
        pending = [incident.pop()]
        while pending and incident:
            current = pending.pop()
            neighbours = {
                other for other in incident if (min(current, other), max(current, other)) in adjacent
            }
            incident -= neighbours
            pending.extend(neighbours)
        if incident:
            raise ValueError("VIZ_DISCONNECTED_ISO_SUPPORT")


def extract(case, data, source, field, component, *, vectors_needed=False):
    """Return raw support, reconstruction evidence and measurement details."""
    with h5py.File(case) as cas, h5py.File(data) as dat:
        require_self_contained(cas)
        require_self_contained(dat)
        regional = "settings/Thread Variables" in cas
        checked = validate_pair(case, data, inspect_regions=regional)
        mesh, results = cas["meshes/1"], dat["results/1"]
        dim = checked["dimension"]
        boundary = source.boundary is not None
        location = "faces" if boundary else "cells"
        if source.phase + "/" + location not in results:
            raise ValueError("VIZ_PHASE_OR_LOCATION_UNAVAILABLE")
        zones = _zones(mesh, location)
        selected = source.boundary if boundary else source.zone
        if selected is None and len(zones) == 1:
            selected = next(iter(zones))
        if selected not in zones and not source.seeds_m:
            raise ValueError("VIZ_ZONE_REQUIRED")
        details = {
            "dimension": dim,
            "zone": selected,
            "phase": source.phase,
            "available_zones": list(zones),
            "available_fields": list(results[source.phase + "/" + location]),
            "time_s": source.time_s,
            "coord_unit": "m",
        }
        if source.seeds_m:
            if component or vectors_needed:
                raise ValueError("VIZ_PATH_FIELD")
            paths, unit = _paths(case, data, source, field)
            details.update(termination=[p["termination"] for p in paths])
            return {"samples": paths, "unit": unit}, details
        if boundary and zone_ranges(mesh)[selected][1]:
            raise ValueError("VIZ_EXPECTED_BOUNDARY")
        span = zones[selected]
        reader = _Fields(results, location, dim, _scalar(mesh.attrs[location[:-1] + "Count"]))
        values, unit, vectors = _read(reader, source, field, component, span)
        if source.output_unit:
            from ..viz.vizspec import _unit, _match
            _match(unit, source.output_unit, convert=True)
            _, factor, offset = _unit(source.output_unit)
            values = (values - offset) / factor
            details.update(source_unit=unit, output_unit=source.output_unit)
            unit = source.output_unit
        if vectors_needed and (vectors is None or component):
            raise ValueError("VIZ_VECTOR_REQUIRED")
        adjacent = set()
        points, faces, _, cells = connectivity(mesh, adjacent=adjacent)
        if boundary:
            loops = faces[span]
            if not all(len(f) >= dim for f in loops):
                raise ValueError("VIZ_SUPPORT_MISMATCH")
            areas = np.array(
                [
                    np.linalg.norm(np.diff(points[f], axis=0))
                    if dim == 2
                    else 0.5
                    * np.linalg.norm(
                        np.cross(points[f] - points[f[0]], points[np.roll(f, -1)] - points[f[0]]).sum(0)
                    )
                    for f in loops
                ]
            )
            details["measure"] = "length" if dim == 2 else "area"
        else:
            grid = volume_grid(points, cells[span])
            grid.cell_data["field"] = values
            grid.cell_data["owner"] = np.arange(span.start, span.stop)
            if vectors is not None:
                grid.cell_data["vector"] = vectors
            if source.normal is not None:
                n = np.asarray(source.normal)
                length = np.linalg.norm(n)
                if dim != 3 or not np.isfinite(length) or not length:
                    raise ValueError("VIZ_INVALID_NORMAL")
                grid = grid.slice(normal=n / length, origin=source.origin_m)
                details.update(origin_m=list(source.origin_m), normal=(n / length).tolist())
            elif source.iso_field:
                if dim != 3 or source.discontinuous or source.iso_field in ("vof", "yplus", "wall_shear"):
                    raise ValueError("VIZ_ISO_REQUIRES_CONTINUOUS_VOLUME")
                _verify_iso_connectivity(cells[span], span.start, adjacent)
                iso, iso_unit, _ = _read(reader, source, source.iso_field, None, span)
                grid.cell_data["iso"] = iso
                grid = grid.cell_data_to_point_data(pass_cell_data=True).contour(
                    [source.iso_value], scalars="iso"
                )
                details.update(iso_field=source.iso_field, iso_value=source.iso_value, iso_unit=iso_unit)
            elif dim != 2:
                raise ValueError("VIZ_PLANE_OR_SURFACE_REQUIRED")
            if not grid.n_cells:
                raise ValueError("VIZ_EMPTY_CUT")
            points = np.asarray(grid.points, float)[:, :dim]
            loops = grid.irregular_faces
            values = np.asarray(grid.cell_data["field"])
            if vectors is not None:
                vectors = np.asarray(grid.cell_data["vector"])
            areas = np.asarray(grid.compute_cell_sizes(length=False, volume=False)["Area"])
            details["measure"] = "area"
        if len(areas) != len(values) or not np.isfinite(areas).all() or np.any(areas <= 0):
            raise ValueError("VIZ_INVALID_AREAS")
        weight = details["measure"]
        details[weight + "_mean"] = float(np.average(values, weights=areas))
        details[weight + "_std"] = float(np.sqrt(np.average((values - details[weight + "_mean"])**2,
                                                                   weights=areas)))
        details["area_m2" if weight == "area" else "length_m"] = float(areas.sum())
        ids, inverse = np.unique(np.concatenate(loops), return_inverse=True)
        points = points[ids]
        loops = np.split(inverse.ravel(), np.cumsum([len(f) for f in loops])[:-1])
        normal = details.get("normal")
        support = {
            "points_m": points,
            "values": values,
            "unit": unit,
            "faces": [f.tolist() for f in loops],
            "normal": normal,
            "association": "cell",
            "source_indices": (np.arange(span.start, span.stop) if boundary else
                               grid.cell_data["owner"]).tolist(),
        }
        if vectors_needed:
            support["vectors"] = vectors
        if not (
            boundary or source.discontinuous or source.iso_field or field in ("vof", "yplus", "wall_shear")
        ):
            support.update(owners=grid.cell_data["owner"], adjacent=adjacent)
        return support, details
