"""Lossless v2 single-fluid -> v3 unified regional specification bridge.

Treats a single-fluid v2 case as a 1-fluid-region, 0-interface v3 RegionalSpec so future
compilers, studies, and balance audits can converge onto one strongly-typed IR.
"""
from __future__ import annotations

import copy
import math
from typing import Any

from .simulation_spec import normalize_project


def upgrade_v2_to_v3(
    raw_v2: dict[str, Any],
    *,
    region_role: str = "fluid",
    region_zone: str = "fluid",
    material_role: str = "working-fluid",
    characteristic_length_m: float = 1.0,
    operating_pressure_pa: float = 101325.0,
) -> dict[str, Any]:
    """Convert a raw schema_version=2 single-fluid project spec into a validated schema_version=3 spec.

    Rejects unsupported v2-only features (multi-species mixtures, inline mesh recipes) explicitly
    instead of silently dropping physics.
    """
    if not isinstance(raw_v2, dict) or raw_v2.get("schema_version") != 2:
        raise ValueError("upgrade_v2_to_v3 requires a schema_version=2 project dict")
    if "mixture" in raw_v2 and raw_v2["mixture"] is not None:
        raise ValueError("v2_upgrade_unsupported:multi_species_mixture")
    if "mesh" in raw_v2 and raw_v2["mesh"] is not None:
        raise ValueError("v2_upgrade_unsupported:inline_mesh_recipe")
    if not (isinstance(characteristic_length_m, (int, float)) and not isinstance(characteristic_length_m, bool)
            and math.isfinite(float(characteristic_length_m)) and float(characteristic_length_m) > 0):
        raise ValueError("characteristic_length_m must be a positive finite number")
    if not (isinstance(operating_pressure_pa, (int, float)) and not isinstance(operating_pressure_pa, bool)
            and math.isfinite(float(operating_pressure_pa)) and float(operating_pressure_pa) > 0):
        raise ValueError("operating_pressure_pa must be a positive finite number")

    src = copy.deepcopy(raw_v2)
    physics = dict(src["physics"])
    if physics.get("operating_pressure_pa") is None:
        physics["operating_pressure_pa"] = float(operating_pressure_pa)
    # Remove v2-only keys not present in RegionalPhysics
    physics.pop("turbulent_schmidt", None)
    physics.pop("enhanced_wall", None)

    mat = dict(src["material"])
    mat["kind"] = "fluid"

    boundaries: dict[str, Any] = {}
    for role, bc in src["boundaries"].items():
        bc_copy = dict(bc)
        bc_copy["region"] = region_role
        boundaries[role] = bc_copy

    acceptance = {
        k: v
        for k, v in src["acceptance"].items()
        if k in {
            "mass_balance_rel_tol",
            "energy_balance_rel_tol",
            "energy_balance_abs_tol_w",
            "energy_reference_w",
        }
        and v is not None
    }

    upgraded: dict[str, Any] = {
        "schema_version": 3,
        "source": src["source"],
        "physics": physics,
        "materials": {material_role: mat},
        "regions": {region_role: {"kind": "fluid", "material": material_role, "zone": region_zone}},
        "interfaces": {},
        "boundaries": boundaries,
        "sources": {},
        "metrics": {},
        "characteristic_length": {
            "value": float(characteristic_length_m),
            "unit": "m",
            "origin": "v2-upgrade",
            "confirmed": True,
        },
        "acceptance": acceptance,
        "resources": src["resources"],
        "confirmed": bool(src.get("confirmed", True)),
        "origin": str(src.get("origin") or "v2-upgrade"),
    }
    if src.get("project_slug"):
        upgraded["project_slug"] = src["project_slug"]
    if src.get("title"):
        upgraded["title"] = src["title"]
    if src.get("solution") is not None:
        upgraded["execution"] = "regional_solve"
        upgraded["solution"] = src["solution"]

    # Fail-closed validation through the canonical v3 normalizer
    normalize_project(upgraded)
    return upgraded
