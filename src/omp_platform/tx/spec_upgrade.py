"""Lossless v2 single-fluid -> v3 unified regional specification bridge.

Treats a single-fluid v2 case as a 1-fluid-region, 0-interface v3 RegionalSpec.
Explicitly fails closed on any v2-only physics, boundary, or mesh feature that
cannot be represented losslessly in schema_version=3 (never silently drops fields).
"""
from __future__ import annotations

import copy
import math
from typing import Any

from .simulation_spec import normalize_project


def _extract_v2_material(src: dict[str, Any], default_role: str) -> tuple[str, dict[str, Any]]:
    """Support canonical v2 `materials` dict as well as legacy singular `material` fixtures."""
    if "mixture" in src and src["mixture"] is not None:
        raise ValueError("v2_upgrade_unsupported:multi_species_mixture")
    if "materials" in src and src["materials"] is not None:
        mats = src["materials"]
        if not isinstance(mats, dict) or len(mats) != 1:
            raise ValueError("v2_upgrade_unsupported:single_material_required")
        mat_role, mat_raw = next(iter(mats.items()))
        if not isinstance(mat_raw, dict):
            raise ValueError("v2_upgrade_unsupported:invalid_material_entry")
    elif "material" in src and src["material"] is not None:
        mat_role = default_role
        mat_raw = src["material"]
        if not isinstance(mat_raw, dict):
            raise ValueError("v2_upgrade_unsupported:invalid_material_entry")
    else:
        raise ValueError("v2_upgrade_unsupported:missing_materials")

    if "species" in mat_raw or "fluent_database_mixture" in mat_raw:
        raise ValueError("v2_upgrade_unsupported:multi_species_mixture")
    if mat_raw.get("density_law") == "ideal-gas":
        raise ValueError("v2_upgrade_unsupported:compressible_ideal_gas")
    mat = copy.deepcopy(mat_raw)
    mat.pop("density_law", None)
    mat["kind"] = "fluid"
    return str(mat_role), mat


def upgrade_v2_to_v3(
    raw_v2: dict[str, Any],
    *,
    region_role: str | None = None,
    region_zone: str | None = None,
    material_role: str = "working-fluid",
    characteristic_length_m: float = 1.0,
    operating_pressure_pa: float = 101325.0,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert a raw schema_version=2 single-fluid project spec into a validated schema_version=3 spec.

    Rejects unsupported v2-only features explicitly instead of silently dropping physics.
    """
    if not isinstance(raw_v2, dict) or raw_v2.get("schema_version") != 2:
        raise ValueError("upgrade_v2_to_v3 requires a schema_version=2 project dict")
    if "mesh" in raw_v2 and raw_v2["mesh"] is not None:
        raise ValueError("v2_upgrade_unsupported:inline_mesh_recipe")
    if not (isinstance(characteristic_length_m, (int, float)) and not isinstance(characteristic_length_m, bool)
            and math.isfinite(float(characteristic_length_m)) and float(characteristic_length_m) > 0):
        raise ValueError("characteristic_length_m must be a positive finite number")
    if not (isinstance(operating_pressure_pa, (int, float)) and not isinstance(operating_pressure_pa, bool)
            and math.isfinite(float(operating_pressure_pa)) and float(operating_pressure_pa) > 0):
        raise ValueError("operating_pressure_pa must be a positive finite number")

    src = copy.deepcopy(raw_v2)
    source = dict(src["source"])
    if source.get("scale_factor") is not None:
        raise ValueError("v2_upgrade_unsupported:source_scale_factor")

    physics = dict(src["physics"])
    if physics.get("time_mode") != "steady":
        raise ValueError("v2_upgrade_unsupported:transient_time_mode")
    if physics.get("compressible"):
        raise ValueError("v2_upgrade_unsupported:compressible_flow")
    if physics.get("two_dim_space") == "axisymmetric":
        raise ValueError("v2_upgrade_unsupported:axisymmetric_2d")
    if physics.get("reactions") not in (None, "off"):
        raise ValueError("v2_upgrade_unsupported:volumetric_reactions")
    if physics.get("turbulent_schmidt") is not None:
        raise ValueError("v2_upgrade_unsupported:turbulent_schmidt")
    if physics.get("enhanced_wall"):
        raise ValueError("v2_upgrade_unsupported:enhanced_wall")
    physics.pop("compressible", None)
    physics.pop("two_dim_space", None)
    physics.pop("reactions", None)
    physics.pop("transient_formulation", None)
    if physics.get("operating_pressure_pa") is None:
        physics["operating_pressure_pa"] = float(operating_pressure_pa)

    mat_role, mat = _extract_v2_material(src, material_role)

    v2_regions = src.get("regions")
    if isinstance(v2_regions, dict) and v2_regions:
        if len(v2_regions) != 1:
            raise ValueError("v2_upgrade_unsupported:multiple_regions")
        inferred_zone = next(iter(v2_regions.keys()))
    else:
        inferred_zone = "fluid"
    resolved_role = region_role or "fluid"
    resolved_zone = region_zone or inferred_zone

    boundaries: dict[str, Any] = {}
    for role, bc in src["boundaries"].items():
        if bc.get("kind") == "axis" or bc.get("convert_from_kind") is not None:
            raise ValueError(f"v2_upgrade_unsupported:axis_boundary:{role}")
        if bc.get("hydraulic_diameter_m") is not None:
            raise ValueError(f"v2_upgrade_unsupported:hydraulic_diameter_m:{role}")
        if bc.get("mass_fractions") is not None:
            raise ValueError(f"v2_upgrade_unsupported:species_mass_fractions:{role}")
        if bc.get("supersonic_initial_gauge_pressure") is not None:
            raise ValueError(f"v2_upgrade_unsupported:supersonic_initial_gauge_pressure:{role}")
        bc_copy = dict(bc)
        bc_copy["region"] = resolved_role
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

    char_len = src.get("characteristic_length") or {
        "value": float(characteristic_length_m),
        "unit": "m",
        "origin": "v2-upgrade",
        "confirmed": True,
    }

    upgraded: dict[str, Any] = {
        "schema_version": 3,
        "source": source,
        "physics": physics,
        "materials": {mat_role: mat},
        "regions": {resolved_role: {"kind": "fluid", "material": mat_role, "zone": resolved_zone}},
        "interfaces": {},
        "boundaries": boundaries,
        "sources": {},
        "metrics": copy.deepcopy(metrics) if metrics else {},
        "characteristic_length": char_len,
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
        if not physics.get("energy") or not upgraded["metrics"]:
            raise ValueError("v2_upgrade_unsupported:regional_solve_requires_energy_and_metrics")
        sol = copy.deepcopy(src["solution"])
        if sol.get("initialization") == "resume" or sol.get("initial_relaxation"):
            raise ValueError("v2_upgrade_unsupported:regional_solve_requires_fresh_init")
        upgraded["execution"] = "regional_solve"
        upgraded["solution"] = sol

    # Fail-closed validation through the canonical v3 normalizer
    normalize_project(upgraded)
    return upgraded
