"""Stage 2 tests: unified orthogonal capability matrix across schema_version=2 and 3."""
from __future__ import annotations

import copy
import unittest

from omp_platform.tx.capabilities import (
    CAPABILITY_REGISTRY,
    assess_physical_wellposedness,
    extract_spec_capabilities,
)
from omp_platform.tx.far_field import far_field_reference
from omp_platform.tx.regional_setup import setup_issues
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.spec_upgrade import upgrade_v2_to_v3
from pyfluent_mcp_compat.backends.regional import _FACE_TYPES
from pyfluent_mcp_compat.operation_qualification import _regional_keys
from pyfluent_mcp_compat.regional_qualification import thermal_scope


def _base_v3_cht_compressible() -> dict:
    return {
        "schema_version": 3,
        "execution": "regional_solve",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/wing_cht.msh.h5",
            "sha256": "a" * 64,
            "dimension": 3,
            "coord_unit": "m",
        },
        "physics": {
            "time_mode": "steady",
            "solver": "density-based-implicit",
            "turbulence": "spalart-allmaras",
            "energy": True,
            "compressible": True,
            "operating_pressure_pa": 101325.0,
        },
        "materials": {
            "air": {
                "kind": "fluid",
                "name": "air",
                "density_law": "ideal-gas",
                "molecular_weight_kg_kmol": 28.966,
                "viscosity_law": "sutherland",
                "specific_heat_j_kg_k": 1006.43,
                "thermal_conductivity_w_m_k": 0.0242,
            },
            "alloy": {
                "kind": "solid",
                "name": "ti-alloy",
                "density_kg_m3": 4430.0,
                "specific_heat_j_kg_k": 526.0,
                "thermal_conductivity_w_m_k": 6.7,
            },
        },
        "regions": {
            "air": {"kind": "fluid", "material": "air", "zone": "fluid-ext"},
            "wing": {"kind": "solid", "material": "alloy", "zone": "solid-wing"},
        },
        "interfaces": {
            "skin": {
                "kind": "thermal-contact",
                "region_a": "air",
                "region_b": "wing",
                "zone": "wall-skin",
                "shadow_zone": "wall-skin-shadow",
                "connection": "conformal",
                "contact_resistance_m2_k_w": 0.0,
            }
        },
        "boundaries": {
            "farfield": {
                "kind": "pressure-far-field",
                "region": "air",
                "zone": "far-field",
                "mach_number": 0.75,
                "angle_of_attack_deg": 2.0,
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "isa", "confirmed": True},
                "temperature_k": 288.15,
                "viscosity_ratio": 3.0,
            },
            "root": {
                "kind": "wall",
                "region": "wing",
                "zone": "wing-root",
                "temperature_k": 310.0,
            },
        },
        "sources": {},
        "metrics": {
            "t_wing": {
                "scope": "region",
                "role": "wing",
                "field": "temperature_k",
                "reduction": "volume_average",
                "absolute_tol": 1e-2,
                "relative_tol": 1e-3,
            }
        },
        "solution": {
            "initialization": "hybrid",
            "flux_type": "Roe-FDS",
            "courant_number": 5.0,
            "stages": [{"iterations": 200}],
        },
        "characteristic_length": {"value": 1.0, "unit": "m", "origin": "chord", "confirmed": True},
        "acceptance": {
            "mass_balance_rel_tol": 1e-3,
            "energy_balance_abs_tol_w": 1.0,
        },
        "resources": {
            "max_cores": 4,
            "max_ram_gb": 8.0,
            "max_wall_seconds": 1800,
            "min_free_disk_gb": 2.0,
        },
        "confirmed": True,
        "origin": "stage2-test",
    }


class Stage2UnifiedCapabilitiesTests(unittest.TestCase):
    def test_zero_v2_only_capabilities_remain_in_registry(self) -> None:
        v2_only = [c.capability_id for c in CAPABILITY_REGISTRY if c.schema_versions == (2,)]
        self.assertEqual(v2_only, [], f"Unexpected v2-only capabilities: {v2_only}")

    def test_v3_compressible_density_based_sa_sutherland_farfield_cht(self) -> None:
        raw = _base_v3_cht_compressible()
        spec, _ = normalize_project(raw)
        self.assertEqual(spec["schema_version"], 3)
        self.assertTrue(spec["regime"]["compressible"])
        self.assertEqual(spec["physics"]["solver"], "density-based-implicit")
        self.assertEqual(spec["physics"]["turbulence"], "spalart-allmaras")
        self.assertEqual(spec["materials"]["air"]["viscosity_law"], "sutherland")
        self.assertIn("sutherland", spec["materials"]["air"])

        # Far-field reference resolves from v3 materials/regions cleanly
        ref = far_field_reference(spec)
        self.assertGreater(ref["density_kg_m3"], 1.0)
        self.assertGreater(ref["velocity_m_s"], 200.0)

        # Capabilities & well-posedness checks pass cleanly
        caps = extract_spec_capabilities(spec)
        for expected in (
            "solver.density_based",
            "turbulence.spalart_allmaras",
            "density.ideal_gas",
            "viscosity.sutherland",
            "boundary.pressure_far_field",
            "conservation.far_field_reference",
        ):
            self.assertIn(expected, caps)
        wp = assess_physical_wellposedness(spec)
        self.assertTrue(wp["well_posed"], wp["issues"])

        # Regional precheck & compile_transaction_plan pass with zero issues
        issues = setup_issues(spec)
        self.assertEqual(issues, [])
        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source="wing_cht.msh.h5")
        self.assertEqual(plan.ops[1].op_type, "regional_setup")
        self.assertEqual(_FACE_TYPES["pressure-far-field"], 9)
        self.assertEqual(_FACE_TYPES["axis"], 37)

        # Qualification scope distinguishes compressible & sutherland without colliding with constant-property scopes
        scope = thermal_scope(spec, ["poly"])
        self.assertTrue(scope["compressible"])
        self.assertTrue(scope["viscosity_sutherland"])

        # Regional readback keys detect ideal-gas & sutherland
        obs = {
            "materials.air.density_law": "ideal-gas",
            "materials.air.viscosity_law": "sutherland",
            "materials.air.sutherland.option": "three-coefficient-method",
            "materials.air.sutherland.reference_viscosity": 1.716e-5,
            "materials.air.sutherland.reference_temperature": 273.11,
            "materials.air.sutherland.effective_temperature": 110.56,
        }
        rkeys = _regional_keys(spec, obs, {"verdict": "EVIDENCE-COMPLETE"})
        self.assertIn("density_ideal_gas", rkeys)
        self.assertIn("viscosity_sutherland", rkeys)

    def test_v3_transient_and_multistage_sinusoidal_bc(self) -> None:
        raw = {
            "schema_version": 3,
            "execution": "regional_solve",
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/duct_cht.msh.h5",
                "sha256": "b" * 64,
                "dimension": 3,
                "coord_unit": "m",
            },
            "physics": {
                "time_mode": "steady",
                "solver": "pressure-based",
                "turbulence": "laminar",
                "energy": True,
                "operating_pressure_pa": 101325.0,
            },
            "materials": {
                "air": {
                    "kind": "fluid",
                    "name": "air",
                    "density_kg_m3": 1.2,
                    "viscosity_pa_s": 1.8e-5,
                    "specific_heat_j_kg_k": 1006.0,
                    "thermal_conductivity_w_m_k": 0.025,
                },
                "cu": {
                    "kind": "solid",
                    "name": "copper",
                    "density_kg_m3": 8978.0,
                    "specific_heat_j_kg_k": 381.0,
                    "thermal_conductivity_w_m_k": 387.6,
                },
            },
            "regions": {
                "fluid": {"kind": "fluid", "material": "air", "zone": "fluid-core"},
                "wall_body": {"kind": "solid", "material": "cu", "zone": "solid-jacket"},
            },
            "interfaces": {
                "inner": {
                    "kind": "thermal-contact",
                    "region_a": "fluid",
                    "region_b": "wall_body",
                    "zone": "if-a",
                    "shadow_zone": "if-b",
                    "connection": "conformal",
                    "contact_resistance_m2_k_w": 0.0,
                }
            },
            "boundaries": {
                "inlet": {
                    "kind": "velocity-inlet",
                    "region": "fluid",
                    "zone": "in",
                    "velocity_m_s": 1.0,
                    "temperature_k": 300.0,
                },
                "outlet": {
                    "kind": "pressure-outlet",
                    "region": "fluid",
                    "zone": "out",
                    "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "t", "confirmed": True},
                    "temperature_k": 300.0,
                },
                "outer": {
                    "kind": "wall",
                    "region": "wall_body",
                    "zone": "outer",
                    "heat_flux_w_m2": 500.0,
                },
            },
            "metrics": {
                "t_solid": {
                    "scope": "region",
                    "role": "wall_body",
                    "field": "temperature_k",
                    "reduction": "volume_average",
                    "absolute_tol": 1e-2,
                    "relative_tol": 1e-3,
                }
            },
            "solution": {
                "initialization": "hybrid",
                "stages": [
                    {"iterations": 100},
                    {
                        "time_mode": "transient",
                        "time_step_s": 0.01,
                        "num_time_steps": 20,
                        "max_iter_per_step": 10,
                        "monitor": None,
                        "boundary_updates": {
                            "inlet": {
                                "velocity_m_s": {
                                    "type": "sinusoidal",
                                    "mean": 1.0,
                                    "amplitude": 0.2,
                                    "frequency_hz": 5.0,
                                    "unit": "m/s",
                                }
                            }
                        },
                    },
                ],
            },
            "characteristic_length": {"value": 0.05, "unit": "m", "origin": "d", "confirmed": True},
            "acceptance": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 1.0},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
            "confirmed": True,
            "origin": "stage2-test",
        }
        spec, _ = normalize_project(raw)
        caps = extract_spec_capabilities(spec)
        self.assertIn("time.transient", caps)
        self.assertIn("time.multistage_steady_to_transient", caps)
        self.assertIn("expression.sinusoidal_bc", caps)
        self.assertIn("conservation.transient_storage", caps)
        self.assertEqual(setup_issues(spec), [])
        scope = thermal_scope(spec, ["hex"])
        self.assertEqual(scope["time_mode"], "transient")

    def test_v3_axisymmetric_species_combustion_and_lossless_v2_upgrade(self) -> None:
        v2_comb = {
            "schema_version": 2,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/burner.msh.h5",
                "sha256": "c" * 64,
                "dimension": 2,
                "coord_unit": "m",
            },
            "physics": {
                "time_mode": "steady",
                "solver": "pressure-based",
                "two_dim_space": "axisymmetric",
                "turbulence": "k-epsilon-realizable",
                "enhanced_wall": True,
                "energy": True,
                "reactions": "eddy-dissipation",
                "turbulent_schmidt": 0.7,
                "operating_pressure_pa": 101325.0,
            },
            "materials": {
                "methane_air": {
                    "name": "methane-air",
                    "fluent_database_mixture": "methane-air",
                    "species": ["ch4", "o2", "co2", "h2o", "n2"],
                    "density_law": "incompressible-ideal-gas",
                }
            },
            "regions": {"fluid-combustor": "methane_air"},
            "boundaries": {
                "fuel": {
                    "kind": "velocity-inlet",
                    "zone": "fuel-in",
                    "velocity_m_s": 5.0,
                    "temperature_k": 300.0,
                    "turbulence_intensity": 0.05,
                    "hydraulic_diameter_m": 0.01,
                    "mass_fractions": {"ch4": 1.0, "o2": 0.0, "co2": 0.0, "h2o": 0.0, "n2": 0.0},
                },
                "outlet": {
                    "kind": "pressure-outlet",
                    "zone": "out",
                    "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "t", "confirmed": True},
                    "temperature_k": 300.0,
                    "turbulence_intensity": 0.05,
                    "hydraulic_diameter_m": 0.1,
                    "mass_fractions": {"ch4": 0.0, "o2": 0.23, "co2": 0.0, "h2o": 0.0, "n2": 0.77},
                },
                "axis": {"kind": "axis", "zone": "axis"},
                "wall": {"kind": "wall", "zone": "wall", "heat_flux_w_m2": 0.0},
            },
            "characteristic_length": {"value": 0.1, "unit": "m", "origin": "d", "confirmed": True},
            "acceptance": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 5.0},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
            "confirmed": True,
            "origin": "stage2-test",
        }
        v3 = upgrade_v2_to_v3(v2_comb)
        norm, _ = normalize_project(v3)
        self.assertEqual(norm["schema_version"], 3)
        self.assertTrue(norm["regime"]["axisymmetric"])
        self.assertTrue(norm["regime"]["reacting"])
        self.assertEqual(norm["materials"]["methane_air"]["kind"], "mixture")
        caps = extract_spec_capabilities(norm)
        for expected in ("boundary.axis", "species.transport", "species.volumetric_reactions"):
            self.assertIn(expected, caps)

        # Executable regional_setup passes precheck cleanly
        v3_exec = copy.deepcopy(v3)
        v3_exec["execution"] = "regional_setup"
        norm_exec, _ = normalize_project(v3_exec)
        self.assertEqual(setup_issues(norm_exec), [])

    def test_v3_viscous_heating_and_transient_upgrade_roundtrip(self) -> None:
        v2_comp = {
            "schema_version": 2,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/nozzle.msh.h5",
                "sha256": "d" * 64,
                "dimension": 2,
                "coord_unit": "m",
                "planar_depth": {"value": 1.0, "unit": "m", "origin": "t", "confirmed": True},
            },
            "physics": {
                "time_mode": "transient",
                "transient_formulation": "second-order-implicit",
                "solver": "pressure-based",
                "turbulence": "sst-k-omega",
                "energy": True,
                "compressible": True,
                "viscous_heating": True,
                "operating_pressure_pa": 101325.0,
            },
            "materials": {
                "air": {
                    "name": "air",
                    "density_law": "ideal-gas",
                    "molecular_weight_kg_kmol": 28.966,
                    "viscosity_law": "sutherland",
                    "specific_heat_j_kg_k": 1006.43,
                    "thermal_conductivity_w_m_k": 0.0242,
                }
            },
            "regions": {"fluid": "air"},
            "boundaries": {
                "inlet": {
                    "kind": "pressure-inlet",
                    "zone": "in",
                    "total_pressure": {"value": 100000.0, "unit": "Pa", "origin": "t", "confirmed": True},
                    "supersonic_initial_gauge_pressure": {"value": 50000.0, "unit": "Pa", "origin": "t", "confirmed": True},
                    "temperature_k": 320.0,
                    "turbulence_intensity": 0.05,
                    "viscosity_ratio": 10.0,
                },
                "outlet": {
                    "kind": "pressure-outlet",
                    "zone": "out",
                    "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "t", "confirmed": True},
                    "temperature_k": 300.0,
                    "turbulence_intensity": 0.05,
                    "viscosity_ratio": 10.0,
                },
                "wall": {"kind": "wall", "zone": "wall", "heat_flux_w_m2": 0.0},
            },
            "characteristic_length": {"value": 0.1, "unit": "m", "origin": "t", "confirmed": True},
            "acceptance": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 1.0},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "stage2-test",
        }
        v3 = upgrade_v2_to_v3(v2_comp)
        norm, _ = normalize_project(v3)
        self.assertTrue(norm["physics"]["viscous_heating"])
        self.assertEqual(norm["physics"]["time_mode"], "transient")
        self.assertIn("thermal.viscous_heating", extract_spec_capabilities(norm))


if __name__ == "__main__":
    unittest.main()
