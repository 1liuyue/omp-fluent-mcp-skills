"""Bounded live field-data extraction and field-reduction tools."""
from __future__ import annotations

from typing import Any, Literal

from .receipts import persist_measurement


async def get_field_data_tool(
    backend: Any,
    *,
    field_name: str,
    surfaces: list[str],
    kind: Literal["scalar", "vector"] = "scalar",
    node_value: bool = False,
    boundary_value: bool = False,
    sample_limit: int = 16,
    include_stats: bool = True,
    receipt_run_dir: str | None = None,
) -> dict[str, Any]:
    """Read one field request as bounded samples plus finite statistics."""
    result = await backend.get_field_data(
        field_name=field_name,
        surfaces=surfaces,
        kind=kind,
        node_value=node_value,
        boundary_value=boundary_value,
        sample_limit=sample_limit,
        include_stats=include_stats,
    )
    if receipt_run_dir and result.get("status") == "ok":
        return persist_measurement(receipt_run_dir, "get_field_data", result)
    return result


async def compute_field_reduction_tool(
    backend: Any,
    *,
    operation: str,
    expression: str | None = None,
    condition: str | None = None,
    locations: list[str] | None = None,
    weight: str | None = None,
    units: str | None = None,
    receipt_run_dir: str | None = None,
) -> dict[str, Any]:
    """Run one declared field reduction (area/mass/volume/sum/min/max)."""
    result = await backend.compute_field_reduction(
        operation=operation,
        expression=expression,
        condition=condition,
        locations=locations,
        weight=weight,
        units=units,
    )
    if receipt_run_dir and result.get("status") == "ok":
        return persist_measurement(receipt_run_dir, "compute_field_reduction", result)
    return result


__all__ = ["compute_field_reduction_tool", "get_field_data_tool"]
