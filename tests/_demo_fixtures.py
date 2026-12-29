"""Test-only minimal synthetic Cartesian fixtures decoupled from the 1:1 official demos under demo/."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from demo.pyfluent_cases import (
    case_dir,
    load_case_spec,
    prepare_case_project,
    write_cartesian_mesh,
)
from omp_platform.project import init_project, register_input_file

# Minimal 3D synthetic specs used exclusively by offline unit tests that construct 16-48 cell
# Cartesian meshes without Fluent or official CAD/mesh downloads.
_SYNTHETIC_SPECS: dict[str, dict[str, Any]] = {
    "02-conjugate-heat-transfer": {
        "schema_version": 3,
        "execution": "regional_solve",
        "mesh_profile": "cht-solid-fluid",
        "project_slug": "pyfluent-02-conjugate-heat-transfer",
        "title": "Synthetic 3-Region Nonconformal CHT Test Fixture",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/hx-fin-2mm.msh",
            "sha256": "0" * 64,
            "dimension": 3,
            "coord_unit": "m",
        },
        "physics": {
            "time_mode": "steady",
            "solver": "pressure-based",
            "energy": True,
            "turbulence": "laminar",
            "operating_pressure_pa": 101325.0,
        },
        "materials": {
            "air": {
                "kind": "fluid",
                "name": "air",
                "density_kg_m3": 1.2,
                "viscosity_pa_s": 1.5e-05,
                "thermal_conductivity_w_m_k": 0.026,
                "specific_heat_j_kg_k": 1006.0,
            },
            "aluminum": {
                "kind": "solid",
                "name": "aluminum",
                "density_kg_m3": 2719.0,
                "thermal_conductivity_w_m_k": 200.0,
                "specific_heat_j_kg_k": 871.0,
            },
            "copper": {
                "kind": "solid",
                "name": "copper",
                "density_kg_m3": 8978.0,
                "thermal_conductivity_w_m_k": 340.0,
                "specific_heat_j_kg_k": 381.0,
            },
        },
        "regions": {
            "fluid_fin": {"kind": "fluid", "material": "air", "zone": "fluid-fin"},
            "solid_fin": {"kind": "solid", "material": "aluminum", "zone": "solid-fin"},
            "solid_tube": {"kind": "solid", "material": "copper", "zone": "solid-tube-1"},
        },
        "interfaces": {
            "fin_to_fluid": {
                "kind": "thermal-contact",
                "region_a": "solid_fin",
                "region_b": "fluid_fin",
                "zone": "wall-fluid-fin-a",
                "shadow_zone": "wall-solid-fin-b",
                "connection": "nonconformal",
                "contact_resistance_m2_k_w": 0.0,
            },
            "tube_to_fin": {
                "kind": "thermal-contact",
                "region_a": "solid_tube",
                "region_b": "solid_fin",
                "zone": "interface-tube-1-solid-a",
                "shadow_zone": "interface-tube-1-fin-b",
                "connection": "nonconformal",
                "contact_resistance_m2_k_w": 0.0,
            },
        },
        "boundaries": {
            "inlet": {"kind": "velocity-inlet", "region": "fluid_fin", "zone": "inlet", "velocity_m_s": 4.0, "temperature_k": 293.15},
            "outlet": {
                "kind": "pressure-outlet",
                "region": "fluid_fin",
                "zone": "outlet",
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test fixture", "confirmed": True},
                "temperature_k": 293.15,
            },
            "fluid_outer": {"kind": "wall", "region": "fluid_fin", "zone": "wall-fluid-outer", "heat_flux_w_m2": 0.0},
            "fin_outer": {"kind": "wall", "region": "solid_fin", "zone": "wall-fin-outer", "heat_flux_w_m2": 0.0},
            "tube_inner": {
                "kind": "wall",
                "region": "solid_tube",
                "zone": "wall-inner-tube-1",
                "heat_transfer_coefficient_w_m2_k": 1050.0,
                "ambient_temperature_k": 353.15,
            },
            "tube_outer": {"kind": "wall", "region": "solid_tube", "zone": "wall-tube-outer", "heat_flux_w_m2": 0.0},
        },
        "metrics": {
            "avg_pressure_drop": {"scope": "boundary", "role": "inlet", "reference_role": "outlet", "field": "pressure_pa", "reduction": "area_average", "absolute_tol": 0.01, "relative_tol": 0.001},
            "outlet_temp": {"scope": "boundary", "role": "outlet", "field": "temperature_k", "reduction": "mass_weighted_average", "absolute_tol": 0.05, "relative_tol": 0.0},
            "fin_heat_duty": {"scope": "interface", "role": "fin_to_fluid", "field": "heat_rate_w", "reduction": "integral", "absolute_tol": 0.01, "relative_tol": 0.005},
            "tube_heat_duty": {"scope": "interface", "role": "tube_to_fin", "field": "heat_rate_w", "reduction": "integral", "absolute_tol": 0.01, "relative_tol": 0.005},
            "tube_peak_temp": {"scope": "region", "role": "solid_tube", "field": "temperature_k", "reduction": "max", "absolute_tol": 0.05, "relative_tol": 0.0},
        },
        "solution": {
            "initialization": "hybrid",
            "stages": [
                {
                    "iterations": 250,
                    "monitor": {
                        "batch_iterations": 10,
                        "window": 2,
                        "min_span_iterations": 50,
                        "consecutive": 3,
                        "absolute_tol_kg_s": 1e-06,
                        "relative_tol": 0.001,
                        "max_sample_age_s": 60,
                    },
                }
            ],
        },
        "characteristic_length": {"value": 0.0023, "unit": "m", "origin": "test fixture", "confirmed": True},
        "acceptance": {"mass_balance_rel_tol": 0.001, "energy_balance_rel_tol": 0.01, "energy_balance_abs_tol_w": 0.05, "energy_reference_w": 10.0},
        "resources": {"max_cores": 2, "max_ram_gb": 3.0, "max_wall_seconds": 1200, "min_free_disk_gb": 4.0},
        "confirmed": True,
        "origin": "Synthetic CHT unit test fixture",
    },
    "04-species-transport": {
        "schema_version": 2,
        "project_slug": "pyfluent-04-species-transport",
        "title": "Synthetic 3-Species Isothermal Mixing Test Fixture",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/species_mixer.msh",
            "sha256": "0" * 64,
            "dimension": 3,
            "coord_unit": "m",
        },
        "physics": {
            "time_mode": "steady",
            "solver": "pressure-based",
            "turbulence": "sst-k-omega",
            "turbulent_schmidt": 0.7,
            "energy": False,
            "operating_pressure_pa": 101325.0,
        },
        "materials": {
            "mixture_template": {
                "name": "mixture-template",
                "species": ["h2o", "o2", "n2"],
                "density_law": "volume-weighted-mixing-law",
                "viscosity_pa_s": 1.72e-05,
                "diffusivity_m2_s": 2.88e-05,
            }
        },
        "regions": {"combustor-fluid": "mixture_template"},
        "boundaries": {
            "air_inlet": {"kind": "velocity-inlet", "zone": "air-inlet", "velocity_m_s": 0.5, "turbulence_intensity": 0.1, "viscosity_ratio": 10.0, "mass_fractions": {"h2o": 0.0, "o2": 0.23, "n2": 0.77}},
            "fuel_inlet": {"kind": "velocity-inlet", "zone": "fuel-inlet", "velocity_m_s": 8.0, "turbulence_intensity": 0.1, "viscosity_ratio": 10.0, "mass_fractions": {"h2o": 1.0, "o2": 0.0, "n2": 0.0}},
            "outlet": {
                "kind": "pressure-outlet",
                "zone": "pressure-outlet-9",
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test fixture", "confirmed": True},
                "turbulence_intensity": 0.1,
                "viscosity_ratio": 10.0,
                "mass_fractions": {"h2o": 0.0, "o2": 0.23, "n2": 0.77},
            },
            "outer_wall": {"kind": "wall", "zone": "outer-wall"},
            "nozzle": {"kind": "wall", "zone": "nozzle"},
        },
        "characteristic_length": {"value": 0.44, "unit": "m", "origin": "test fixture", "confirmed": True},
        "solution": {
            "initialization": "hybrid",
            "coupling": "SIMPLE",
            "stages": [
                {
                    "iterations": 200,
                    "monitor": {
                        "batch_iterations": 10,
                        "window": 2,
                        "min_span_iterations": 50,
                        "consecutive": 3,
                        "absolute_tol_kg_s": 1e-06,
                        "relative_tol": 0.001,
                        "max_sample_age_s": 60,
                    },
                }
            ],
        },
        "figures": ["geometry_locator_sections", "boundary_layer_yplus_panel"],
        "acceptance": {"mass_balance_rel_tol": 0.001, "species_balance_rel_tol": 0.002, "species_absolute_tol_kg_s": 1e-06},
        "resources": {"max_cores": 2, "max_ram_gb": 3.0, "max_wall_seconds": 600, "min_free_disk_gb": 2.0},
        "confirmed": True,
        "origin": "Synthetic 3-species isothermal unit test fixture",
    },
    "05-catalytic-converter": {
        "schema_version": 3,
        "execution": "regional_solve",
        "project_slug": "pyfluent-05-catalytic-converter",
        "title": "Synthetic 2-Region Porous Substrate Test Fixture",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/catalytic_converter.msh",
            "sha256": "0" * 64,
            "dimension": 3,
            "coord_unit": "m",
        },
        "physics": {
            "time_mode": "steady",
            "solver": "pressure-based",
            "energy": True,
            "turbulence": "k-epsilon-realizable",
            "operating_pressure_pa": 101325.0,
        },
        "materials": {
            "nitrogen": {
                "kind": "fluid",
                "name": "nitrogen",
                "density_kg_m3": 0.427,
                "viscosity_pa_s": 3.5e-05,
                "specific_heat_j_kg_k": 1122.0,
                "thermal_conductivity_w_m_k": 0.056,
            },
            "aluminum": {
                "kind": "solid",
                "name": "aluminum",
                "density_kg_m3": 2719.0,
                "thermal_conductivity_w_m_k": 200.0,
                "specific_heat_j_kg_k": 871.0,
            },
        },
        "regions": {
            "substrate_flow": {
                "kind": "fluid",
                "material": "nitrogen",
                "zone": "fluid-substrate-1",
                "porous": {
                    "viscous_resistance_1_m2": [1000000.0, 1000000.0, 1000.0],
                    "inertial_resistance_1_m": [1000.0, 1000.0, 1000.0],
                },
            },
            "converter_shell": {"kind": "solid", "material": "aluminum", "zone": "solid-shell"},
        },
        "interfaces": {
            "substrate_to_shell": {
                "kind": "thermal-contact",
                "region_a": "substrate_flow",
                "region_b": "converter_shell",
                "zone": "int-substrate-shell-a",
                "shadow_zone": "int-substrate-shell-b",
                "connection": "nonconformal",
                "contact_resistance_m2_k_w": 0.0,
            }
        },
        "boundaries": {
            "inlet": {"kind": "velocity-inlet", "region": "substrate_flow", "zone": "inlet", "velocity_m_s": 125.0, "temperature_k": 800.0, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
            "outlet": {
                "kind": "pressure-outlet",
                "region": "substrate_flow",
                "zone": "outlet",
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test fixture", "confirmed": True},
                "temperature_k": 800.0,
                "turbulence_intensity": 0.05,
                "viscosity_ratio": 10.0,
            },
            "wall_substrate": {"kind": "wall", "region": "substrate_flow", "zone": "wall-substrate-1", "heat_flux_w_m2": 0.0},
            "wall_shell_outer": {"kind": "wall", "region": "converter_shell", "zone": "wall-shell-outer", "heat_flux_w_m2": 0.0},
        },
        "metrics": {
            "converter_pressure_drop": {"scope": "boundary", "role": "inlet", "reference_role": "outlet", "field": "pressure_pa", "reduction": "area_average", "absolute_tol": 1.0, "relative_tol": 0.005},
            "outlet_mass_flow": {"scope": "boundary", "role": "outlet", "field": "mass_flow_kg_s", "reduction": "integral", "absolute_tol": 1e-05, "relative_tol": 0.001},
            "substrate_mean_speed": {"scope": "region", "role": "substrate_flow", "field": "speed_m_s", "reduction": "volume_average", "absolute_tol": 0.05, "relative_tol": 0.005},
            "shell_peak_temp": {"scope": "region", "role": "converter_shell", "field": "temperature_k", "reduction": "max", "absolute_tol": 0.1, "relative_tol": 0.0},
        },
        "solution": {
            "initialization": "standard",
            "stages": [
                {
                    "iterations": 150,
                    "discretization": {"k": "second-order-upwind", "epsilon": "second-order-upwind"},
                    "monitor": {
                        "batch_iterations": 10,
                        "window": 2,
                        "min_span_iterations": 50,
                        "consecutive": 3,
                        "absolute_tol_kg_s": 1e-05,
                        "relative_tol": 0.001,
                        "max_sample_age_s": 60,
                    },
                }
            ],
        },
        "characteristic_length": {"value": 0.5, "unit": "m", "origin": "test fixture", "confirmed": True},
        "acceptance": {"mass_balance_rel_tol": 0.001, "energy_balance_rel_tol": 0.01, "energy_balance_abs_tol_w": 1.0, "energy_reference_w": 10000.0},
        "resources": {"max_cores": 2, "max_ram_gb": 3.0, "max_wall_seconds": 1200, "min_free_disk_gb": 4.0},
        "confirmed": True,
        "origin": "Synthetic porous unit test fixture",
    },
    "06-exhaust-system-ftm": {
        "schema_version": 2,
        "project_slug": "pyfluent-06-exhaust-system-ftm",
        "title": "Synthetic 3-Inlet Exhaust Mesh Test Fixture",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/exhaust_system.msh",
            "sha256": "0" * 64,
            "dimension": 3,
            "coord_unit": "m",
        },
        "physics": {
            "time_mode": "steady",
            "solver": "pressure-based",
            "turbulence": "sst-k-omega",
            "energy": False,
            "operating_pressure_pa": 101325.0,
        },
        "materials": {"air": {"name": "air", "density_kg_m3": 1.225, "viscosity_pa_s": 1.7894e-05}},
        "regions": {"fluid-region-1": "air"},
        "boundaries": {
            "inlet_1": {"kind": "velocity-inlet", "zone": "inlet-1", "velocity_m_s": 1.0, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
            "inlet_2": {"kind": "velocity-inlet", "zone": "inlet-2", "velocity_m_s": 1.0, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
            "inlet_3": {"kind": "velocity-inlet", "zone": "inlet-3", "velocity_m_s": 1.0, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
            "outlet_1": {
                "kind": "pressure-outlet",
                "zone": "outlet-1",
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test fixture", "confirmed": True},
                "turbulence_intensity": 0.05,
                "viscosity_ratio": 10.0,
            },
            "wall_main": {"kind": "wall", "zone": "main.1"},
            "wall_flow_pipe": {"kind": "wall", "zone": "flow-pipe"},
            "wall_outpipe3": {"kind": "wall", "zone": "outpipe3.1"},
            "wall_object2": {"kind": "wall", "zone": "object2.1"},
            "wall_object1": {"kind": "wall", "zone": "object1.1"},
        },
        "characteristic_length": {"value": 0.045, "unit": "m", "origin": "test fixture", "confirmed": True},
        "solution": {
            "initialization": "hybrid",
            "coupling": "SIMPLE",
            "stages": [
                {
                    "iterations": 200,
                    "monitor": {
                        "batch_iterations": 10,
                        "window": 2,
                        "min_span_iterations": 50,
                        "consecutive": 3,
                        "absolute_tol_kg_s": 1e-06,
                        "relative_tol": 0.001,
                        "max_sample_age_s": 60,
                    },
                }
            ],
        },
        "figures": ["geometry_locator_sections", "boundary_layer_yplus_panel"],
        "acceptance": {"mass_balance_rel_tol": 0.001},
        "resources": {"max_cores": 2, "max_ram_gb": 3.0, "max_wall_seconds": 600, "min_free_disk_gb": 2.0},
        "confirmed": True,
        "origin": "Synthetic 3-inlet exhaust unit test fixture",
    },
}

MESH_SENSITIVITY_PLAN: dict[str, Any] = {
    "schema_version": 1,
    "name": "static-mixer-mesh-gci",
    "max_core_seconds": 7200,
    "min_ratio": 1.3,
    "iteration_window": 3,
    "max_iteration_fraction": 0.1,
    "variables": {
        "inlet1_vel": {"role": "inlet1", "field": "velocity_m_s", "minimum": 0.5, "maximum": 1.5},
        "inlet2_vel": {"role": "inlet2", "field": "velocity_m_s", "minimum": 0.5, "maximum": 1.5},
    },
    "objectives": {
        "pressure": {"metric": "pressure_drop", "role": "inlet1", "reference": "outlet", "weighting": "area", "iteration_abs_tol": 0.005, "gci_limit_pct": 2.0},
        "outlet_temp": {"metric": "temperature", "role": "outlet", "weighting": "mass", "iteration_abs_tol": 0.05, "gci_limit_pct": 1.0},
    },
    "points": [
        {"name": "medium", "scale": 1.0, "values": {"inlet1_vel": 0.5, "inlet2_vel": 1.0}},
        {"name": "coarse", "scale": 1.4, "values": {"inlet1_vel": 0.5, "inlet2_vel": 1.0}},
        {"name": "fine", "scale": 0.7142857142857143, "values": {"inlet1_vel": 0.5, "inlet2_vel": 1.0}},
        {"name": "load", "scale": 1.0, "values": {"inlet1_vel": 1.0, "inlet2_vel": 1.2}, "warm_from": "medium"},
    ],
}


def mesh_sensitivity_plan() -> dict[str, Any]:
    return deepcopy(MESH_SENSITIVITY_PLAN)


def load_synthetic_spec(case_id: str) -> dict[str, Any]:
    if case_id in _SYNTHETIC_SPECS:
        return deepcopy(_SYNTHETIC_SPECS[case_id])
    return load_case_spec(case_id, spec_filename="legacy_spec.json")


def _apply_variant(case_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(spec)
    if out["schema_version"] == 2:
        old_region = next(iter(out["regions"]))
        mat_key = out["regions"].pop(old_region)
        out["regions"][f"var-{old_region}"] = mat_key
        for bc in out["boundaries"].values():
            bc["zone"] = f"var-{bc['zone']}"
        if case_id == "04-species-transport":
            aux = deepcopy(out["boundaries"]["air_inlet"])
            aux["zone"] = "var-secondary-air-inlet"
            aux["velocity_m_s"] = 0.25
            out["boundaries"]["secondary_air_inlet"] = aux
    else:
        for region in out["regions"].values():
            region["zone"] = f"var-{region['zone']}"
        for bc in out["boundaries"].values():
            bc["zone"] = f"var-{bc['zone']}"
        for iface in out["interfaces"].values():
            iface["zone"] = f"var-{iface['zone']}"
            if iface.get("shadow_zone"):
                iface["shadow_zone"] = f"var-{iface['shadow_zone']}"
    return out


def _build_single_fluid(path: Path, spec: dict[str, Any]) -> int:
    from itertools import product
    region_zone = next(iter(spec["regions"]))
    boundaries = spec["boundaries"]
    inlets = [bc["zone"] for bc in boundaries.values() if bc["kind"] in ("velocity-inlet", "mass-flow-inlet")]
    outlet = next(bc["zone"] for bc in boundaries.values() if bc["kind"] == "pressure-outlet")
    symmetry = next((bc["zone"] for bc in boundaries.values() if bc["kind"] == "symmetry"), None)
    walls = [bc["zone"] for bc in boundaries.values() if bc["kind"] == "wall"]
    nx, ny, nz = max(4, len(inlets) + 2, len(walls)), max(2, len(walls)), max(2, len(inlets))
    axes = (tuple(i * 0.05 for i in range(nx + 1)), tuple(j * 0.02 for j in range(ny + 1)), tuple(k * 0.02 for k in range(nz + 1)))
    active = list(product(range(nx), range(ny), range(nz)))

    def classify(pos, axis, sign):
        i, j, k = pos
        if axis == 0 and sign < 0:
            return inlets[min(k, len(inlets) - 1)]
        if axis == 0 and sign > 0:
            return outlet
        if axis == 2 and sign < 0 and symmetry is not None:
            return symmetry
        if axis == 1 and sign > 0:
            return walls[min(i, len(walls) - 1)]
        return walls[0]

    zones = {bc["zone"]: bc["kind"] for bc in boundaries.values()}
    return write_cartesian_mesh(path, [(region_zone, "fluid", axes, active, classify)], zones)


def _build_cht(path: Path, spec: dict[str, Any]) -> int:
    from itertools import product
    x_axis = tuple(i * 0.01 for i in range(5))
    z_axis = tuple(k * 0.005 for k in range(3))
    r_fluid, r_fin, r_tube = spec["regions"]["fluid_fin"]["zone"], spec["regions"]["solid_fin"]["zone"], spec["regions"]["solid_tube"]["zone"]
    bcs, ifaces = spec["boundaries"], spec["interfaces"]
    blocks = [
        (r_tube, "solid", (x_axis, (0.0, 0.002, 0.004), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: ifaces["tube_to_fin"]["zone"] if (a == 1 and s > 0) else (bcs["tube_inner"]["zone"] if (a == 1 and s < 0) else bcs["tube_outer"]["zone"])),
        (r_fin, "solid", (x_axis, (0.004, 0.006, 0.008), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: ifaces["fin_to_fluid"]["zone"] if (a == 1 and s > 0) else (ifaces["tube_to_fin"]["shadow_zone"] if (a == 1 and s < 0) else bcs["fin_outer"]["zone"])),
        (r_fluid, "fluid", (x_axis, (0.008, 0.011, 0.014), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: bcs["inlet"]["zone"] if (a == 0 and s < 0) else (bcs["outlet"]["zone"] if (a == 0 and s > 0) else (ifaces["fin_to_fluid"]["shadow_zone"] if (a == 1 and s < 0) else bcs["fluid_outer"]["zone"]))),
    ]
    zones = {bc["zone"]: bc["kind"] for bc in bcs.values()}
    for face in ifaces.values():
        zones[face["zone"]] = "wall"
        if face.get("shadow_zone"):
            zones[face["shadow_zone"]] = "wall"
    return write_cartesian_mesh(path, blocks, zones)


def _build_catalytic(path: Path, spec: dict[str, Any]) -> int:
    from itertools import product
    x_axis, z_axis = tuple(i * 0.05 for i in range(5)), (0.0, 0.05, 0.10)
    r_sub, r_shell = spec["regions"]["substrate_flow"]["zone"], spec["regions"]["converter_shell"]["zone"]
    bcs, iface = spec["boundaries"], spec["interfaces"]["substrate_to_shell"]
    blocks = [
        (r_sub, "fluid", (x_axis, (0.0, 0.04, 0.08), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: bcs["inlet"]["zone"] if (a == 0 and s < 0) else (bcs["outlet"]["zone"] if (a == 0 and s > 0) else (iface["zone"] if (a == 1 and s > 0) else bcs["wall_substrate"]["zone"]))),
        (r_shell, "solid", (x_axis, (0.08, 0.09, 0.10), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: iface["shadow_zone"] if (a == 1 and s < 0) else bcs["wall_shell_outer"]["zone"]),
    ]
    zones = {bc["zone"]: bc["kind"] for bc in bcs.values()}
    zones[iface["zone"]] = "wall"
    zones[iface["shadow_zone"]] = "wall"
    return write_cartesian_mesh(path, blocks, zones)


def prepare_synthetic_project(root: Path, case_id: str, *, variant: bool = False, slug: str | None = None) -> Path:
    """Build a minimal closed-shell Cartesian offline test project for unit tests."""
    if case_id not in _SYNTHETIC_SPECS:
        return prepare_case_project(root, case_id, variant=variant, slug=slug)
    spec = load_synthetic_spec(case_id)
    if variant:
        spec = _apply_variant(case_id, spec)
    project_slug = slug or (f"{spec['project_slug']}-var" if variant else spec["project_slug"])
    project = Path(init_project(root, project_slug)["project_dir"])
    spec["project_slug"] = project_slug
    mesh_name = Path(spec["source"]["rel_path"]).name
    mesh_path = root / f"{project_slug}-{mesh_name}"
    if case_id == "02-conjugate-heat-transfer":
        cells = _build_cht(mesh_path, spec)
    elif case_id == "05-catalytic-converter":
        cells = _build_catalytic(mesh_path, spec)
    else:
        cells = _build_single_fluid(mesh_path, spec)
    reg = register_input_file(project, mesh_path, category="geometry", target_name=mesh_name)
    spec["source"]["rel_path"] = reg["rel_path"]
    spec["source"]["sha256"] = reg["sha256"]
    spec["source"]["cell_count"] = cells
    (project / "project.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return project


SAMPLE_NON_ASCII_STEP = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('Exhaust Manifold Test'),'2;1');
FILE_NAME('排气歧管_sample.step','2026-01-01',('OMP'),('OMP'),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#2 = PRODUCT('排气歧管','Exhaust Duct','',(#3));
#3 = MANIFOLD_SOLID_BREP('排气歧管壳体',#4);
#4 = CLOSED_SHELL('外壳',());
ENDSEC;
END-ISO-10303-21;
"""
