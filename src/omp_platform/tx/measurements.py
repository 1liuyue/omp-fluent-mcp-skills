"""Unified engineering MeasurementSpec and frozen ReferenceValuesSpec contract.

Define each engineering quantity once (surface, volume, or multi-wall force /
drag / lift / moment coefficient) and reuse it across solver report definitions,
live convergence monitors, reload verification, and post-processing reports.
"""
from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReferenceValuesSpec(_Strict):
    """Frozen Fluent `setup.reference_values` for dimensionless aerodynamic/thermal coefficients."""

    area_m2: float | None = Field(default=None, gt=0)
    density_kg_m3: float | None = Field(default=None, gt=0)
    velocity_m_s: float | None = Field(default=None, gt=0)
    length_m: float | None = Field(default=None, gt=0)
    depth_m: float | None = Field(default=None, gt=0)
    temperature_k: float | None = Field(default=None, gt=0)
    viscosity_pa_s: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def check_finite_and_nonempty(self) -> ReferenceValuesSpec:
        values = self.model_dump(exclude_none=True)
        if not values:
            raise ValueError("reference_values requires at least one positive SI reference quantity")
        for key, val in values.items():
            if not math.isfinite(float(val)):
                raise ValueError(f"reference_values.{key} must be finite")
        return self


FORCE_QUANTITIES = frozenset(
    {"drag", "lift", "force", "drag_coefficient", "lift_coefficient", "moment", "moment_coefficient"}
)
COEFFICIENT_QUANTITIES = frozenset({"drag_coefficient", "lift_coefficient", "moment_coefficient"})
MOMENT_QUANTITIES = frozenset({"moment", "moment_coefficient"})


_SCALARS = {
    "pressure_pa": ("pressure", "Pa"),
    "temperature_k": ("temperature", "K"),
    "velocity_magnitude_m_s": ("velocity-magnitude", "m/s"),
}
_REDUCTIONS = {
    "surface": {"area_average": "surface-areaavg", "mass_weighted_average": "surface-massavg",
                "min": "surface-facetmin", "max": "surface-facetmax"},
    "volume": {"volume_average": "volume-average", "min": "volume-min", "max": "volume-max"},
}


def measurement_contract(entry):
    """Return the expected report readback and SI unit for exactly one scalar."""
    kind, field, reduction = entry.get("kind"), entry.get("field"), entry.get("reduction")
    if entry.get("reference_role") is not None or entry.get("per_zone"):
        raise ValueError("measurement: reference_role and per_zone reports are unsupported")
    if kind == "force" and (quantity := entry.get("quantity")) in FORCE_QUANTITIES:
        scaled = quantity in COEFFICIENT_QUANTITIES
        return dict(quantity=quantity, scaled=scaled), ("1" if scaled else "N m" if quantity == "moment" else "N")
    if kind == "surface" and field == "mass_flow_kg_s" and reduction == "integral":
        return dict(report_type="surface-massflowrate"), "kg/s"
    if kind == "surface" and field == "volume_flow_m3_s" and reduction == "integral":
        return dict(report_type="surface-volumeflowrate"), "m^3/s"
    if kind == "surface" and reduction in _REDUCTIONS["surface"]:
        extra = {"total_pressure_pa": ("total-pressure", "Pa"),
                 **{axis + "_coordinate_m": (axis + "-coordinate", "m") for axis in "xyz"}}
        if field in extra:
            variable, unit = extra[field]
            return dict(report_type=_REDUCTIONS[kind][reduction], field=variable), unit
    if field not in _SCALARS or reduction not in _REDUCTIONS.get(kind, {}):
        raise ValueError(f"unsupported measurement: {kind}/{field}/{reduction}")
    variable, unit = _SCALARS[field]
    return dict(report_type=_REDUCTIONS[kind][reduction], field=variable), unit


def validate_measurement_targets(measurements, physics, regions, region_bindings=None):
    cells = {(region_bindings or {}).get(role) or (r.get("zone") if isinstance(r, dict) else None) or role:
             r.get("kind", "fluid") if isinstance(r, dict) else "fluid" for role, r in regions.items()}
    for name, entry in (measurements or {}).items():
        measurement_contract(entry)
        zones = entry.get("zones")
        if (not isinstance(zones, list) or not zones or not all(isinstance(z, str) and z.strip() for z in zones)
                or len(set(zones)) != len(zones)):
            raise ValueError(f"measurements.{name}: expected nonempty distinct zones")
        thermal = entry.get("field") == "temperature_k"
        if thermal and not physics.get("energy"):
            raise ValueError(f"measurements.{name}: temperature requires energy")
        if entry["kind"] == "volume" and (entry.get("plane") or any(
                z not in cells or (not thermal and cells[z] != "fluid") for z in zones)):
            raise ValueError(f"measurements.{name}: incompatible volume target")


def verify_measurement_values(targets, values):
    if not isinstance(values, dict) or set(values) != set(targets):
        raise ValueError("measurement_result_names_mismatch")
    for name, value in values.items():
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError(f"measurement_non_finite:{name}")


def verify_measurement_receipt(targets, methods):
    if not targets:
        return
    verify_measurement_values(targets, methods.get("measurements"))
    audit = methods.get("settings_audit")
    if not audit:
        raise ValueError("missing_measurement_readback")
    observed = audit[-1].get("observed_setup", {})
    units = {}
    for name, entry in targets.items():
        expected, units[name] = measurement_contract(entry)
        report = observed.get(entry["kind"] + "_reports", {}).get(name, {})
        if (not entry.get("zones") or sorted(entry["zones"]) != sorted(report.get("zones", []))
                or any(report.get(k) != v for k, v in expected.items())):
            raise ValueError(f"measurement_readback_mismatch:{name}")
    # Legacy surface and force receipts encode units in the verified field and output type.
    if ("measurement_units" in methods or any(v["kind"] == "volume" for v in targets.values())) and (
            methods.get("measurement_units") != units):
        raise ValueError("measurement_units_mismatch")


class PlaneSpec(_Strict):
    """Unbounded coordinate plane through the 3D domain, expressed in SI."""

    axis: Literal["x", "y", "z"]
    position_m: float = Field(allow_inf_nan=False)


class VolumeFractionIsoSurface(_Strict):
    phase: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,31}$')
    value: float = Field(gt=0, lt=1)


class MeasurementSpec(_Strict):
    """Unified declarative measurement spanning surface, volume, and force/coefficient quantities."""

    kind: Literal["surface", "volume", "force"]
    plane: PlaneSpec | None = None
    iso_surface: VolumeFractionIsoSurface | None = None
    entity_group: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = Field(default=None, min_length=1, max_length=64)
    roles: list[str] | None = Field(default=None, min_length=1, max_length=128)
    reference_role: str | None = Field(default=None, min_length=1, max_length=64)

    # Surface / Volume fields
    field: Literal[
        "pressure_pa",
        "x_coordinate_m", "y_coordinate_m", "z_coordinate_m",
        "total_pressure_pa",
        "volume_flow_m3_s",
        "temperature_k",
        "velocity_magnitude_m_s",
        "mass_flow_kg_s",
        "heat_rate_w",
        "wall_shear_pa",
        "y_plus",
        "turbulent_kinetic_energy_m2_s2",
    ] | None = None
    reduction: Literal[
        "area_average",
        "mass_weighted_average",
        "volume_average",
        "integral",
        "volume_integral",
        "min",
        "max",
        "sum",
    ] | None = None

    # Force / Coefficient fields
    quantity: Literal[
        "drag",
        "lift",
        "force",
        "drag_coefficient",
        "lift_coefficient",
        "moment",
        "moment_coefficient",
    ] | None = None
    force_vector: list[float] | None = Field(default=None, min_length=2, max_length=3)
    moment_center_m: list[float] | None = Field(default=None, min_length=2, max_length=3)
    moment_axis: list[float] | None = Field(default=None, min_length=3, max_length=3)
    per_zone: bool = False

    # Optional convergence / acceptance tolerances
    absolute_tol: float | None = Field(default=None, gt=0)
    relative_tol: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_measurement(self) -> MeasurementSpec:
        targets = sum(x is not None for x in (self.entity_group, self.role, self.roles, self.plane, self.iso_surface))
        if targets != 1:
            raise ValueError("measurement must specify exactly one target: entity_group, role, roles, plane or iso_surface")
        if self.iso_surface is not None:
            if (self.kind != "surface" or self.field not in ("x_coordinate_m", "y_coordinate_m", "z_coordinate_m")
                    or self.reduction not in ("area_average", "min", "max") or self.reference_role or self.per_zone):
                raise ValueError("iso_surface requires a scalar coordinate minimum, maximum or area average")
        if self.field and self.field.endswith("_coordinate_m") and self.kind != "surface":
            raise ValueError("coordinate measurements require a surface")
        if self.plane is not None and self.kind != "surface":
            raise ValueError("plane requires a surface measurement")

        measurement_contract(self.model_dump(exclude_none=True))
        if self.kind in ("surface", "volume"):
            if self.field is None or self.reduction is None:
                raise ValueError(f"{self.kind} measurement requires both field and reduction")
            if any(v is not None for v in (self.quantity, self.force_vector, self.moment_center_m, self.moment_axis)):
                raise ValueError(f"{self.kind} measurement forbids force/moment fields")
        else:
            if self.quantity is None:
                raise ValueError("force measurement requires quantity (drag, lift, drag_coefficient, ...)")
            if self.field is not None or self.reduction is not None:
                raise ValueError("force measurement forbids surface/volume field or reduction")
            if self.quantity in MOMENT_QUANTITIES:
                if self.moment_center_m is None or self.moment_axis is None:
                    raise ValueError(f"{self.quantity} requires moment_center_m and moment_axis")
                if not all(math.isfinite(float(x)) for x in self.moment_center_m):
                    raise ValueError("moment_center_m must contain finite numbers")
                norm = math.sqrt(sum(float(x) * float(x) for x in self.moment_axis))
                if not math.isfinite(norm) or norm <= 0.0:
                    raise ValueError("moment_axis must be a finite non-zero vector")
                self.moment_axis = [float(x) / norm for x in self.moment_axis]
            else:
                if self.force_vector is None:
                    raise ValueError(f"{self.quantity} requires force_vector")
                norm = math.sqrt(sum(float(x) * float(x) for x in self.force_vector))
                if not math.isfinite(norm) or norm <= 0.0:
                    raise ValueError("force_vector must be a finite non-zero vector")
                self.force_vector = [float(x) / norm for x in self.force_vector]
        return self


def validate_and_resolve_measurements(
    measurements: dict[str, dict[str, Any] | MeasurementSpec] | None,
    *,
    dimension: int,
    boundaries: dict[str, dict[str, Any]],
    bindings: dict[str, dict[str, Any]] | None,
    regions: dict[str, Any] | None = None,
    region_bindings: dict[str, str] | None = None,
    resolved_entity_groups: dict[str, dict[str, Any]] | None = None,
    vof_phases: tuple[str, ...] = (),
    reference_values: dict[str, Any] | ReferenceValuesSpec | None = None,
) -> dict[str, dict[str, Any]]:
    """Validate cross-field references (dimension, target zones, reference_values) and freeze zone lists."""
    if not measurements:
        return {}
    ref_dict = (
        reference_values.model_dump(exclude_none=True)
        if isinstance(reference_values, ReferenceValuesSpec)
        else dict(reference_values or {})
    )
    groups = resolved_entity_groups or {}
    resolved: dict[str, dict[str, Any]] = {}

    for name in sorted(measurements):
        raw = measurements[name]
        spec = raw if isinstance(raw, MeasurementSpec) else MeasurementSpec.model_validate(raw)

        # Validate vector dimensions
        if spec.force_vector is not None and len(spec.force_vector) != dimension:
            raise ValueError(f"measurements.{name}.force_vector length must match dimension={dimension}")
        if spec.moment_center_m is not None and len(spec.moment_center_m) != dimension:
            raise ValueError(f"measurements.{name}.moment_center_m length must match dimension={dimension}")

        # Validate reference_values requirements for dimensionless coefficients
        if spec.quantity in COEFFICIENT_QUANTITIES:
            required_refs = ["area_m2", "density_kg_m3", "velocity_m_s"]
            if spec.quantity == "moment_coefficient":
                required_refs.append("length_m")
            missing = [k for k in required_refs if ref_dict.get(k) is None]
            if missing:
                raise ValueError(
                    f"measurements.{name} ({spec.quantity}) requires reference_values: {missing}"
                )

        # Resolve target zones
        expected_entity = "cell_zone" if spec.kind == "volume" else "boundary"
        target_zones: list[str]
        if spec.iso_surface is not None:
            if spec.iso_surface.phase not in vof_phases or dimension != 3:
                raise ValueError(f"measurements.{name}: iso_surface requires a declared 3D VOF phase")
            if not name.isascii() or not name.isidentifier() or len(name) > 48:
                raise ValueError("iso_surface requires a short ASCII identifier")
            target_zones = ["omp_iso_" + name]
            if any(binding.get("zone") in target_zones for binding in (bindings or {}).values()):
                raise ValueError(f"measurements.{name}: iso_surface collides with a boundary")
        elif spec.plane is not None:
            if dimension != 3 or not name.isascii() or not name.isidentifier() or len(name) > 48:
                raise ValueError("plane requires a 3D domain and a short ASCII measurement identifier")
            target_zones = ["omp_plane_" + name]
            if any(binding.get("zone") in target_zones for binding in (bindings or {}).values()):
                raise ValueError(f"measurements.{name}: plane collides with a boundary")
        elif spec.entity_group is not None:
            if spec.entity_group not in groups:
                raise ValueError(f"measurements.{name}: unknown entity_group {spec.entity_group!r}")
            grp = groups[spec.entity_group]
            if grp["entity_type"] != expected_entity:
                raise ValueError(
                    f"measurements.{name}: {spec.kind} measurement requires {expected_entity} group, "
                    f"got {grp['entity_type']!r}"
                )
            target_zones = list(grp["zones"])
        else:
            role_list = [spec.role] if spec.role is not None else list(spec.roles or [])
            target_zones = []
            for r in role_list:
                if expected_entity == "boundary":
                    if r not in boundaries:
                        raise ValueError(f"measurements.{name}: unknown boundary role {r!r}")
                    if spec.kind == "force" and boundaries[r].get("kind") != "wall":
                        raise ValueError(f"measurements.{name}: force measurement requires wall boundary, got {r!r}")
                    z = (bindings or {}).get(r, {}).get("zone") or boundaries[r].get("zone") or r
                    target_zones.append(str(z))
                else:
                    if not regions or r not in regions:
                        raise ValueError(f"measurements.{name}: unknown region role {r!r}")
                    reg = regions[r]
                    z = (region_bindings or {}).get(r) or (reg.get("zone") if isinstance(reg, dict) else r) or r
                    target_zones.append(str(z))
            target_zones = sorted(set(target_zones))

        if spec.kind == "force":
            # Verify every resolved zone in an entity_group is a wall if known in boundaries
            zone_kind = {
                ((bindings or {}).get(r, {}).get("zone") or bc.get("zone") or r): bc.get("kind")
                for r, bc in boundaries.items()
            }
            non_walls = [z for z in target_zones if z in zone_kind and zone_kind[z] != "wall"]
            if non_walls:
                raise ValueError(f"measurements.{name}: force measurement includes non-wall zones {non_walls}")

        dumped = spec.model_dump(exclude_none=True)
        dumped["zones"] = target_zones
        if spec.kind == "force":
            dumped["scaled"] = spec.quantity in COEFFICIENT_QUANTITIES
        resolved[name] = dumped
    return resolved
