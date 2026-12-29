"""Regression tests for Wave 1 universal CFD kernel capabilities.

Covers:
  - CapabilityRegistry & 6-axis orthogonal physical well-posedness
  - Fine-grained SP0 qualification isolation (no inheritance from configure_flow)
  - api_discover(path="capabilities") & category filtering
  - Frozen EntitySelector multi-zone resolution & SHA-256 anchoring
  - Unified MeasurementSpec + ReferenceValuesSpec + Fluent write/readback/evaluate
  - Shared orthogonal wall motion & shear_condition adapter in both v2 and v3
  - Open external-aero moving road (Ahmed-body style) & closed cavities (zero hardcoding)
"""
from __future__ import annotations

import copy
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from omp_platform.tx.capabilities import (
    assess_physical_wellposedness,
    capability_qualification_status,
    check_capability_compatibility,
    extract_spec_capabilities,
    list_capabilities,
)
from omp_platform.tx.case_spec_ir import UnsupportedRoute, compile_transaction_plan
from omp_platform.tx.entities import resolve_entity_groups
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.measurements import (
    apply_reference_values,
    configure_force_measurement,
    evaluate_force_measurements,
)
from pyfluent_mcp_compat.backends.shared_boundaries import apply_wall_momentum
from tests.test_b5_stages import RecordingControl
from pyfluent_mcp_compat.server import OmpMcpServer


class _FakeSetting:
    def __init__(self, state=None, allowed=None) -> None:
        self._state = state
        self._allowed = list(allowed) if allowed is not None else None

    def get_state(self):
        return self._state

    def set_state(self, val) -> None:
        self._state = val

    def allowed_values(self):
        if self._allowed is None:
            raise AttributeError("no allowed_values")
        return list(self._allowed)


class _FakeVelocityRows:
    def __init__(self, dim: int = 3) -> None:
        self._items = [SimpleNamespace(value=_FakeSetting(0.0)) for _ in range(dim)]

    def get_size(self) -> int:
        return len(self._items)

    def resize(self, *, size: int) -> None:
        self._items = [SimpleNamespace(value=_FakeSetting(0.0)) for _ in range(size)]

    def __getitem__(self, idx: int):
        return self._items[idx]


class _FakeReportGroup:
    def __init__(self, *, is_moment: bool = False) -> None:
        self._items: dict[str, Any] = {}
        self._is_moment = is_moment

    def get_object_names(self) -> list[str]:
        return sorted(self._items)

    def create(self, name: str) -> None:
        if self._is_moment:
            self._items[name] = SimpleNamespace(
                zones=_FakeSetting([]),
                report_output_type=_FakeSetting(
                    "Moment" if self._is_moment else "Drag Force",
                    ["Moment", "Moment Coefficient"]
                    if self._is_moment
                    else ["Drag Force", "Drag Coefficient", "Lift Force", "Lift Coefficient"],
                ),
                per_zone=_FakeSetting(False),
                mom_center=_FakeSetting([0.0, 0.0, 0.0]),
                mom_axis=_FakeSetting([0.0, 1.0, 0.0]),
            )
        else:
            self._items[name] = SimpleNamespace(
                zones=_FakeSetting([]),
                report_output_type=_FakeSetting(
                    "Moment" if self._is_moment else "Drag Force",
                    ["Moment", "Moment Coefficient"]
                    if self._is_moment
                    else ["Drag Force", "Drag Coefficient", "Lift Force", "Lift Coefficient"],
                ),
                per_zone=_FakeSetting(False),
                force_vector=_FakeSetting([1.0, 0.0, 0.0]),
            )

    def __getitem__(self, name: str):
        return self._items[name]


def _external_aero_v2_spec() -> dict:
    """Generic 3D external aerodynamics spec (multi-wall body + moving ground + slip top + Cd/Cl)."""
    return {
        "schema_version": 2,
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/external_body.msh.h5",
            "sha256": "a" * 64,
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
        "materials": {"air": {"name": "air", "density_kg_m3": 1.225, "viscosity_pa_s": 1.7894e-5}},
        "regions": {"fluid": "air"},
        "boundaries": {
            "inlet": {
                "kind": "velocity-inlet",
                "zone": "inlet",
                "velocity_m_s": 40.0,
                "turbulence_intensity": 0.01,
                "viscosity_ratio": 5.0,
            },
            "outlet": {
                "kind": "pressure-outlet",
                "zone": "outlet",
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True},
                "turbulence_intensity": 0.01,
                "viscosity_ratio": 5.0,
            },
            "symmetry_mid": {"kind": "symmetry", "zone": "symmetry"},
            "ceiling": {"kind": "wall", "zone": "wall_top", "shear_condition": "specified-shear", "shear_stress_pa": [0.0, 0.0, 0.0]},
            "ground": {"kind": "wall", "zone": "wall_road", "wall_motion": "moving", "wall_velocity_m_s": [40.0, 0.0, 0.0]},
            "body_front": {"kind": "wall", "zone": "wall_body_front"},
            "body_main": {"kind": "wall", "zone": "wall_body_main"},
            "body_rear": {"kind": "wall", "zone": "wall_body_rear"},
        },
        "entity_groups": {
            "vehicle_body": {
                "entity_type": "boundary",
                "kind": "wall",
                "name_pattern": "wall_body_*",
                "exclude": ["wall_road"],
                "require_nonempty": True,
            }
        },
        "reference_values": {
            "area_m2": 0.056,
            "density_kg_m3": 1.225,
            "velocity_m_s": 40.0,
            "length_m": 1.044,
        },
        "measurements": {
            "cd_body": {
                "kind": "force",
                "entity_group": "vehicle_body",
                "quantity": "drag_coefficient",
                "force_vector": [1.0, 0.0, 0.0],
                "absolute_tol": 1e-4,
                "relative_tol": 1e-3,
            },
            "cl_body": {
                "kind": "force",
                "entity_group": "vehicle_body",
                "quantity": "lift_coefficient",
                "force_vector": [0.0, 0.0, 1.0],
            },
        },
        "characteristic_length": {"value": 1.044, "unit": "m", "origin": "body length", "confirmed": True},
        "solution": {
            "initialization": "hybrid",
            "coupling": "Coupled",
            "stages": [{"iterations": 200, "monitor": None}],
        },
        "acceptance": {"mass_balance_rel_tol": 1e-3},
        "resources": {"max_cores": 4, "max_ram_gb": 8.0},
        "confirmed": True,
        "origin": "wave1-external-aero-test",
    }


class TestWave1UniversalKernel(unittest.TestCase):
    def test_external_aero_spec_entity_groups_measurements_and_compilation(self) -> None:
        raw = _external_aero_v2_spec()
        norm, physical = normalize_project(raw)

        # Entity group frozen resolution & hash
        grp = norm["resolved_entity_groups"]["vehicle_body"]
        self.assertEqual(grp["zones"], ["wall_body_front", "wall_body_main", "wall_body_rear"])
        self.assertEqual(len(grp["resolved_sha256"]), 64)
        self.assertIn("resolved_entity_groups", physical)

        # Measurement resolved to all 3 body walls with scaled=True
        cd = norm["measurements"]["cd_body"]
        self.assertEqual(cd["zones"], ["wall_body_front", "wall_body_main", "wall_body_rear"])
        self.assertTrue(cd["scaled"])

        # 6-axis physical well-posedness
        wp = assess_physical_wellposedness(norm)
        self.assertTrue(wp["well_posed"], wp["issues"])
        self.assertEqual(wp["dimensions"]["mass_exchange"], "open_inlet_outlet")
        self.assertIn("moving_wall", wp["dimensions"]["driving_mechanisms"])
        self.assertIn("inlet_flow", wp["dimensions"]["driving_mechanisms"])
        self.assertIn("measurement.force_coefficient", wp["capabilities"])
        self.assertIn("wall.moving", wp["capabilities"])
        self.assertIn("wall.specified_shear", wp["capabilities"])

        # Compiles cleanly through CaseSpecIR into solve_spec with reference_values & measurements forwarded
        plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source="inputs/geometry/external_body.msh.h5")
        cfg_op = next(op for op in plan.ops if op.op_type == "configure_flow")
        self.assertEqual(cfg_op.params["reference_values"]["area_m2"], 0.056)
        self.assertIn("cd_body", cfg_op.params["measurements"])
        self.assertEqual(cfg_op.params["dimension"], 3)

    def test_v3_open_flow_allows_moving_ground_wall(self) -> None:
        """Wave 1 relaxes the artificial closed-loop-only restriction on wall_velocity_m_s."""
        v3_open = {
            "schema_version": 3,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/road.msh.h5",
                "sha256": "b" * 64,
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
            "materials": {"air": {"kind": "fluid", "name": "air", "density_kg_m3": 1.225, "viscosity_pa_s": 1.7894e-5}},
            "regions": {"domain": {"kind": "fluid", "material": "air", "zone": "fluid"}},
            "interfaces": {},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "region": "domain", "zone": "in", "velocity_m_s": 30.0, "turbulence_intensity": 0.02, "viscosity_ratio": 5.0},
                "outlet": {"kind": "pressure-outlet", "region": "domain", "zone": "out", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "t", "confirmed": True}, "turbulence_intensity": 0.02, "viscosity_ratio": 5.0},
                "road": {"kind": "wall", "region": "domain", "zone": "road", "wall_motion": "moving", "wall_velocity_m_s": [30.0, 0.0, 0.0]},
                "body": {"kind": "wall", "region": "domain", "zone": "body"},
            },
            "sources": {},
            "metrics": {},
            "characteristic_length": {"value": 1.0, "unit": "m", "origin": "t", "confirmed": True},
            "acceptance": {"mass_balance_rel_tol": 1e-3},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "wave1-v3-moving-road",
        }
        norm, _ = normalize_project(v3_open)
        self.assertEqual(norm["boundaries"]["road"]["wall_velocity_m_s"], [30.0, 0.0, 0.0])

    def test_orthogonal_wellposedness_closed_cavities_and_conflicts(self) -> None:
        # Closed lid-driven cavity (Ghia 1982 style) is well-posed
        lid_spec = {
            "schema_version": 2,
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
            "boundaries": {
                "lid": {"kind": "wall", "zone": "top", "wall_motion": "moving", "wall_velocity_m_s": [1.0, 0.0]},
                "walls": {"kind": "wall", "zone": "sides"},
            },
        }
        wp_lid = assess_physical_wellposedness(lid_spec)
        self.assertTrue(wp_lid["well_posed"], wp_lid["issues"])
        self.assertEqual(wp_lid["dimensions"]["mass_exchange"], "closed_loop")
        self.assertIn("moving_wall", wp_lid["dimensions"]["driving_mechanisms"])

        # Closed natural-convection cavity (de Vahl Davis 1983 style) is well-posed
        buoy_spec = {
            "schema_version": 3,
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": True, "gravity_m_s2": [0.0, -9.81]},
            "materials": {"air": {"kind": "fluid", "density_kg_m3": {"law": "boussinesq", "reference_kg_m3": 1.2, "operating_temperature_k": 300.0, "thermal_expansion_1_k": 3.3e-3}}},
            "regions": {"cavity": {"kind": "fluid", "material": "air"}},
            "boundaries": {
                "hot": {"kind": "wall", "region": "cavity", "temperature_k": 310.0},
                "cold": {"kind": "wall", "region": "cavity", "temperature_k": 290.0},
            },
        }
        wp_buoy = assess_physical_wellposedness(buoy_spec)
        self.assertTrue(wp_buoy["well_posed"], wp_buoy["issues"])
        self.assertEqual(wp_buoy["dimensions"]["mass_exchange"], "closed_loop")
        self.assertIn("buoyancy", wp_buoy["dimensions"]["driving_mechanisms"])

        # Un-driven stationary wall-only box is rejected
        dead_box = {
            "schema_version": 2,
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
            "boundaries": {"shell": {"kind": "wall", "zone": "skin"}},
        }
        wp_dead = assess_physical_wellposedness(dead_box)
        self.assertFalse(wp_dead["well_posed"])
        self.assertEqual(wp_dead["issues"][0]["code"], "unsupported_flow_topology")

        # Fluent 24.2 mutual exclusion: pressure-inlet + outflow
        conflicts = check_capability_compatibility(["boundary.pressure_inlet", "boundary.outflow"])
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["code"], "capability_conflict")

        # Dependency rule: pressure-far-field requires ideal-gas + energy
        reqs = check_capability_compatibility(["boundary.pressure_far_field"])
        self.assertEqual({r["code"] for r in reqs}, {"capability_missing_requirement"})
        self.assertEqual(len(reqs), 2)

    def test_qualification_isolation_no_implicit_inheritance(self) -> None:
        caps = list_capabilities()
        op_states = {"configure_flow": {"state": "verified_live", "evidence": "run-old-01"}}
        qualified = capability_qualification_status(caps, operation_states=op_states, backend_status="available")
        by_id = {row["capability_id"]: row for row in qualified}

        # A generic setup receipt cannot qualify a specific inlet.
        self.assertEqual(by_id["boundary.velocity_inlet"]["state"], "declared_offline")
        # New capabilities MUST NOT inherit configure_flow's verified_live status!
        self.assertEqual(by_id["wall.moving"]["state"], "declared_offline")
        self.assertFalse(by_id["wall.moving"]["verified_live"])
        self.assertEqual(by_id["wall.specified_shear"]["state"], "declared_offline")
        self.assertEqual(by_id["measurement.force_coefficient"]["state"], "declared_offline")
        # Wave 2 implemented capabilities still must NOT inherit configure_flow's verified_live status
        self.assertEqual(by_id["boundary.pressure_far_field"]["state"], "declared_offline")
        self.assertFalse(by_id["boundary.pressure_far_field"]["verified_live"])
        # Unimplemented planned capabilities stay unavailable
        self.assertEqual(by_id["boundary.outflow"]["state"], "unavailable")

    def test_api_discover_capabilities_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server = OmpMcpServer(allowed_roots=[tmp], backend_mode="fake")
            res = server.call_tool("api_discover", {"path": "capabilities"})
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["source"], "capability_registry")
            self.assertGreaterEqual(res["count"], 25)
            ids = {c["capability_id"] for c in res["capabilities"]}
            self.assertIn("measurement.force_coefficient", ids)
            self.assertIn("wall.specified_shear", ids)

            # Category filter
            res_meas = server.call_tool("api_discover", {"path": "capabilities.measurement"})
            self.assertEqual(res_meas["status"], "ok")
            self.assertTrue(all(c["category"] == "measurement" for c in res_meas["capabilities"]))

    def test_entity_selector_and_measurement_fail_closed_guards(self) -> None:
        # Empty glob match fails closed when require_nonempty=True
        with self.assertRaisesRegex(ValueError, "matched zero boundary zones"):
            resolve_entity_groups(
                {"missing_grp": {"entity_type": "boundary", "name_pattern": "no_such_*"}},
                boundaries={"w": {"kind": "wall", "zone": "wall_a"}},
            )

        # Force coefficient without reference_values fails closed
        bad_ref = _external_aero_v2_spec()
        del bad_ref["reference_values"]
        with self.assertRaisesRegex(ValueError, "requires reference_values"):
            normalize_project(bad_ref)

        # Force measurement targeting non-wall boundary fails closed
        bad_force = _external_aero_v2_spec()
        bad_force["measurements"]["bad_drag"] = {
            "kind": "force",
            "role": "inlet",
            "quantity": "drag",
            "force_vector": [1.0, 0.0, 0.0],
        }
        with self.assertRaisesRegex(ValueError, "force measurement requires wall boundary"):
            normalize_project(bad_force)

        # Specified-shear combined with moving wall velocity fails closed
        bad_wall = _external_aero_v2_spec()
        bad_wall["boundaries"]["ceiling"]["wall_velocity_m_s"] = [10.0, 0.0, 0.0]
        with self.assertRaisesRegex(ValueError, "specified-shear wall cannot combine with moving wall velocity"):
            normalize_project(bad_wall)

    def test_shared_wall_and_measurement_fluent_adapters(self) -> None:
        # 1. Moving wall write + readback
        moving_wall = SimpleNamespace(
            momentum=SimpleNamespace(
                shear_condition=_FakeSetting("No Slip", ["No Slip", "Specified Shear"]),
                wall_motion=_FakeSetting("Stationary Wall", ["Stationary Wall", "Moving Wall"]),
                components=_FakeSetting(False),
                velocity_components=_FakeVelocityRows(3),
            )
        )
        obs: dict = {}
        guard = RecordingControl()
        apply_wall_momentum(
            moving_wall,
            "wall_road",
            {"wall_motion": "moving", "wall_velocity_m_s": [40.0, 0.0, 0.0]},
            dimension=3,
            guard=guard,
            observed=obs,
        )
        self.assertEqual(obs["wall_road.wall_motion"], "Moving Wall")
        self.assertEqual(obs["wall_road.velocity_0"], 40.0)
        # Identical readback pass without write access
        obs_rb: dict = {}
        apply_wall_momentum(
            moving_wall,
            "wall_road",
            {"wall_motion": "moving", "wall_velocity_m_s": [40.0, 0.0, 0.0]},
            dimension=3,
            guard=None,
            observed=obs_rb,
        )
        self.assertEqual(obs_rb["wall_road.velocity_0"], 40.0)

        # 2. Specified-shear slip wall write + readback
        slip_wall = SimpleNamespace(
            momentum=SimpleNamespace(
                shear_condition=_FakeSetting("No Slip", ["No Slip", "Specified Shear"]),
                shear_stress=_FakeVelocityRows(3),
            )
        )
        obs_slip: dict = {}
        apply_wall_momentum(
            slip_wall,
            "wall_top",
            {"shear_condition": "specified-shear", "shear_stress_pa": [0.0, 0.0, 0.0]},
            dimension=3,
            guard=guard,
            observed=obs_slip,
        )
        self.assertEqual(obs_slip["wall_top.shear"], "Specified Shear")
        self.assertEqual(obs_slip["wall_top.shear_stress_0"], 0.0)

        # 3. Reference values & multi-wall force coefficient write/readback/evaluate
        rv = SimpleNamespace(
            area=_FakeSetting(1.0),
            density=_FakeSetting(1.0),
            velocity=_FakeSetting(1.0),
            length=_FakeSetting(1.0),
            depth=_FakeSetting(1.0),
            temperature=_FakeSetting(288.16),
            viscosity=_FakeSetting(1.7894e-5),
        )
        drag_grp = _FakeReportGroup()
        lift_grp = _FakeReportGroup()
        # Match real Fluent 24.2 SP0 report_definitions.compute() list[dict] + [value, 0] format
        compute_payload = {"cd_body": [0.295, 0], "cl_body": [-0.042, 0]}
        session = SimpleNamespace(
            settings=SimpleNamespace(
                setup=SimpleNamespace(reference_values=rv),
                solution=SimpleNamespace(
                    report_definitions=SimpleNamespace(
                        drag=drag_grp,
                        lift=lift_grp,
                        compute=lambda report_defs: [{k: compute_payload[k]} for k in report_defs],
                    )
                ),
            )
        )
        rv_obs = apply_reference_values(
            session, {"area_m2": 0.056, "density_kg_m3": 1.225, "velocity_m_s": 40.0, "length_m": 1.044}, guard=guard
        )
        self.assertAlmostEqual(rv_obs["area_m2"], 0.056)
        self.assertAlmostEqual(rv_obs["velocity_m_s"], 40.0)

        norm, _ = normalize_project(_external_aero_v2_spec())
        cd_obs = configure_force_measurement(session, "cd_body", norm["measurements"]["cd_body"], guard=guard)
        self.assertEqual(cd_obs["zones"], ["wall_body_front", "wall_body_main", "wall_body_rear"])
        self.assertTrue(cd_obs["scaled"])
        configure_force_measurement(session, "cl_body", norm["measurements"]["cl_body"], guard=guard)

        vals = evaluate_force_measurements(session, norm["measurements"])
        self.assertAlmostEqual(vals["cd_body"], 0.295)
        self.assertAlmostEqual(vals["cl_body"], -0.042)

        # NaN measurement result must fail closed (never coerce to 0)
        compute_payload["cd_body"] = float("nan")
        with self.assertRaisesRegex(ValueError, "measurement_non_finite"):
            evaluate_force_measurements(session, norm["measurements"])


if __name__ == "__main__":
    unittest.main()
