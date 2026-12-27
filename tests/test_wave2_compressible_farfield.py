"""Regression tests for Wave 2 compressible far-field, density-based, Sutherland, SA, FMG, and Cp."""
from __future__ import annotations

import contextlib
import copy
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from omp_platform.convergence.criteria import equations
from omp_platform.post.aerodynamics import extract_wall_cp_profile
from omp_platform.post.solve_evidence import conservation_metrics
from omp_platform.tx.capabilities import assess_physical_wellposedness
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.backends.steady import configure_flow, numerics


class _FakeNode:
    def __init__(self, state=None, allowed=None, active: bool = True) -> None:
        self._state = state
        self._allowed = list(allowed) if allowed is not None else None
        self._active = active

    def get_state(self):
        return self._state

    def set_state(self, val) -> None:
        self._state = val

    def allowed_values(self):
        if self._allowed is None:
            raise AttributeError("no allowed_values")
        return list(self._allowed)

    def is_active(self) -> bool:
        return self._active


class _FakeList:
    def __init__(self, n: int = 3) -> None:
        self._rows = [SimpleNamespace(value=_FakeNode(0.0)) for _ in range(n)]

    def get_size(self) -> int:
        return len(self._rows)

    def resize(self, *, size: int) -> None:
        self._rows = [SimpleNamespace(value=_FakeNode(0.0)) for _ in range(size)]

    def __getitem__(self, idx: int):
        return self._rows[idx]


def _transonic_wing_spec(*, density_based: bool = False, spalart: bool = False) -> dict:
    turbulence = "spalart-allmaras" if spalart else "sst-k-omega"
    ff_bc: dict = {
        "kind": "pressure-far-field",
        "zone": "pressure_farfield",
        "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "official", "confirmed": True},
        "mach_number": 0.8395,
        "angle_of_attack_deg": 3.06,
        "temperature_k": 255.56,
        "viscosity_ratio": 10.0,
    }
    if not spalart:
        ff_bc["turbulence_intensity"] = 0.05

    sol: dict = {
        "initialization": "fmg" if density_based else "hybrid",
        "stages": [{"iterations": 100, "monitor": None}],
    }
    if density_based:
        sol["flux_type"] = "Roe-FDS"
        sol["courant_number"] = 5.0
    else:
        sol["coupling"] = "Coupled"
        sol["pseudo_time_method"] = "global-time-step"

    return {
        "schema_version": 2,
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/wing.msh.h5",
            "sha256": "e" * 64,
            "dimension": 3,
            "coord_unit": "m",
        },
        "physics": {
            "time_mode": "steady",
            "solver": "density-based-implicit" if density_based else "pressure-based",
            "turbulence": turbulence,
            "energy": True,
            "compressible": True,
            "operating_pressure_pa": 80600.0,
        },
        "materials": {
            "air": {
                "name": "air",
                "density_law": "ideal-gas",
                "molecular_weight_kg_kmol": 28.966,
                "viscosity_law": "sutherland",
                "sutherland": {
                    "option": "three-coefficient-method",
                    "reference_viscosity_pa_s": 1.716e-5,
                    "reference_temperature_k": 273.11,
                    "effective_temperature_k": 110.56,
                },
                "specific_heat_j_kg_k": 1006.43,
                "thermal_conductivity_w_m_k": 0.0242,
            }
        },
        "regions": {"fluid": "air"},
        "boundaries": {
            "farfield": ff_bc,
            "symmetry": {"kind": "symmetry", "zone": "symmetry"},
            "wing_top": {"kind": "wall", "zone": "wing_top", "heat_flux_w_m2": 0.0},
            "wing_bottom": {"kind": "wall", "zone": "wing_bottom", "heat_flux_w_m2": 0.0},
            "wing_edge": {"kind": "wall", "zone": "wing_edge", "heat_flux_w_m2": 0.0},
        },
        "entity_groups": {
            "wing_surfaces": {
                "entity_type": "boundary",
                "kind": "wall",
                "name_pattern": "wing_*",
                "require_nonempty": True,
            }
        },
        "reference_values": {
            "area_m2": 0.7532,
            "density_kg_m3": 1.0989,
            "velocity_m_s": 269.0,
            "length_m": 0.64607,
        },
        "measurements": {
            "cd_wing": {
                "kind": "force",
                "entity_group": "wing_surfaces",
                "quantity": "drag_coefficient",
                "force_vector": [0.998574, 0.0, 0.053382],
            },
            "cl_wing": {
                "kind": "force",
                "entity_group": "wing_surfaces",
                "quantity": "lift_coefficient",
                "force_vector": [-0.053382, 0.0, 0.998574],
            },
        },
        "characteristic_length": {"value": 0.64607, "unit": "m", "origin": "mean aero chord", "confirmed": True},
        "solution": sol,
        "acceptance": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 50.0},
        "resources": {"max_cores": 4, "max_ram_gb": 8.0},
        "confirmed": True,
        "origin": "wave2-transonic-wing-test",
    }


class TestWave2CompressibleFarField(unittest.TestCase):
    def test_transonic_wing_spec_normalization_and_compilation(self) -> None:
        raw = _transonic_wing_spec(density_based=False, spalart=False)
        norm, _ = normalize_project(raw)

        # angle_of_attack_deg=3.06 resolves cleanly to unit vector [cos(3.06), 0, sin(3.06)]
        fdir = norm["boundaries"]["farfield"]["flow_direction"]
        self.assertAlmostEqual(fdir[0], math.cos(math.radians(3.06)), places=6)
        self.assertAlmostEqual(fdir[1], 0.0, places=6)
        self.assertAlmostEqual(fdir[2], math.sin(math.radians(3.06)), places=6)

        wp = assess_physical_wellposedness(norm)
        self.assertTrue(wp["well_posed"], wp["issues"])
        self.assertEqual(wp["dimensions"]["mass_exchange"], "open_far_field")
        self.assertEqual(wp["dimensions"]["conservation_policy"], "far_field_reference_flux")
        self.assertIn("boundary.pressure_far_field", wp["capabilities"])
        self.assertIn("viscosity.sutherland", wp["capabilities"])

        plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source="inputs/geometry/wing.msh.h5")
        cfg = next(op for op in plan.ops if op.op_type == "configure_flow")
        self.assertEqual(cfg.params["material"]["viscosity_law"], "sutherland")
        self.assertIn("cd_wing", cfg.params["measurements"])

    def test_density_based_spalart_allmaras_fmg_validation(self) -> None:
        raw = _transonic_wing_spec(density_based=True, spalart=True)
        norm, _ = normalize_project(raw)
        self.assertEqual(norm["physics"]["solver"], "density-based-implicit")
        self.assertEqual(norm["physics"]["turbulence"], "spalart-allmaras")
        self.assertEqual(norm["solution"]["initialization"], "fmg")
        self.assertEqual(norm["solution"]["flux_type"], "Roe-FDS")
        self.assertEqual(norm["solution"]["courant_number"], 5.0)
        self.assertIn("nut", norm["solution"]["residual_criteria"])
        self.assertEqual(equations(3, "spalart-allmaras", True), ["continuity", "x-velocity", "y-velocity", "z-velocity", "nut", "energy"])

        # Fail-closed validation checks
        bad_pb_flux = _transonic_wing_spec(density_based=False)
        bad_pb_flux["solution"]["flux_type"] = "Roe-FDS"
        with self.assertRaisesRegex(ValueError, "flux_type requires a density-based solver"):
            normalize_project(bad_pb_flux)

        bad_db_coupling = _transonic_wing_spec(density_based=True, spalart=True)
        bad_db_coupling["solution"]["coupling"] = "SIMPLE"
        with self.assertRaisesRegex(ValueError, "density-based solver does not use pressure-velocity coupling"):
            normalize_project(bad_db_coupling)

        bad_ff_incomp = _transonic_wing_spec(density_based=False)
        bad_ff_incomp["physics"]["compressible"] = False
        bad_ff_incomp["materials"]["air"]["density_law"] = "constant"
        bad_ff_incomp["materials"]["air"]["density_kg_m3"] = 1.225
        with self.assertRaisesRegex(ValueError, "pressure-far-field requires compressible=true"):
            normalize_project(bad_ff_incomp)

    def test_fluent_adapters_sutherland_farfield_density_based_and_fmg(self) -> None:
        raw = _transonic_wing_spec(density_based=True, spalart=True)
        norm, _ = normalize_project(raw)
        plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source="inputs/geometry/wing.msh.h5")
        cfg_op = next(op for op in plan.ops if op.op_type == "configure_flow")
        num_op = next(op for op in plan.ops if op.op_type == "setup_numerics")

        # Build mock Fluent session with exact SP0 24.2 node layout
        air_mat = SimpleNamespace(
            density=SimpleNamespace(option=_FakeNode("constant"), value=_FakeNode(1.225)),
            molecular_weight=SimpleNamespace(option=_FakeNode("constant"), value=_FakeNode(28.966)),
            viscosity=SimpleNamespace(
                option=_FakeNode("constant"),
                sutherland=SimpleNamespace(
                    option=_FakeNode("three-coefficient-method"),
                    reference_viscosity=_FakeNode(1.716e-5),
                    reference_temperature=_FakeNode(273.11),
                    effective_temperature=_FakeNode(110.56),
                ),
            ),
            specific_heat=SimpleNamespace(option=_FakeNode("constant"), value=_FakeNode(1006.43)),
            thermal_conductivity=SimpleNamespace(option=_FakeNode("constant"), value=_FakeNode(0.0242)),
        )
        ff_bc = SimpleNamespace(
            momentum=SimpleNamespace(
                gauge_pressure=SimpleNamespace(value=_FakeNode(0.0)),
                mach_number=SimpleNamespace(value=_FakeNode(0.5)),
                flow_direction=_FakeList(3),
            ),
            thermal=SimpleNamespace(temperature=SimpleNamespace(value=_FakeNode(300.0))),
            turbulence=SimpleNamespace(
                turbulence_specification=_FakeNode("Turbulent Viscosity Ratio", ["Modified Turbulent Viscosity", "Turbulent Viscosity Ratio"]),
                turbulent_viscosity_ratio=_FakeNode(5.0, active=False),
                turbulent_viscosity_ratio_profile=SimpleNamespace(value=_FakeNode(5.0), is_active=lambda: True),
            ),
        )

        def _wall_node():
            return SimpleNamespace(
                momentum=SimpleNamespace(shear_condition=_FakeNode("No Slip", ["No Slip", "Specified Shear"])),
                thermal=SimpleNamespace(
                    thermal_condition=_FakeNode("heat flux", ["heat flux", "temperature"]),
                    heat_flux=SimpleNamespace(value=_FakeNode(0.0)),
                ),
            )

        walls_dict = {"wing_top": _wall_node(), "wing_bottom": _wall_node(), "wing_edge": _wall_node()}
        drag_reports = {}
        lift_reports = {}

        def _make_report_group(store):
            def _create(name):
                store[name] = SimpleNamespace(
                    zones=_FakeNode([]),
                    report_output_type=_FakeNode("Drag Force", ["Drag Force", "Drag Coefficient", "Lift Force", "Lift Coefficient"]),
                    force_vector=_FakeNode([1.0, 0.0, 0.0]),
                )
            return SimpleNamespace(get_object_names=lambda: sorted(store), create=_create, __getitem__=lambda _s, k: store[k])

        class _MapGroup:
            def __init__(self, items):
                self._items = items
            def get_object_names(self):
                return sorted(self._items)
            def __getitem__(self, k):
                return self._items[k]
            def create(self, k):
                self._items[k] = SimpleNamespace(
                    zones=_FakeNode([]),
                    report_output_type=_FakeNode("Drag Force", ["Drag Force", "Drag Coefficient", "Lift Force", "Lift Coefficient"]),
                    force_vector=_FakeNode([1.0, 0.0, 0.0]),
                )

        init_calls: list[str] = []
        eq_nodes = {
            k: SimpleNamespace(monitor=_FakeNode(True), check_convergence=_FakeNode(True), absolute_criteria=_FakeNode(1e-3))
            for k in ("continuity", "x-velocity", "y-velocity", "z-velocity", "nut", "energy")
        }
        class _EqMap:
            def __getitem__(self, k):
                return eq_nodes[k]

            def get_state(self):
                return {
                    k: {"monitor": True, "check_convergence": True, "absolute_criteria": v.absolute_criteria.get_state()}
                    for k, v in eq_nodes.items()
                }

        session = SimpleNamespace(
            settings=SimpleNamespace(
                setup=SimpleNamespace(
                    general=SimpleNamespace(
                        solver=SimpleNamespace(type=_FakeNode("pressure-based"), time=_FakeNode("steady")),
                        operating_conditions=SimpleNamespace(operating_pressure=_FakeNode(101325.0)),
                    ),
                    models=SimpleNamespace(
                        viscous=SimpleNamespace(model=_FakeNode("laminar")),
                        energy=SimpleNamespace(enabled=_FakeNode(False)),
                        species=SimpleNamespace(model=SimpleNamespace(option=_FakeNode("off"))),
                    ),
                    materials=SimpleNamespace(fluid=_MapGroup({"air": air_mat})),
                    cell_zone_conditions=SimpleNamespace(
                        fluid=_MapGroup({"fluid": SimpleNamespace(general=SimpleNamespace(material=_FakeNode("air")))}),
                        solid=_MapGroup({}),
                    ),
                    boundary_conditions=SimpleNamespace(
                        pressure_far_field=_MapGroup({"pressure_farfield": ff_bc}),
                        symmetry=_MapGroup({"symmetry": SimpleNamespace()}),
                        wall=_MapGroup(walls_dict),
                    ),
                    reference_values=SimpleNamespace(
                        area=_FakeNode(1.0), density=_FakeNode(1.0), velocity=_FakeNode(1.0), length=_FakeNode(1.0)
                    ),
                ),
                solution=SimpleNamespace(
                    methods=SimpleNamespace(
                        p_v_coupling=SimpleNamespace(is_active=lambda: False),
                        flux_type=SimpleNamespace(dbns_cases=SimpleNamespace(flux_type=_FakeNode("Roe-FDS", ["Roe-FDS", "AUSM"]))),
                        discretization_scheme=_FakeNode({"flow": "second-order-upwind"}),
                    ),
                    controls=SimpleNamespace(
                        p_v_controls=_FakeNode({}, active=False),
                        relaxation_factor=_FakeNode({}, active=False),
                        under_relaxation=_FakeNode({}, active=False),
                        pseudo_time_explicit_relaxation_factor=_FakeNode({}, active=False),
                        courant_number=_FakeNode(1.0, active=True),
                        equations=_FakeNode({"flow": True, "energy": True, "nut": True}),
                    ),
                    monitor=SimpleNamespace(
                        residual=SimpleNamespace(
                            options=SimpleNamespace(
                                criterion_type=_FakeNode("absolute"),
                                get_state=lambda: {
                                    "criterion_type": "absolute",
                                    "normalize": False,
                                    "print": True,
                                    "residual_values": {"scale_residuals": True, "compute_local_scale": False},
                                },
                            ),
                            equations=_EqMap(),
                        )
                    ),
                    report_definitions=SimpleNamespace(drag=_MapGroup(drag_reports), lift=_MapGroup(lift_reports)),
                    initialization=SimpleNamespace(
                        hybrid_initialize=lambda: init_calls.append("hybrid"),
                        fmg=SimpleNamespace(fmg_initialize=lambda: init_calls.append("fmg")),
                    ),
                ),
            )
        )

        # Write + identical-path readback for Sutherland, SA, pressure-far-field, reference_values & force reports
        snap_w = configure_flow(session, cfg_op.params, write=True)
        self.assertEqual(snap_w["viscosity_law"], "sutherland")
        self.assertEqual(snap_w["turbulence"], "spalart-allmaras")
        self.assertAlmostEqual(snap_w["pressure_farfield.mach_number"], 0.8395)
        self.assertEqual(snap_w["solver"], "density-based-implicit")
        snap_r = configure_flow(session, cfg_op.params, write=False)
        self.assertEqual(snap_r["viscosity_law"], "sutherland")
        from pyfluent_mcp_compat.operation_qualification import _far_field_matches
        bc, = [v for v in norm["boundaries"].values() if v["kind"] == "pressure-far-field"]
        self.assertTrue(_far_field_matches(norm, bc, "pressure_farfield", snap_r))

        # Numerics for density-based (flux_type + courant_number without p_v_coupling)
        ctrl = numerics(session, num_op.params)
        self.assertIsNone(ctrl["coupling"])
        self.assertEqual(ctrl["relaxation"]["courant_number"], 5.0)

        # FMG initialization executes hybrid -> fmg in sequence
        backend = PyFluentBackend()
        backend._require_session = lambda: session
        init_res = backend.initialize("fmg")
        self.assertEqual(init_res, {"initialized": True, "method": "fmg"})
        self.assertEqual(init_calls, ["hybrid", "fmg"])

    def test_far_field_conservation_metrics_and_wall_cp_extraction(self) -> None:
        raw = _transonic_wing_spec(density_based=False, spalart=False)
        norm, _ = normalize_project(raw)
        # Single enclosing far-field has small negative OR positive net mass flux (zero ideal)
        fluxes = {
            "pressure_farfield": {"mass_flow_kg_s": -1.5e-4, "heat_rate_w": 0.2},
            "wing_top": {"heat_rate_w": 0.0},
            "wing_bottom": {"heat_rate_w": 0.0},
            "wing_edge": {"heat_rate_w": 0.0},
        }
        m = conservation_metrics(norm, fluxes)
        expected_ref = 1.0989 * 269.0 * 0.7532
        self.assertAlmostEqual(m["mass_balance_rel_err"], 1.5e-4 / expected_ref, places=10)
        self.assertLess(m["mass_balance_rel_err"], 1e-3)

        # Fallback without reference_values uses ideal-gas freestream rho_inf * U_inf * L^2
        norm_no_ref = copy.deepcopy(norm)
        norm_no_ref.pop("reference_values", None)
        m2 = conservation_metrics(norm_no_ref, fluxes)
        self.assertTrue(0.0 < m2["mass_balance_rel_err"] < 1e-3)

        # Wall Cp(x/c) extraction on synthetic 3D spanwise wing slice
        pts = np.array([
            [0.0, 0.0, 0.50], [0.5, 0.05, 0.50], [0.5, 0.05, 0.52], [0.0, 0.0, 0.52],
            [0.5, 0.05, 0.50], [1.0, 0.0, 0.50], [1.0, 0.0, 0.52], [0.5, 0.05, 0.52],
            [0.0, 0.0, 0.90], [0.5, 0.05, 0.90], [0.5, 0.05, 0.92], [0.0, 0.0, 0.92],
        ], dtype=float)
        faces = [np.array([0, 1, 2, 3]), np.array([4, 5, 6, 7]), np.array([8, 9, 10, 11])]
        owners = np.array([0, 1, 2], dtype=int)
        spans = {"wing_top": (slice(0, 3), False)}
        p_cell = np.array([-500.0, 200.0, -999.0], dtype=float)

        @contextlib.contextmanager
        def _fake_h5(_p, _m="r"):
            yield {"meshes/1": object(), "results/1/phase-1/cells": {"SV_P": object()}}

        with patch("omp_platform.post.aerodynamics.h5py.File", side_effect=_fake_h5), \
             patch("omp_platform.post.aerodynamics.face_topology", return_value=(pts, faces, spans, owners, np.array([-1, -1, -1]))), \
             patch("omp_platform.post.aerodynamics.zone_ranges", return_value=spans), \
             patch("omp_platform.post.aerodynamics.read_cell_field", return_value=p_cell):
            prof = extract_wall_cp_profile(
                "fake.cas.h5", "fake.dat.h5", ["wing_top"],
                p_inf_pa=0.0, q_inf_pa=1000.0, chord_axis=0, normal_axis=1,
                span_axis=2, span_target_m=0.51, span_tol_m=0.05,
            )
            geometric = extract_wall_cp_profile(
                "fake.cas.h5", "fake.dat.h5", ["wing_top"], q_inf_pa=1000.,
                span_axis=2, span_target_m=0.51, span_tol_m=0.05, chord_bounds_m=(0., 1.),
            )
            self.assertEqual(geometric["x_over_c"], [.25, .75])
            self.assertEqual(geometric["coordinate_basis"], "physical_chord")
            self.assertEqual(geometric["cp"], prof["cp"])
            with self.assertRaisesRegex(ValueError, "chord_bounds"):
                extract_wall_cp_profile("case", "data", ["wing_top"], q_inf_pa=1., chord_bounds_m=(.3, 1.))
        self.assertEqual(prof["coordinate_basis"], "sample_extent")
        self.assertEqual(prof["sample_count"], 2)  # 3rd face at z=0.91 excluded by span filter
        self.assertEqual(prof["cp"], [-0.5, 0.2])
        self.assertEqual(prof["x_over_c"], [0.0, 1.0])


if __name__ == "__main__":
    unittest.main()
