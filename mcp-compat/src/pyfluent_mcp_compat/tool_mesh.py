"""MCP wrapper for the shared read-only offline HDF5 mesh auditor."""
from __future__ import annotations

from typing import Any

from omp_platform.mesh_audit import CELL_TYPE_MAP, audit_mesh_h5


async def audit_mesh_h5_tool(
    backend: Any,
    *,
    mesh_path: str,
    expected_boundaries: list[str] | None = None,
    density_boxes: dict[str, dict[str, float]] | None = None,
    reference_box: str | None = None,
) -> dict[str, Any]:
    """Async MCP wrapper around :func:`audit_mesh_h5` (no Fluent session required)."""
    del backend
    return audit_mesh_h5(
        mesh_path,
        expected_boundaries=expected_boundaries,
        density_boxes=density_boxes,
        reference_box=reference_box,
    )


__all__ = ["CELL_TYPE_MAP", "audit_mesh_h5", "audit_mesh_h5_tool"]
