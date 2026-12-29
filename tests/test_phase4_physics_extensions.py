"""Regression tests for Phase 4.2 declarative physics extensions: transient, compressible, radiation, MRF."""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests._demo_fixtures import load_synthetic_spec as load_case_spec
from omp_platform.project.manager import compute_required_actions
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.regional_spec import MRFZone, RegionalSpec
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.steady import run_stage


class _FakeNode:
    def __init__(self, value=None, allowed=None) -> None:
        self.value_state = value
        self._allowed = allowed or []

    def set_state(self, val) -> None:
        self.value_state = val

    def get_state(self):
        return self.value_state

    def allowed_values(self):
        return list(self._allowed)


class TestPhase4PhysicsExtensions(unittest.TestCase):
    def test_transient_v2_spec_compilation_and_dual_time_iterate(self) -> None:
        spec = {
            "schema_version": 2,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/duct.msh",
                "sha256": "a" * 64,
                "dimension": 3,
                "coord_unit": "m",
            },
            "physics": {
                "time_mode": "transient",
                "solver": "pressure-based",
                "turbulence": "sst-k-omega",
                "energy": False,
                "operating_pressure_pa": 101325.0,
            },
            "materials": {"air": {"name": "air", "density_kg_m3": 1.225, "viscosity_pa_s": 1.7894e-5}},
            "regions": {"fluid": "air"},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "zone": "inlet", "velocity_m_s": 2.0, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
                "outlet": {"kind": "pressure-outlet", "zone": "outlet", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True}, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
                "wall": {"kind": "wall", "zone": "wall"},
            },
            "characteristic_length": {"value": 0.1, "unit": "m", "origin": "test", "confirmed": True},
            "solution": {
                "initialization": "hybrid",
                "coupling": "SIMPLE",
                "stages": [
                    {"time_step_s": 0.005, "num_time_steps": 40, "max_iter_per_step": 15, "monitor": None}
                ],
            },
            "acceptance": {"mass_balance_rel_tol": 0.001},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "unit test transient",
        }
        norm, _ = normalize_project(spec)
        self.assertEqual(norm["physics"]["time_mode"], "transient")
        self.assertEqual(norm["physics"]["transient_formulation"], "second-order-implicit")
        self.assertEqual(norm["solution"]["stages"][0]["iterations"], 600)
        self.assertEqual(compute_required_actions(norm), ["solve", "qualify"])

        # Steady physics forbids transient time-step fields
        bad_steady = json.loads(json.dumps(spec))
        bad_steady["physics"]["time_mode"] = "steady"
        with self.assertRaisesRegex(ValueError, "steady physics forbids transient"):
            normalize_project(bad_steady)

        # Mock run_stage invokes dual_time_iterate with configured time_step_size
        calls = []
        dt_node = _FakeNode()
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "stage-0.trn"
            session = SimpleNamespace(
                application_runtime=SimpleNamespace(is_solution_data_available=lambda: True),
                settings=SimpleNamespace(
                    file=SimpleNamespace(start_transcript=lambda **kw: trn.write_text("", encoding="utf-8"),
                                         stop_transcript=lambda: None),
                    solution=SimpleNamespace(
                        run_calculation=SimpleNamespace(
                            transient_controls=SimpleNamespace(time_step_size=dt_node),
                            dual_time_iterate=lambda **kw: calls.append(kw),
                        )
                    )
                ),
            )
            from tests.test_b5_stages import RecordingControl
            run_stage(session, norm["solution"]["stages"][0], trn, guard=RecordingControl(), collect=False)
        self.assertEqual(dt_node.get_state(), 0.005)
        self.assertEqual(calls, [{"time_step_count": 40, "max_iter_per_step": 15}])

    def test_compressible_ideal_gas_and_pressure_inlet_spec(self) -> None:
        spec = {
            "schema_version": 2,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/nozzle.msh",
                "sha256": "b" * 64,
                "dimension": 3,
                "coord_unit": "m",
            },
            "physics": {
                "time_mode": "steady",
                "solver": "pressure-based",
                "turbulence": "sst-k-omega",
                "energy": True,
                "compressible": True,
                "operating_pressure_pa": 101325.0,
            },
            "materials": {
                "air": {
                    "name": "air",
                    "density_law": "ideal-gas",
                    "molecular_weight_kg_kmol": 28.966,
                    "viscosity_pa_s": 1.7894e-5,
                    "specific_heat_j_kg_k": 1006.43,
                    "thermal_conductivity_w_m_k": 0.0242,
                }
            },
            "regions": {"fluid": "air"},
            "boundaries": {
                "inlet": {
                    "kind": "pressure-inlet",
                    "zone": "inlet",
                    "total_pressure": {"value": 50.0, "unit": "kPa", "origin": "test", "confirmed": True},
                    "supersonic_initial_gauge_pressure": {"value": 10.0, "unit": "kPa", "origin": "test", "confirmed": True},
                    "temperature_k": 350.0,
                    "turbulence_intensity": 0.05,
                    "viscosity_ratio": 10.0,
                },
                "outlet": {
                    "kind": "pressure-outlet",
                    "zone": "outlet",
                    "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True},
                    "temperature_k": 300.0,
                    "turbulence_intensity": 0.05,
                    "viscosity_ratio": 10.0,
                },
                "wall": {"kind": "wall", "zone": "wall", "heat_flux_w_m2": 0.0},
            },
            "characteristic_length": {"value": 0.05, "unit": "m", "origin": "test", "confirmed": True},
            "solution": {"initialization": "hybrid", "coupling": "Coupled", "stages": [{"iterations": 100, "monitor": None}]},
            "acceptance": {"mass_balance_rel_tol": 0.001, "energy_balance_rel_tol": 0.01, "energy_reference_w": 1000.0},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "unit test compressible",
        }
        norm, _ = normalize_project(spec)
        self.assertTrue(norm["regime"]["compressible"])
        self.assertEqual(norm["fluid"]["density_law"], "ideal-gas")
        self.assertEqual(norm["boundaries"]["inlet"]["total_pressure_pa"], 50000.0)
        self.assertEqual(norm["boundaries"]["inlet"]["supersonic_initial_gauge_pressure_pa"], 10000.0)
        self.assertEqual(compute_required_actions(norm), ["solve", "qualify"])

        plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source="nozzle.msh")
        self.assertEqual(plan.expected_readback["boundary_zones"]["inlet"], "pressure-inlet")

        # Compressible with constant density must fail closed
        bad_const = json.loads(json.dumps(spec))
        bad_const["materials"]["air"]["density_law"] = "constant"
        bad_const["materials"]["air"]["density_kg_m3"] = 1.225
        with self.assertRaisesRegex(ValueError, 'density_law="ideal-gas"'):
            normalize_project(bad_const)

    def test_v3_radiation_and_mrf_validation_and_compilation(self) -> None:
        spec = load_case_spec("05-catalytic-converter")
        spec["physics"]["radiation"] = "do"
        fluid_role = next(role for role, reg in spec["regions"].items() if reg["kind"] == "fluid")
        fluid_zone = spec["regions"][fluid_role]["zone"]
        spec["regions"][fluid_role]["mrf"] = {
            "omega_rad_s": 100.0,
            "origin_m": [0.0, 0.0, 0.0],
            "axis": [0.0, 0.0, 2.0],
        }
        norm = RegionalSpec.model_validate(spec).normalize()
        self.assertEqual(norm["physics"]["radiation"], "do")
        mrf = norm["regions"][fluid_role]["mrf"]
        self.assertEqual(mrf["omega_rad_s"], 100.0)
        self.assertAlmostEqual(mrf["axis"][2], 1.0, places=12)

        plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source="cat.msh")
        setup_op = next(op for op in plan.ops if op.op_type == "regional_setup")
        self.assertEqual(setup_op.params["physics"]["radiation"], "do")
        self.assertIsNotNone(setup_op.params["cells"][fluid_zone]["mrf"])

        # Radiation without energy must fail closed
        bad_rad = json.loads(json.dumps(spec))
        bad_rad["physics"]["energy"] = False
        with self.assertRaisesRegex(ValueError, "radiation model requires energy=true"):
            RegionalSpec.model_validate(bad_rad)

        # MRF zero axis fails closed
        with self.assertRaisesRegex(ValueError, "non-zero 3D vector"):
            MRFZone(omega_rad_s=10.0, origin_m=[0.0, 0.0, 0.0], axis=[0.0, 0.0, 0.0])

    def test_declarative_periodic_recovery_and_v3_periodic_pairs(self) -> None:
        from omp_platform.tx.simulation_spec import MeshRecipe, PeriodicRecoveryStep

        # Valid bounded translational periodic recovery
        recipe = MeshRecipe.model_validate({
            "method": "fluent-watertight-polyhexcore",
            "profile": "ftm-dirty-geometry",
            "workflow_type": "Watertight Geometry",
            "max_cells": 500000,
            "auto_mesh_interfaces": True,
            "slit_solid_interiors": True,
            "periodic_boundaries": [
                {
                    "type": "translational",
                    "method": "semi-auto",
                    "zones": ["periodic-1-high", "periodic-5*"],
                    "offset": [0.0, 0.0, -2.3],
                    "after_task": "Create Regions",
                }
            ],
            "workflow_tasks": [{"task": "Import Geometry", "args": {"FileName": "$SOURCE_PATH"}}],
        })
        self.assertEqual(len(recipe.periodic_boundaries), 1)
        self.assertTrue(recipe.auto_mesh_interfaces)

        # Injection / unsafe tokens in periodic zones must fail closed
        for bad_zone in ("periodic-1; /file/write-case evil", "periodic\n/exit", "../etc/passwd", "zone(1)"):
            with self.assertRaisesRegex(ValueError, "unsafe periodic zone pattern"):
                PeriodicRecoveryStep(type="translational", zones=[bad_zone], offset=[0.0, 0.0, -2.3])
        with self.assertRaisesRegex(ValueError, "non-zero"):
            PeriodicRecoveryStep(type="translational", zones=["periodic-1"], offset=[0.0, 0.0, 0.0])
        with self.assertRaisesRegex(ValueError, "ALLOWED_WORKFLOW_TASKS"):
            PeriodicRecoveryStep(type="translational", zones=["periodic-1"], offset=[0.0, 0.0, -1.0], after_task="Run Custom Journal")

        # v3 RegionalSpec periodic_pairs + PorousMedium.laminar_zone + source.kind='case' -> load_case
        spec = load_case_spec("05-catalytic-converter")
        baseline_norm = RegionalSpec.model_validate(spec).normalize()
        self.assertNotIn("periodic_pairs", baseline_norm)
        self.assertNotIn("laminar_zone", baseline_norm["regions"]["substrate_flow"]["porous"])

        spec["source"]["kind"] = "case"
        spec["source"]["rel_path"] = "inputs/geometry/catalytic_converter.cas.h5"
        spec["regions"]["substrate_flow"]["porous"]["laminar_zone"] = True
        spec["periodic_pairs"] = {
            "span_per": {
                "region": "substrate_flow",
                "zone": "periodic-1-high",
                "shadow_zone": "periodic-1-low",
                "periodic_type": "translational",
            }
        }
        norm = RegionalSpec.model_validate(spec).normalize()
        self.assertTrue(norm["regions"]["substrate_flow"]["porous"]["laminar_zone"])
        self.assertEqual(norm["periodic_pairs"]["span_per"]["periodic_type"], "translational")
        plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source="cat.cas.h5")
        self.assertEqual(plan.ops[0].op_type, "load_case")
        setup_op = next(op for op in plan.ops if op.op_type == "regional_setup")
        self.assertEqual(setup_op.params["periodic_pairs"]["span_per"]["owner"], "fluid-substrate-1")

        # Duplicate zone between boundary and periodic pair must fail closed
        bad_dup = json.loads(json.dumps(spec))
        bad_dup["periodic_pairs"]["span_per"]["zone"] = "inlet"
        with self.assertRaisesRegex(ValueError, "duplicate zone binding"):
            RegionalSpec.model_validate(bad_dup).normalize()

        # native_mesh_check accepts Fluent 24.2 SP0 Periodic zone translation lines and records zone IDs
        from omp_platform.meshing.quality import native_mesh_check
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "periodic-check.trn"
            trn.write_text(
                " Domain Extents:\n"
                "   x-coordinate: min (m) = 0.0, max (m) = 0.022\n"
                " Volume statistics:\n"
                "   minimum volume (m3): 3.99e-14\n"
                " Face area statistics:\n"
                "   minimum face area (m2): 4.95e-11\n"
                " Checking mesh...\n"
                "   Periodic zone 727: x-translation: min (m) = 0.0, max (m) = 0.0\n"
                "                      y-translation: min (m) = 0.0, max (m) = 0.0\n"
                "                      z-translation: min (m) = -2.3e-03, max (m) = -2.3e-03.\n"
                "Done.\n",
                encoding="utf-8",
            )
            chk = native_mesh_check(trn)
            self.assertEqual(chk["periodic_zones"], [727])
            self.assertAlmostEqual(chk["minimum_volume"], 3.99e-14)


if __name__ == "__main__":
    unittest.main()
