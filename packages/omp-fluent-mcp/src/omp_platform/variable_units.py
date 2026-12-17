"""Canonical VariableCatalog aliasing, Quantity unit guard & ExpressionBuilder helper.

Provides:
  - ``resolve_canonical_variable(name)``: resolves strings like ``"temperature"``,
    ``"SV_T"``, ``"velocity-magnitude"`` to ``ansys.units.variable_descriptor.VariableCatalog``
    entries when installed.
  - ``convert_quantity_to_si(value, unit)``: unit-safe conversion via ``ansys.units.Quantity``.
  - ``build_safe_expression(op, variable, locations)``: offline Fluent expression builder
    backed by ``ansys.fluent.core.offline.expressions.ExpressionBuilder`` (with clean fallback).
"""
from __future__ import annotations

from typing import Any

_ALIAS_TO_CATALOG_ATTR: dict[str, str] = {
    "temperature": "TEMPERATURE",
    "static-temperature": "TEMPERATURE",
    "statictemperature": "TEMPERATURE",
    "sv_t": "TEMPERATURE",
    "pressure": "PRESSURE",
    "static-pressure": "PRESSURE",
    "sv_p": "PRESSURE",
    "absolute-pressure": "ABSOLUTE_PRESSURE",
    "density": "DENSITY",
    "sv_density": "DENSITY",
    "velocity": "VELOCITY",
    "velocity-magnitude": "VELOCITY_MAGNITUDE",
    "mach-number": "MACH_NUMBER",
    "turbulent-kinetic-energy": "TURBULENT_KINETIC_ENERGY",
    "wall-yplus": "WALL_YPLUS",
}


def resolve_canonical_variable(name: str) -> dict[str, Any]:
    """Resolve a field name or SVAR alias to its VariableCatalog descriptor."""
    key = str(name or "").strip().lower().replace("_", "-")
    attr = _ALIAS_TO_CATALOG_ATTR.get(key) or _ALIAS_TO_CATALOG_ATTR.get(key.replace("-", "_"))
    try:
        from ansys.units.variable_descriptor import VariableCatalog

        if attr and hasattr(VariableCatalog, attr):
            desc = getattr(VariableCatalog, attr)
            return {
                "status": "ok",
                "input": name,
                "catalog_attr": attr,
                "descriptor_name": getattr(desc, "name", str(desc)),
                "dimension": str(getattr(desc, "dimension", "")),
                "descriptor": desc,
            }
        upper_attr = str(name or "").strip().upper().replace("-", "_").replace(" ", "_")
        if hasattr(VariableCatalog, upper_attr):
            desc = getattr(VariableCatalog, upper_attr)
            return {
                "status": "ok",
                "input": name,
                "catalog_attr": upper_attr,
                "descriptor_name": getattr(desc, "name", str(desc)),
                "dimension": str(getattr(desc, "dimension", "")),
                "descriptor": desc,
            }
    except Exception as exc:  # noqa: BLE001
        return {"status": "unavailable", "input": name, "error": str(exc)}
    return {"status": "unknown", "input": name, "catalog_attr": None}


def convert_quantity_to_si(value: float, unit: str) -> dict[str, Any]:
    """Convert ``(value, unit)`` to SI via ``ansys.units.Quantity``."""
    from ansys.units import Quantity

    q = Quantity(float(value), str(unit))
    si = q.to(q.units.si_units)
    return {
        "status": "ok",
        "input_value": float(value),
        "input_unit": str(unit),
        "si_value": float(si.value),
        "si_unit": str(si.units),
    }


def build_safe_expression(
    operation: str,
    variable: str,
    locations: list[str],
) -> dict[str, Any]:
    """Build a type-safe Fluent Named Expression string offline."""
    op_key = str(operation or "").strip().lower().replace("-", "_")
    locs = [str(x) for x in locations if str(x).strip()]
    if not locs:
        return {"status": "error", "error_code": "invalid_arguments", "message": "locations must be non-empty"}

    resolved = resolve_canonical_variable(variable)
    desc = resolved.get("descriptor")
    try:
        from ansys.fluent.core.offline.expressions import ExpressionBuilder

        builder = ExpressionBuilder()
        red = getattr(builder, "reductions", None)
        if red is not None and desc is not None and hasattr(red, op_key):
            expr = getattr(red, op_key)(desc, locs)
            return {
                "status": "ok",
                "source": "pyfluent.ExpressionBuilder",
                "expression": str(expr),
                "variable": resolved.get("catalog_attr"),
                "locations": locs,
            }
    except Exception:  # noqa: BLE001
        pass

    # Deterministic fallback matching Fluent Named Expression syntax
    op_map = {
        "area_ave": "AreaAve",
        "area_average": "AreaAve",
        "area_int": "AreaInt",
        "mass_ave": "MassAve",
        "mass_flow_ave": "MassFlowAve",
        "volume_ave": "VolumeAve",
        "min": "Minimum",
        "max": "Maximum",
    }
    fn_name = op_map.get(op_key)
    if fn_name is None:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"unsupported expression operation {operation!r}",
            "allowed_operations": sorted(op_map),
        }
    fluent_var = (
        resolved.get("descriptor_name")
        if resolved.get("status") == "ok" and resolved.get("descriptor_name")
        else str(variable)
    )
    return {
        "status": "ok",
        "source": "omp_platform.expression_fallback",
        "expression": f"{fn_name}({fluent_var},{locs!r})",
        "variable": fluent_var,
        "locations": locs,
    }
