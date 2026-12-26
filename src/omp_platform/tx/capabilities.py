"""Shared CFD capability registry and 6-axis orthogonal physical well-posedness checker.

Capabilities are registered as reusable, orthogonal physical primitives — never
hardcoded engineering case archetypes. Every capability carries its own fine-grained
`qualification_key` so newly introduced physics models cannot silently inherit live
SP0 verification status from older solver operations.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class CapabilitySpec:
    capability_id: str
    category: str
    summary: str
    qualification_key: str
    schema_versions: tuple[int, ...] = (2, 3)
    requires: tuple[str, ...] = ()
    conflicts_with: tuple[str, ...] = ()
    required_actions: tuple[str, ...] = ("solve",)
    wave_status: str = "implemented"

    def to_dict(self) -> dict[str, Any]:
        row = asdict(self)
        row["schema_versions"] = list(self.schema_versions)
        row["requires"] = list(self.requires)
        row["conflicts_with"] = list(self.conflicts_with)
        row["required_actions"] = list(self.required_actions)
        return row


CAPABILITY_REGISTRY: tuple[CapabilitySpec, ...] = (
    CapabilitySpec("multiphase.vof", "multiphase", "Vented two-phase volume of fluid",
                   "vof_phase_binding", (3,), requires=("solver.pressure_based",),
                   required_actions=("solve", "qualify"), wave_status="offline"),
    CapabilitySpec("multiphase.vof_transient", "multiphase", "Implicit VOF with per-step phase inventories",
                   "vof_transient_storage", (3,), requires=("multiphase.vof", "time.transient"),
                   required_actions=("solve", "qualify"), wave_status="offline"),
    CapabilitySpec("initialization.volume_fraction_patch", "initialization",
                   "Initialize a phase fraction inside and outside an SI cell register",
                   "vof_patch_readback", (3,), requires=("multiphase.vof",), wave_status="offline"),
    CapabilitySpec("measurement.iso_surface", "measurement", "Phase-fraction isosurface coordinate reports",
                   "vof_isosurface", (3,), requires=("multiphase.vof",), wave_status="offline"),
    CapabilitySpec("conservation.phase_inventory", "conservation", "Phase inventory and absolute vent mass balance",
                   "vof_inventory", (3,), requires=("multiphase.vof",), wave_status="offline"),
    CapabilitySpec("mesh.regional_scale", "mesh", "Verify native CFF scale and SI bounds after import",
                   "regional_mesh_scale", (3,)),
    CapabilitySpec("turbulence.sst_options", "turbulence", "SST curvature and production controls",
                   "regional_sst_options", (3,), requires=("turbulence.sst_k_omega",)),
    CapabilitySpec("measurement.moment", "measurement", "Dimensional moment about a frozen centre and axis",
                   "measurement_moment", requires=("measurement.force_coefficient",)),
    CapabilitySpec("measurement.volume_flow", "measurement", "Signed volumetric flow surface integral",
                   "measurement_volume_flow", requires=("measurement.surface",)),
    CapabilitySpec("wall.two_sided", "boundary", "Paired no-slip walls on distinct isothermal fluid regions",
                   "wall_two_sided", (3,)),
    CapabilitySpec("wall.rotating", "boundary", "Absolute angular wall velocity about a declared axis",
                   "wall_rotation", (3,)),
    CapabilitySpec(
        capability_id="mesh.scale_mm_to_m",
        category="mesh",
        summary="Millimetre mesh import with native SI bounds verified on reload",
        qualification_key="mesh_scale_mm_to_m",
    ),
    # --- Solver ---
    CapabilitySpec(
        capability_id="solver.pressure_based",
        category="solver",
        summary="Pressure-based Navier-Stokes flow solver",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="solver.conduction",
        category="solver",
        summary="Pure solid thermal conduction without flow equations",
        qualification_key="regional_conduction",
        schema_versions=(3,),
        requires=("thermal.energy",),
    ),
    CapabilitySpec(
        capability_id="solver.density_based",
        category="solver",
        summary="Density-based compressible flow solver (implicit/explicit)",
        qualification_key="solver_density_based",
        schema_versions=(2, 3),
        requires=("thermal.energy", "density.ideal_gas"),
        wave_status="implemented",
    ),
    # --- Time ---
    CapabilitySpec(
        capability_id="time.steady",
        category="time",
        summary="Steady-state iterative solver execution",
        qualification_key="solve_stage",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="time.transient",
        category="time",
        summary="Unsteady dual-time-stepping transient solver",
        qualification_key="solve_transient_dual_time",
        required_actions=("solve", "qualify"),
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="time.multistage_steady_to_transient",
        category="time",
        summary="Controlled multi-stage steady-to-transient handoff with inherited solution and stage BC updates",
        qualification_key="stage_steady_to_transient",
        required_actions=("solve", "qualify"),
        schema_versions=(2,),
        requires=("time.steady", "time.transient"),
    ),
    # --- Turbulence ---
    CapabilitySpec(
        capability_id="turbulence.laminar",
        category="turbulence",
        summary="Laminar viscous flow",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="turbulence.sst_k_omega",
        category="turbulence",
        summary="Menter SST k-omega two-equation RANS turbulence model",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="turbulence.k_epsilon_realizable",
        category="turbulence",
        summary="Realizable k-epsilon RANS turbulence model",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="turbulence.spalart_allmaras",
        category="turbulence",
        summary="Spalart-Allmaras one-equation aerospace RANS model",
        qualification_key="turbulence_spalart_allmaras",
        schema_versions=(2, 3),
        wave_status="implemented",
    ),
    # --- Thermal & Radiation ---
    CapabilitySpec(
        capability_id="thermal.energy",
        category="thermal",
        summary="Energy transport equation",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="thermal.viscous_heating",
        category="thermal",
        summary="Explicit viscous heating for pressure-based compressible flow",
        qualification_key="energy_viscous_heating",
        requires=("solver.pressure_based", "density.ideal_gas", "thermal.energy"),
        schema_versions=(2,),
    ),
    CapabilitySpec(
        capability_id="radiation.p1",
        category="radiation",
        summary="P1 radiative heat transfer model",
        qualification_key="regional_radiation_p1",
        schema_versions=(3,),
        requires=("thermal.energy",),
    ),
    CapabilitySpec(
        capability_id="radiation.do",
        category="radiation",
        summary="Discrete Ordinates (DO) radiative heat transfer model",
        qualification_key="regional_radiation_do",
        schema_versions=(3,),
        requires=("thermal.energy",),
    ),
    # --- Density & Viscosity ---
    CapabilitySpec(
        capability_id="density.constant",
        category="density",
        summary="Constant fluid density",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="density.ideal_gas",
        category="density",
        summary="Compressible ideal-gas state equation",
        qualification_key="density_ideal_gas",
        schema_versions=(2,),
        requires=("thermal.energy",),
    ),
    CapabilitySpec(
        capability_id="density.boussinesq",
        category="density",
        summary="Boussinesq thermal buoyancy approximation",
        qualification_key="regional_boussinesq",
        schema_versions=(3,),
        requires=("thermal.energy", "body_force.gravity"),
    ),
    CapabilitySpec(
        capability_id="density.piecewise_linear",
        category="density",
        summary="Temperature-dependent piecewise-linear density",
        qualification_key="regional_setup",
        schema_versions=(3,),
        requires=("thermal.energy",),
    ),
    CapabilitySpec(
        capability_id="viscosity.constant",
        category="viscosity",
        summary="Constant molecular viscosity",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="viscosity.piecewise_linear",
        category="viscosity",
        summary="Temperature-dependent piecewise-linear viscosity",
        qualification_key="regional_setup",
        schema_versions=(3,),
        requires=("thermal.energy",),
    ),
    CapabilitySpec(
        capability_id="viscosity.sutherland",
        category="viscosity",
        summary="Three-coefficient Sutherland viscosity law for compressible gases",
        qualification_key="viscosity_sutherland",
        schema_versions=(2, 3),
        requires=("thermal.energy",),
        wave_status="implemented",
    ),
    # --- Species & Reactions ---
    CapabilitySpec(
        capability_id="species.transport",
        category="species",
        summary="Multi-species non-reacting mixture transport",
        qualification_key="verify_species",
        schema_versions=(2,),
    ),
    CapabilitySpec(
        capability_id="species.volumetric_reactions",
        category="species",
        summary="Volumetric combustion reactions (eddy-dissipation / finite-rate)",
        qualification_key="species_volumetric_reactions",
        schema_versions=(2,),
        requires=("species.transport", "thermal.energy"),
    ),
    # --- Boundaries & Wall Motion / Shear ---
    CapabilitySpec(
        capability_id="boundary.velocity_inlet",
        category="boundary",
        summary="Normal velocity inlet boundary condition",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="boundary.mass_flow_inlet",
        category="boundary",
        summary="Normal mass-flow inlet boundary condition",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="boundary.pressure_inlet",
        category="boundary",
        summary="Total pressure inlet boundary condition",
        qualification_key="boundary_pressure_inlet",
        schema_versions=(2, 3),
        conflicts_with=("boundary.outflow",),
    ),
    CapabilitySpec(
        capability_id="boundary.pressure_outlet",
        category="boundary",
        summary="Static gauge pressure outlet boundary condition",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="boundary.outflow",
        category="boundary",
        summary="Outflow diffusion-flux-zero boundary (incompatible with pressure-inlet)",
        qualification_key="boundary_outflow",
        schema_versions=(2, 3),
        conflicts_with=("boundary.pressure_inlet",),
        wave_status="planned_wave2",
    ),
    CapabilitySpec(
        capability_id="boundary.pressure_far_field",
        category="boundary",
        summary="Riemann-invariant compressible far-field boundary (Mach, alpha, T_inf)",
        qualification_key="boundary_pressure_far_field",
        schema_versions=(2, 3),
        requires=("density.ideal_gas", "thermal.energy"),
        wave_status="implemented",
    ),
    CapabilitySpec(
        capability_id="boundary.symmetry",
        category="boundary",
        summary="Zero-flux symmetry plane boundary",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="boundary.axis",
        category="boundary",
        summary="2D axisymmetric centerline boundary",
        qualification_key="boundary_axis",
        schema_versions=(2,),
    ),
    CapabilitySpec(
        capability_id="boundary.periodic",
        category="boundary",
        summary="Translational or rotational periodic boundary pair",
        qualification_key="regional_periodic",
        schema_versions=(3,),
    ),
    CapabilitySpec(
        capability_id="wall.stationary_no_slip",
        category="wall_motion",
        summary="Stationary no-slip solid wall",
        qualification_key="configure_flow",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="wall.moving",
        category="wall_motion",
        summary="Translational moving wall (open moving ground or closed lid-driven wall)",
        qualification_key="wall_moving_momentum",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="wall.specified_shear",
        category="wall_shear",
        summary="Zero-shear / slip or specified-shear wall condition",
        qualification_key="wall_specified_shear",
        schema_versions=(2, 3),
    ),
    # --- Zone & Body Force Models ---
    CapabilitySpec(
        capability_id="body_force.gravity",
        category="zone_model",
        summary="Constant gravitational acceleration vector",
        qualification_key="regional_gravity",
        schema_versions=(3,),
    ),
    CapabilitySpec(
        capability_id="zone.porous_medium",
        category="zone_model",
        summary="Native Darcy-Forchheimer porous medium cell zone",
        qualification_key="regional_porous",
        schema_versions=(3,),
    ),
    CapabilitySpec(
        capability_id="zone.mrf",
        category="zone_model",
        summary="Steady 3D Multiple Reference Frame (MRF) rotating fluid zone",
        qualification_key="regional_mrf",
        schema_versions=(3,),
    ),
    CapabilitySpec(
        capability_id="expression.named_expression",
        category="expression",
        summary="Fluent native declarative Named Expression (zero-UDF)",
        qualification_key="named_expression_readback",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="expression.sinusoidal_bc",
        category="expression",
        summary="Structured sinusoidal time-varying boundary law compiled to Fluent SI expression",
        qualification_key="bc_sinusoidal_expression",
        schema_versions=(2,),
    ),
    # --- Entity Selection & Unified Measurements ---
    CapabilitySpec(
        capability_id="entity.selector_group",
        category="entity",
        summary="Frozen multi-zone EntitySelector group with dry-run resolution anchor",
        qualification_key="entity_selector_freeze",
        schema_versions=(2, 3),
        required_actions=(),
    ),
    CapabilitySpec(
        capability_id="measurement.surface",
        category="measurement",
        summary="Unified surface integral / area-average / mass-weighted measurement",
        qualification_key="measurement_surface",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="measurement.volume",
        category="measurement",
        summary="Volume average or cell extrema of temperature, pressure or speed",
        qualification_key="measurement_volume",
        schema_versions=(2, 3),
    ),
    CapabilitySpec(
        capability_id="measurement.force_coefficient",
        category="measurement",
        summary="Multi-wall drag/lift/moment force & coefficient with frozen reference_values",
        qualification_key="measurement_force_coefficient",
        schema_versions=(2, 3),
    ),
    # --- Conservation Policies ---
    CapabilitySpec(
        capability_id="conservation.open_inlet_outlet",
        category="conservation",
        summary="Inlet-normalized open-circuit mass and energy balance audit",
        qualification_key="flux_audit",
        schema_versions=(2, 3),
        required_actions=("qualify",),
    ),
    CapabilitySpec(
        capability_id="conservation.closed_sections",
        category="conservation",
        summary="Closed-loop orthogonal section relative flux + outer zero-flux (kg/s) audit",
        qualification_key="closed_section_audit",
        schema_versions=(3,),
        required_actions=("qualify",),
    ),
    CapabilitySpec(
        capability_id="conservation.far_field_reference",
        category="conservation",
        summary="Far-field reference mass-flux (rho_inf * U_inf * A_ref) audit",
        qualification_key="far_field_flux_audit",
        schema_versions=(2, 3),
        required_actions=("qualify",),
        wave_status="implemented",
    ),
    CapabilitySpec(
        capability_id="conservation.transient_storage",
        category="conservation",
        summary="Transient control-volume conservation audit separating boundary transport from storage (dm/dt)",
        qualification_key="transient_conservation_audit",
        schema_versions=(2, 3),
        requires=("time.transient",),
        required_actions=("qualify",),
    ),
)

_BY_ID: dict[str, CapabilitySpec] = {c.capability_id: c for c in CAPABILITY_REGISTRY}


def get_capability(capability_id: str) -> CapabilitySpec:
    if capability_id not in _BY_ID:
        raise KeyError(f"Unknown capability_id: {capability_id!r}")
    return _BY_ID[capability_id]


def list_capabilities(*, category: str | None = None, query: str | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    cat = (category or "").strip().lower()
    out: list[dict[str, Any]] = []
    for cap in CAPABILITY_REGISTRY:
        if cat and cap.category.lower() != cat:
            continue
        if q and q not in cap.capability_id.lower() and q not in cap.summary.lower() and q not in cap.category.lower():
            continue
        out.append(cap.to_dict())
    return out


def time_capabilities(spec: dict[str, Any]) -> set[str]:
    """Include inherited stage modes as well as a restart handoff."""
    caps = set()
    physics = spec.get("physics") or {}
    time_mode = physics.get("time_mode", "steady")
    caps.add("time.transient" if time_mode == "transient" else "time.steady")
    stages = (spec.get("solution") or {}).get("stages") or []
    stage_modes = [str(st.get("time_mode") or time_mode) for st in stages if isinstance(st, dict)]
    if "transient" in stage_modes:
        caps.add("time.transient")
    if "steady" in stage_modes:
        caps.add("time.steady")
    if ("steady" in stage_modes and "transient" in stage_modes) or (
        "steady_to_transient" in ((spec.get("source") or {}).get("allowed_transitions") or ())
    ):
        caps.add("time.steady")
        caps.add("time.transient")
        caps.add("time.multistage_steady_to_transient")

    return caps


def extract_spec_capabilities(spec: dict[str, Any]) -> list[str]:
    """Deterministically derive the active capability IDs referenced by a normalized or raw v2/v3 spec."""
    caps: set[str] = set()
    source = spec.get("source") or {}
    if source.get("kind") == "mesh" and source.get("coord_unit") == "mm" and source.get("scale_factor") == .001:
        caps.add("mesh.scale_mm_to_m")
    physics = spec.get("physics") or {}
    solver = physics.get("solver", "pressure-based")
    if solver == "conduction":
        caps.add("solver.conduction")
    elif str(solver).startswith("density-based"):
        caps.add("solver.density_based")
    else:
        caps.add("solver.pressure_based")

    caps.update(time_capabilities(spec))

    turb = physics.get("turbulence")
    turb_map = {
        "laminar": "turbulence.laminar",
        "sst-k-omega": "turbulence.sst_k_omega",
        "k-epsilon-realizable": "turbulence.k_epsilon_realizable",
        "spalart-allmaras": "turbulence.spalart_allmaras",
    }
    if turb in turb_map:
        caps.add(turb_map[turb])

    if physics.get("energy"):
        caps.add("thermal.energy")
    if physics.get("viscous_heating"):
        caps.add("thermal.viscous_heating")
    rad = physics.get("radiation")
    if rad == "p1":
        caps.add("radiation.p1")
    elif rad == "do":
        caps.add("radiation.do")
    if physics.get("gravity_m_s2"):
        caps.add("body_force.gravity")

    # Materials (support normalized v2 `fluid`, CaseSpecIR `material_spec`, and raw v2/v3 `materials`)
    materials: list[dict[str, Any]] = []
    if isinstance(spec.get("material_spec"), dict):
        materials.append(spec["material_spec"])
    elif isinstance(spec.get("fluid"), dict):
        materials.append(spec["fluid"])
    elif isinstance(spec.get("materials"), dict):
        materials.extend(v for v in spec["materials"].values() if isinstance(v, dict))
    for mat in materials:
        if mat.get("species"):
            caps.add("species.transport")
        if physics.get("reactions") in ("eddy-dissipation", "finite-rate-eddy-dissipation"):
            caps.add("species.volumetric_reactions")
        d_law = mat.get("density_law")
        d_val = mat.get("density_kg_m3")
        d_model = (d_val.get("model") or d_val.get("law")) if isinstance(d_val, dict) else None
        if d_law == "ideal-gas":
            caps.add("density.ideal_gas")
        elif d_model == "boussinesq":
            caps.add("density.boussinesq")
        elif d_model == "piecewise-linear":
            caps.add("density.piecewise_linear")
        elif d_val is not None and mat.get("kind", "fluid") == "fluid":
            caps.add("density.constant")
        v_val = mat.get("viscosity_pa_s")
        v_law = mat.get("viscosity_law")
        v_model = (v_val.get("model") or v_val.get("law")) if isinstance(v_val, dict) else None
        if v_law == "sutherland" or v_model == "sutherland":
            caps.add("viscosity.sutherland")
        elif v_model == "piecewise-linear":
            caps.add("viscosity.piecewise_linear")
        elif v_val is not None:
            caps.add("viscosity.constant")

    source = spec.get("source") or {}
    if spec.get("schema_version") == 3:
        if source.get("kind") == "mesh" and source.get("scale_factor") not in (None, 1.):
            caps.add("mesh.regional_scale")
        if physics.get("sst_options"):
            caps.add("turbulence.sst_options")
    if spec.get("vof"):
        caps.add("multiphase.vof")
        if "time.transient" in caps:
            caps.add("multiphase.vof_transient")
        if spec["vof"].get("patch"):
            caps.add("initialization.volume_fraction_patch")

    # Regions
    regions = spec.get("regions") or {}
    if isinstance(regions, dict):
        for reg in regions.values():
            if isinstance(reg, dict):
                if reg.get("porous"):
                    caps.add("zone.porous_medium")
                if reg.get("mrf"):
                    caps.add("zone.mrf")

    # Boundaries
    bc_map = {
        "velocity-inlet": "boundary.velocity_inlet",
        "mass-flow-inlet": "boundary.mass_flow_inlet",
        "pressure-inlet": "boundary.pressure_inlet",
        "pressure-outlet": "boundary.pressure_outlet",
        "outflow": "boundary.outflow",
        "pressure-far-field": "boundary.pressure_far_field",
        "symmetry": "boundary.symmetry",
        "axis": "boundary.axis",
    }
    for bc in (spec.get("boundaries") or {}).values():
        if not isinstance(bc, dict):
            continue
        kind = bc.get("kind")
        if kind in bc_map:
            caps.add(bc_map[kind])
        if kind == "wall":
            vel = bc.get("wall_velocity_m_s")
            if bc.get("shadow_region"):
                caps.add("wall.two_sided")
            if bc.get("rotation"):
                caps.add("wall.rotating")
            elif bc.get("wall_motion") == "moving" or (isinstance(vel, list) and any(float(x) != 0.0 for x in vel)):
                caps.add("wall.moving")
            else:
                caps.add("wall.stationary_no_slip")
            if bc.get("shear_condition") == "specified-shear":
                caps.add("wall.specified_shear")

    if spec.get("periodic_pairs"):
        caps.add("boundary.periodic")
    if spec.get("named_expressions"):
        caps.add("expression.named_expression")
    # Detect sinusoidal or expression boundary laws on base boundaries or stage boundary_updates
    def _scan_bc_expressions(bc_dict: dict[str, Any]) -> None:
        exprs = bc_dict.get("expressions")
        if isinstance(exprs, dict):
            for meta in exprs.values():
                if isinstance(meta, dict):
                    if meta.get("type") == "sinusoidal":
                        caps.add("expression.sinusoidal_bc")
                    elif meta.get("type") in ("expression", "named_expression_ref"):
                        caps.add("expression.named_expression")
        for fval in bc_dict.values():
            if isinstance(fval, dict):
                if fval.get("type") == "sinusoidal":
                    caps.add("expression.sinusoidal_bc")
                elif fval.get("type") == "expression":
                    caps.add("expression.named_expression")

    for bc in (spec.get("boundaries") or {}).values():
        if isinstance(bc, dict):
            _scan_bc_expressions(bc)
    for st in (spec.get("solution") or {}).get("stages") or []:
        if isinstance(st, dict) and isinstance(st.get("boundary_updates"), dict):
            for upd in st["boundary_updates"].values():
                if isinstance(upd, dict):
                    _scan_bc_expressions(upd)
    if spec.get("entity_groups"):
        caps.add("entity.selector_group")

    for meas in (spec.get("measurements") or {}).values():
        if not isinstance(meas, dict):
            continue
        mkind = meas.get("kind")
        if mkind == "surface":
            caps.add("measurement.surface")
            if meas.get("field") == "volume_flow_m3_s":
                caps.add("measurement.volume_flow")
            if meas.get("iso_surface"):
                caps.add("measurement.iso_surface")
        elif mkind == "volume":
            caps.add("measurement.volume")
        elif mkind == "force":
            caps.add("measurement.force_coefficient")
            if meas.get("quantity") == "moment":
                caps.add("measurement.moment")

    if "time.transient" in caps and solver != "conduction":
        caps.add("conservation.transient_storage")
    if spec.get("vof"):
        caps.add("conservation.phase_inventory")
    elif spec.get("closed_sections"):
        caps.add("conservation.closed_sections")
    elif "boundary.pressure_far_field" in caps:
        caps.add("conservation.far_field_reference")
    elif solver != "conduction":
        caps.add("conservation.open_inlet_outlet")

    return sorted(caps)


def check_capability_compatibility(active_caps: list[str] | set[str]) -> list[dict[str, str]]:
    """Verify dependency and mutual-exclusion constraints declared in CAPABILITY_REGISTRY."""
    present = set(active_caps)
    issues: list[dict[str, str]] = []
    for cid in sorted(present):
        cap = _BY_ID.get(cid)
        if cap is None:
            continue
        for req in cap.requires:
            if req not in present:
                issues.append(
                    {
                        "field": "capabilities",
                        "code": "capability_missing_requirement",
                        "message": f"Capability {cid!r} requires {req!r}, which is not enabled in the spec",
                    }
                )
        for conflict in cap.conflicts_with:
            if conflict in present and cid < conflict:
                issues.append(
                    {
                        "field": "capabilities",
                        "code": "capability_conflict",
                        "message": f"Capabilities {cid!r} and {conflict!r} are mutually incompatible in Fluent 24.2 SP0",
                    }
                )
    return issues


def assess_physical_wellposedness(spec: dict[str, Any]) -> dict[str, Any]:
    """Evaluate 6 orthogonal physical dimensions and return well-posedness issues (if any).

    Dimensions:
      1. regions: fluid / solid / porous / mrf
      2. connectivity: single_fluid / multi_region_cht / solid_conduction_only / periodic_coupled
      3. mass_exchange: open_inlet_outlet / open_far_field / closed_loop / periodic_open / vented_free_surface / none_solid
      4. driving_mechanism: inlet_flow / pressure_gradient / moving_wall / buoyancy / mrf_rotation /
                            momentum_source / heat_source / thermal_bc
      5. time_mode: steady / transient
      6. conservation_policy: inlet_outlet_mass_balance / closed_section_and_outer_zero /
                              far_field_reference_flux / energy_only_conduction / phase_inventory_and_vent_mass
    """
    physics = spec.get("physics") or {}
    boundaries = spec.get("boundaries") or {}
    regions_raw = spec.get("regions") or {}
    interfaces = spec.get("interfaces") or {}
    periodic_pairs = spec.get("periodic_pairs") or {}
    sources = spec.get("sources") or {}

    # 1. Regions
    region_types: set[str] = set()
    if spec.get("schema_version") == 3 and isinstance(regions_raw, dict):
        for reg in regions_raw.values():
            if isinstance(reg, dict):
                region_types.add(str(reg.get("kind", "fluid")))
                if reg.get("porous"):
                    region_types.add("porous")
                if reg.get("mrf"):
                    region_types.add("mrf")
    else:
        region_types.add("solid" if physics.get("solver") == "conduction" else "fluid")

    has_fluid = "fluid" in region_types
    has_solid = "solid" in region_types

    # 2. Connectivity
    connectivity: list[str] = []
    if has_fluid and has_solid:
        connectivity.append("multi_region_cht")
    elif has_fluid:
        connectivity.append("single_fluid" if len(regions_raw) <= 1 else "multi_fluid")
    else:
        connectivity.append("solid_conduction_only")
    if interfaces:
        connectivity.append("coupled_interfaces")
    if periodic_pairs:
        connectivity.append("periodic_coupled")

    # 3. Mass exchange
    bc_kinds = {str(bc.get("kind", "")) for bc in boundaries.values() if isinstance(bc, dict)}
    has_inlet = any(k.endswith("-inlet") for k in bc_kinds)
    has_outlet = any(k in ("pressure-outlet", "outflow") for k in bc_kinds)
    has_far_field = "pressure-far-field" in bc_kinds
    only_closed_bcs = bool(bc_kinds) and bc_kinds <= {"wall", "symmetry", "axis"}

    if not has_fluid:
        mass_exchange = "none_solid"
    elif spec.get("vof") and has_outlet and not has_inlet and not has_far_field:
        mass_exchange = "vented_free_surface"
    elif has_far_field:
        mass_exchange = "open_far_field"
    elif has_inlet and has_outlet:
        mass_exchange = "periodic_open" if periodic_pairs else "open_inlet_outlet"
    elif only_closed_bcs:
        mass_exchange = "closed_loop"
    else:
        mass_exchange = "incomplete_open_ports"

    # 4. Driving mechanisms
    drivers: list[str] = []
    if has_inlet:
        drivers.append("inlet_flow")
    if "pressure-inlet" in bc_kinds and "pressure-outlet" in bc_kinds:
        drivers.append("pressure_gradient")
    if has_far_field:
        drivers.append("far_field_freestream")
    for bc in boundaries.values():
        if not isinstance(bc, dict):
            continue
        vel = bc.get("wall_velocity_m_s")
        if bc.get("wall_motion") == "moving" or (isinstance(vel, list) and any(float(x) != 0.0 for x in vel)):
            if "moving_wall" not in drivers:
                drivers.append("moving_wall")
        if bc.get("temperature_k") is not None or bc.get("heat_flux_w_m2") is not None or bc.get("heat_transfer_coefficient_w_m2_k") is not None:
            if "thermal_bc" not in drivers:
                drivers.append("thermal_bc")
    active_caps = extract_spec_capabilities(spec)
    if "density.boussinesq" in active_caps or (physics.get("gravity_m_s2") and physics.get("energy")):
        drivers.append("buoyancy")
    if "wall.rotating" in active_caps:
        drivers.append("rotating_wall")
    if "zone.mrf" in active_caps:
        drivers.append("mrf_rotation")
    for src in (sources.values() if isinstance(sources, dict) else ()):
        if isinstance(src, dict):
            if src.get("kind") == "momentum" and "momentum_source" not in drivers:
                drivers.append("momentum_source")
            if src.get("kind") == "energy" and "heat_source" not in drivers:
                drivers.append("heat_source")

    # 5. Time mode
    time_mode = str(physics.get("time_mode", "steady"))

    # 6. Conservation policy
    if not has_fluid:
        conservation_policy = "energy_only_conduction"
    elif mass_exchange == "vented_free_surface":
        conservation_policy = "phase_inventory_and_vent_mass"
    elif mass_exchange == "open_far_field":
        conservation_policy = "far_field_reference_flux"
    elif mass_exchange == "closed_loop":
        conservation_policy = "closed_section_and_outer_zero"
    else:
        conservation_policy = "inlet_outlet_mass_balance"

    # Validate compatibility & physical well-posedness
    issues = check_capability_compatibility(active_caps)
    if has_fluid:
        if mass_exchange == "incomplete_open_ports":
            issues.append(
                {
                    "field": "boundaries",
                    "code": "unsupported_flow_topology",
                    "message": (
                        "Open fluid domain requires both an inlet and an outlet (or a pressure-far-field boundary), "
                        "or a closed fluid loop with a declared driving mechanism"
                    ),
                }
            )
        elif mass_exchange == "closed_loop":
            flow_drivers = {"moving_wall", "rotating_wall", "buoyancy", "mrf_rotation", "momentum_source"}
            if not (set(drivers) & flow_drivers):
                issues.append(
                    {
                        "field": "boundaries",
                        "code": "unsupported_flow_topology",
                        "message": (
                            "Closed fluid domain requires a physical driving mechanism "
                            "(moving_wall, buoyancy, mrf_rotation, or momentum_source)"
                        ),
                    }
                )

    return {
        "dimensions": {
            "regions": sorted(region_types),
            "connectivity": connectivity,
            "mass_exchange": mass_exchange,
            "driving_mechanisms": drivers,
            "time_mode": time_mode,
            "conservation_policy": conservation_policy,
        },
        "capabilities": active_caps,
        "issues": issues,
        "well_posed": not issues,
    }


def capability_qualification_status(
    capabilities: list[dict[str, Any]],
    *,
    operation_states: dict[str, dict[str, Any]],
    regional_states: dict[str, dict[str, Any]] | None = None,
    backend_status: str = "available",
) -> list[dict[str, Any]]:
    """Pair each capability with its fine-grained three-state SP0 qualification status.

    A capability NEVER inherits `verified_live` from another operation: only an exact
    match on `qualification_key` in host-owned SP0 receipts yields `verified_live`.
    """
    reg_map = regional_states or {}
    rows: list[dict[str, Any]] = []
    for cap in capabilities:
        qkey = cap["qualification_key"]
        wave_status = cap.get("wave_status", "implemented")
        op_row = operation_states.get(qkey)
        reg_row = reg_map.get(qkey)
        if wave_status != "implemented" or backend_status == "unavailable":
            state = "unavailable" if wave_status != "implemented" else "declared_offline"
            evidence = None
        elif op_row and op_row.get("state") == "verified_live":
            state = "verified_live"
            evidence = op_row.get("evidence")
        elif reg_row and reg_row.get("state") == "verified_live":
            state = "verified_live"
            evidence = reg_row.get("evidence")
        else:
            state = "declared_offline"
            evidence = None
        rows.append(
            {
                **cap,
                "state": state,
                "verified_live": state == "verified_live",
                "evidence": evidence,
            }
        )
    return rows
