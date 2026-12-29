"""Consolidated CFD physics, numerics, CFF, GCI, transient, regional balance, and DoE regressions."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import importlib.util
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from omp_platform.convergence import FixedPointCoupler
from omp_platform.convergence.diagnostics import TrendWindow
from omp_platform.convergence.transient import TransientStatsWindow, check_cfl_budget
from omp_platform.meshing.h5_audit import audit_mesh_h5
from omp_platform.physics.scales import (
    classify_gci_sequence,
    compute_gci,
    evaluate_gci_iteration_pairs,
    operating_scales,
)
from omp_platform.post.cff_pair import _regional_fields
from omp_platform.post.cff_reader import (
    extract_wall_yplus_stats,
    read_cff_face_field_slices,
    reconstruct_cff_cell_centroids,
)
from omp_platform.post.contact import _parent_zone
from omp_platform.post.regional_balance import thermal_balance
from omp_platform.post.research_report import _check_structured, observation_dataset
from omp_platform.post.solve_evidence import audit_run_flux
from omp_platform.post.study_validation import _run_observation, three_mesh_gci
from omp_platform.recovery import RecoveryConfig, RecoveryStateMachine
from omp_platform.studies.experiments import Constraint, propose_next_batch
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.regional_spec import NamedExpression
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.spec_upgrade import upgrade_v2_to_v3
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from omp_platform.viz import check_image_content, check_text_bbox_collisions
from pyfluent_mcp_compat.backends.meshing import _set_mesh_check_verbosity
from pyfluent_mcp_compat.backends.monitored import _restore_fluent_early_stop, _suppress_fluent_early_stop
from pyfluent_mcp_compat.regional_qualification import thermal_scope
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_b5_stages import RecordingControl

_HAS_H5PY = importlib.util.find_spec("h5py") is not None


@dataclass(frozen=True)
class _DoeVar:
    minimum: float
    maximum: float
    field: str = "generic"


class _Mini1DFVMConductionSolver:
    """Zero-license 1D finite-volume steady conduction-source solver (-k d2T/dx2 = q) with SOR relaxation."""

    def __init__(self, n_cells: int, *, length_m: float = 1.0, k: float = 10.0, q: float = 1000.0, t_left: float = 300.0, t_right: float = 320.0) -> None:
        self.n = int(n_cells)
        self.L = float(length_m)
        self.dx = self.L / self.n
        self.k = float(k)
        self.q = float(q)
        self.t_left = float(t_left)
        self.t_right = float(t_right)
        self.T = np.full(self.n, 0.5 * (self.t_left + self.t_right), dtype=np.float64)
        self.iteration = 0

    def residual_l2(self) -> float:
        a = self.k / self.dx
        res = np.zeros(self.n, dtype=np.float64)
        for i in range(self.n):
            x_i = (i + 0.5) * self.dx
            q_i = self.q * float(np.sin(np.pi * x_i / self.L))
            a_w = 2.0 * a if i == 0 else a
            a_e = 2.0 * a if i == self.n - 1 else a
            t_w = self.t_left if i == 0 else self.T[i - 1]
            t_e = self.t_right if i == self.n - 1 else self.T[i + 1]
            rhs = a_w * t_w + a_e * t_e + q_i * self.dx
            res[i] = abs((a_w + a_e) * self.T[i] - rhs)
        scale = max(abs(self.q * self.L), 1.0)
        return float(np.sqrt(np.mean(res**2)) / scale)

    def step(self, omega: float, n_iter: int = 1) -> float:
        a = self.k / self.dx
        for _ in range(n_iter):
            for i in range(self.n):
                x_i = (i + 0.5) * self.dx
                q_i = self.q * float(np.sin(np.pi * x_i / self.L))
                a_w = 2.0 * a if i == 0 else a
                a_e = 2.0 * a if i == self.n - 1 else a
                t_w = self.t_left if i == 0 else self.T[i - 1]
                t_e = self.t_right if i == self.n - 1 else self.T[i + 1]
                t_gs = (a_w * t_w + a_e * t_e + q_i * self.dx) / (a_w + a_e)
                self.T[i] = (1.0 - omega) * self.T[i] + omega * t_gs
            self.iteration += 1
        return self.residual_l2()

    def left_wall_heat_flux_w_m2(self) -> float:
        return -self.k * (self.T[0] - self.t_left) / (0.5 * self.dx)


class _FakeSetting:
    def __init__(self, value: bool) -> None:
        self._value = value

    def get_state(self) -> bool:
        return self._value

    def set_state(self, value: bool) -> None:
        self._value = value


class _FakeEqNode:
    def __init__(self, check_conv: bool) -> None:
        self.check_convergence = _FakeSetting(check_conv)
        self.monitor = _FakeSetting(True)


def _natural_convection_base() -> dict:
    return {
        "schema_version": 3,
        "execution": "regional_setup",
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/cavity.msh.h5",
            "sha256": "c" * 64,
            "dimension": 2,
            "coord_unit": "m",
            "planar_depth": {"value": 1.0, "unit": "m", "origin": "test", "confirmed": True},
        },
        "physics": {
            "time_mode": "steady",
            "solver": "pressure-based",
            "turbulence": "laminar",
            "energy": True,
            "operating_pressure_pa": 101325.0,
            "gravity_m_s2": [0.0, -9.81],
        },
        "materials": {
            "air": {
                "kind": "fluid",
                "name": "boussinesq-air",
                "density_kg_m3": {
                    "model": "boussinesq",
                    "reference_density_kg_m3": 1.18,
                    "thermal_expansion_1_k": 0.0033,
                    "operating_temperature_k": 300.0,
                },
                "viscosity_pa_s": 1.85e-5,
                "specific_heat_j_kg_k": 1005.0,
                "thermal_conductivity_w_m_k": 0.026,
            }
        },
        "regions": {
            "cavity": {
                "kind": "fluid",
                "material": "air",
                "zone": "fluid-cavity",
                "porous": {
                    "viscous_resistance_1_m2": [1e6, 1e6],
                    "inertial_resistance_1_m": [10.0, 10.0],
                },
            }
        },
        "interfaces": {},
        "boundaries": {
            "hot": {"kind": "wall", "region": "cavity", "zone": "w-hot", "temperature_k": 320.0},
            "cold": {"kind": "wall", "region": "cavity", "zone": "w-cold", "temperature_k": 300.0},
        },
        "closed_sections": [
            {"name": "sx", "axis": 0, "origin_m": [0.5, 0.5]},
            {"name": "sy", "axis": 1, "origin_m": [0.5, 0.5]},
        ],
        "sources": {},
        "metrics": {},
        "characteristic_length": {"value": 0.1, "unit": "m", "origin": "test", "confirmed": True},
        "acceptance": {"closed_section_abs_tol_kg_s": 1e-6, "energy_balance_abs_tol_w": 1e-2},
        "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
        "confirmed": True,
        "origin": "physics-regression-test",
    }


def _base_regional_spec() -> dict:
    return {
        "schema_version": 3,
        "execution": "regional_solve",
        "source": {"dimension": 2, "integral_scale": 1.0, "reference_depth_m": 1.0},
        "physics": {"solver": "pressure-based", "turbulence": "laminar", "energy": True},
        "materials": {"air": {"kind": "fluid", "name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5}},
        "regions": {"r1": {"kind": "fluid", "material": "air"}, "r2": {"kind": "fluid", "material": "air"}},
        "region_bindings": {"r1": "z1", "r2": "z2"},
        "interfaces": {"mid": {"kind": "fluid-continuity", "region_a": "r1", "region_b": "r2"}},
        "interface_bindings": {"mid": {"connection": "conformal", "zone": "int-mid"}},
        "boundaries": {
            "inlet": {"kind": "velocity-inlet", "region": "r1"},
            "outlet": {"kind": "pressure-outlet", "region": "r2"},
        },
        "sources": {},
        "tolerances": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 1e-2},
        "solution": {"initialization": "hybrid", "stages": [{"iterations": 50}]},
    }


class CffMeshAndVizRegressions(unittest.TestCase):
    @unittest.skipUnless(_HAS_H5PY, "h5py not installed")
    def test_cff_centroids_orphan_cell_is_nan_and_bounds_checked(self) -> None:
        import h5py  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            cas = Path(tmp) / "orphan.cas.h5"
            with h5py.File(cas, "w") as hf:
                coords = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64)
                hf.create_dataset("meshes/1/nodes/coords/1", data=coords)
                hf.create_dataset("meshes/1/faces/c0/1", data=np.array([1, 1, 1, 1], dtype=np.int64))
                hf.create_dataset("meshes/1/faces/nodes/1/nnodes", data=np.array([2, 2, 2, 2], dtype=np.int64))
                hf.create_dataset("meshes/1/faces/nodes/1/nodes", data=np.array([1, 2, 2, 3, 3, 4, 4, 1], dtype=np.int64))

            centroids = reconstruct_cff_cell_centroids(cas, n_cells=2)
            self.assertEqual(centroids.shape, (2, 2))
            np.testing.assert_allclose(centroids[0], [0.5, 0.5])
            self.assertTrue(np.isnan(centroids[1]).all())

            bad_cas = Path(tmp) / "bad_c1.cas.h5"
            with h5py.File(bad_cas, "w") as hf:
                hf.create_dataset("meshes/1/nodes/coords/1", data=np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64))
                hf.create_dataset("meshes/1/faces/c0/1", data=np.array([1, 1], dtype=np.int64))
                c1_ds = hf.create_dataset("meshes/1/faces/c1/1", data=np.array([2, 2], dtype=np.int64))
                c1_ds.attrs["minId"] = 3
                hf.create_dataset("meshes/1/faces/nodes/1/nnodes", data=np.array([2, 2], dtype=np.int64))
                hf.create_dataset("meshes/1/faces/nodes/1/nodes", data=np.array([1, 2, 2, 3], dtype=np.int64))

            with self.assertRaises(ValueError):
                reconstruct_cff_cell_centroids(bad_cas)

    @unittest.skipUnless(_HAS_H5PY, "h5py not installed")
    def test_h5_audit_wall_yplus_face_slices_and_isothermal_fields(self) -> None:
        import h5py  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Non-finite coordinates fail closed
            mesh_path = root / "bad_coords.msh.h5"
            with h5py.File(mesh_path, "w") as hf:
                coords = np.array([[0.0, 0.0, 0.0], [1.0, float("nan"), 0.0], [2.0, 1.0, 0.5]], dtype=np.float64)
                hf.create_dataset("meshes/1/nodes/coords/1", data=coords)
            res = audit_mesh_h5(mesh_path, declared_unit="m")
            self.assertEqual(res["verdict"], Verdict.FAIL.value)
            self.assertEqual(res["non_finite_coord_count"], 1)
            self.assertIsNone(res["bbox_raw"])
            self.assertIn("PF-MESH-NONFINITE-COORDS", res["pitfalls"])

            # No matching wall zones returns overall=None
            cas, dat = root / "no_wall.cas.h5", root / "no_wall.dat.h5"
            with h5py.File(cas, "w") as f:
                topo = f.create_group("meshes/1/faces/zoneTopology")
                topo.create_dataset("name", data=np.array([b"inlet_a"]))
                topo.create_dataset("minId", data=np.array([1]))
                topo.create_dataset("maxId", data=np.array([5]))
                topo.create_dataset("zoneType", data=np.array([4]))
            with h5py.File(dat, "w") as f:
                gy = f.create_group("results/1/phase-1/faces/SV_WALL_YPLUS")
                dy = gy.create_dataset("1", data=np.array([0.5, 1.0, 2.0, 3.0, 4.0]))
                dy.attrs["minId"] = np.array([1])
            yp = extract_wall_yplus_stats(cas, dat)
            self.assertIsNone(yp["overall"])
            self.assertEqual(yp.get("reason"), "no_matching_wall_zones")

            # Face field slice reader leaves gaps as NaN, never 0
            sliced_dat = root / "sliced.dat.h5"
            with h5py.File(sliced_dat, "w") as hf:
                grp = hf.create_group("results/1/phase-1/faces/SV_HEAT_FLUX")
                d1 = grp.create_dataset("1", data=np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float64))
                d1.attrs["minId"], d1.attrs["maxId"] = 1, 4
                d2 = grp.create_dataset("2", data=np.array([10.0, 20.0, 30.0], dtype=np.float64))
                d2.attrs["minId"], d2.attrs["maxId"] = 7, 9
            sliced = read_cff_face_field_slices(sliced_dat, "SV_HEAT_FLUX", {"wall_a": slice(1, 3), "wall_b": slice(5, 8)})
            np.testing.assert_allclose(sliced["wall_a"], [2.0, 3.0])
            self.assertTrue(np.isnan(sliced["wall_b"][0]))
            np.testing.assert_allclose(sliced["wall_b"][1:], [10.0, 20.0])

            # Isothermal regional CFF does not require SV_T, thermal does
            iso_h5 = root / "iso.h5"
            with h5py.File(iso_h5, "w") as hf:
                mesh = hf.create_group("meshes/1")
                topo = mesh.create_group("cells/zoneTopology")
                topo.create_dataset("name", data=np.array([b"z1;z2"]))
                topo.create_dataset("minId", data=np.array([1, 4], dtype=np.int64))
                topo.create_dataset("maxId", data=np.array([3, 6], dtype=np.int64))
                cells = hf.create_group("results/1/phase-1/cells")
                for fname in ("SV_P", "SV_U", "SV_V"):
                    g = cells.create_group(fname)
                    ds = g.create_dataset("1", data=np.ones(6, dtype=np.float64))
                    ds.attrs["minId"], ds.attrs["maxId"] = 1, 6
                spec = _base_regional_spec()
                spec["physics"]["energy"] = False
                res_iso = _regional_fields(mesh, cells, spec, count=6, dimension=2)
                self.assertEqual(res_iso["fields"], ["SV_P", "SV_U", "SV_V"])
                self.assertNotIn("min_k", res_iso["regions"]["r1"])
                spec["physics"]["energy"] = True
                with self.assertRaisesRegex(ValueError, "missing_regional_temperature_field"):
                    _regional_fields(mesh, cells, spec, count=6, dimension=2)

    def test_parent_zone_rejects_empty_nci_array_cleanly(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid_nci_parent_layout"):
            _parent_zone(np.array([], dtype=np.int64), 0, [1], {1: ("wall-a", 4)})

    def test_viz_audit_nan_bboxes_and_float_rgb_scaling(self) -> None:
        img = np.zeros((16, 16, 3), dtype=np.float32)
        img[0, 0, 0] = np.nan
        self.assertEqual(check_image_content(img)["reason"], "non_finite_pixels")

        res_box = check_text_bbox_collisions([
            {"label": "nan_box", "x0": float("nan"), "y0": 0.0, "x1": 10.0, "y1": 10.0},
            {"label": "inverted", "x0": 20.0, "y0": 5.0, "x1": 10.0, "y1": 15.0},
        ])
        self.assertEqual(res_box["verdict"], "FAIL")
        self.assertEqual(res_box["invalid_count"], 2)

        x = np.linspace(0.0, 1.0, 64, dtype=np.float32)
        grad = np.stack([np.tile(x, (64, 1)), np.tile(x[::-1], (64, 1)), np.full((64, 64), 0.5, dtype=np.float32)], axis=-1)
        ok = check_image_content(grad)
        self.assertEqual(ok["verdict"], "EVIDENCE-COMPLETE", ok)
        self.assertTrue(ok["pixel_scale_normalized"])

        self.assertEqual(check_image_content(np.zeros((32, 32, 3), dtype=np.float32))["reason"], "all_black_image")
        dark_u8 = np.zeros((32, 32, 3), dtype=np.uint8)
        dark_u8[:16, :16, :] = 1
        bad_u8 = check_image_content(dark_u8)
        self.assertEqual(bad_u8["verdict"], "FAIL")
        self.assertFalse(bad_u8["pixel_scale_normalized"])


class PhysicsSpecsAndConvergenceRegressions(unittest.TestCase):
    def test_laminar_regime_flag_and_physics_check_thermal_params(self) -> None:
        lam = operating_scales(velocity_m_s=0.05, length_m=0.02, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
        self.assertEqual(lam["flow_regime"], "laminar")
        self.assertTrue(lam["turbulent_correlation_warning"])
        turb = operating_scales(velocity_m_s=5.0, length_m=0.2, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
        self.assertEqual(turb["flow_regime"], "turbulent")
        self.assertFalse(turb["turbulent_correlation_warning"])

        srv = OmpMcpServer(backend_mode="fake")
        res = srv.call_tool(
            "physics_check",
            {
                "velocity_m_s": 1.0,
                "length_m": 0.5,
                "density_kg_m3": 1.2,
                "viscosity_pa_s": 1.8e-5,
                "speed_of_sound_m_s": 340.0,
                "delta_density_kg_m3": 0.15,
                "gravity_m_s2": 9.81,
                "specific_heat_j_kg_k": 1005.0,
                "thermal_conductivity_w_m_k": 0.026,
            },
        )
        self.assertEqual(res["status"], "ok")
        self.assertIn("richardson", res["scales"])
        self.assertAlmostEqual(res["scales"]["prandtl"], 1.8e-5 * 1005.0 / 0.026, places=4)

    def test_upgrade_v2_to_v3_gravity_boussinesq_porous_and_expressions(self) -> None:
        v2 = {
            "schema_version": 2,
            "source": {"kind": "mesh", "rel_path": "inputs/geometry/duct.msh.h5", "sha256": "a" * 64, "dimension": 3, "coord_unit": "m"},
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
            "material": {"name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "zone": "in", "velocity_m_s": 1.0},
                "outlet": {"kind": "pressure-outlet", "zone": "out", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True}},
                "wall": {"kind": "wall", "zone": "wall"},
            },
            "acceptance": {"mass_balance_rel_tol": 1e-3},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
            "confirmed": True,
            "origin": "unit-test",
        }
        v3 = upgrade_v2_to_v3(v2, region_zone="fluid-core")
        self.assertEqual(v3["schema_version"], 3)
        self.assertEqual(v3["regions"]["fluid"]["zone"], "fluid-core")
        v3["physics"]["gravity_m_s2"] = [0.0, -9.81, 0.0]
        self.assertEqual(normalize_project(v3)[0]["physics"]["gravity_m_s2"], [0.0, -9.81, 0.0])
        bad_g = json.loads(json.dumps(v3))
        bad_g["physics"]["gravity_m_s2"] = [0.0, 0.0, 0.0]
        with self.assertRaisesRegex(ValueError, "gravity_m_s2"):
            normalize_project(bad_g)

        raw = _natural_convection_base()
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {"regional_setup": True}, registered_source="cavity.msh.h5")
        self.assertEqual(plan.ops[1].params["cells"]["fluid-cavity"]["porous"]["viscous_resistance_1_m2"], [1e6, 1e6])
        self.assertEqual(plan.ops[1].params["materials"]["air"]["density_kg_m3"]["model"], "boussinesq")
        no_grav = _natural_convection_base()
        no_grav["physics"]["gravity_m_s2"] = None
        with self.assertRaisesRegex(ValueError, "boussinesq requires energy and physics.gravity_m_s2"):
            normalize_project(no_grav)
        zero_p = _natural_convection_base()
        zero_p["regions"]["cavity"]["porous"] = {"viscous_resistance_1_m2": [0.0, 0.0], "inertial_resistance_1_m": [0.0, 0.0]}
        with self.assertRaisesRegex(ValueError, "positive viscous or inertial resistance"):
            normalize_project(zero_p)

        ok_expr = NamedExpression(definition="IF(Position.x > 0.002 [m], 1000 [W m^-3], 0 [W m^-3])")
        self.assertIn("Position.x", ok_expr.definition)
        for bad in ("1000; rm -rf /", "__import__('os').system('calc')", "(rp-var-define 'x 1)", "IF(Position.x > 0, 1, 0", "1000 [W m^-3", "1000 `whoami`"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                NamedExpression(definition=bad)

    def test_thermal_scope_separates_physics_and_named_expressions(self) -> None:
        base = _base_regional_spec()
        s_base = thermal_scope(base, "quad")
        self.assertEqual(s_base["contacts"], [[["fluid", "fluid"], ["conformal:continuity"]]])
        self.assertNotIn("property_laws", s_base)
        self.assertNotIn("named_expressions", s_base)

        rich = copy.deepcopy(base)
        rich["physics"]["gravity_m_s2"] = [0.0, -9.81]
        rich["materials"]["air"]["density_kg_m3"] = {"model": "boussinesq", "reference_density_kg_m3": 1.18, "thermal_expansion_1_k": 0.0033, "operating_temperature_k": 300.0}
        rich["materials"]["air"]["viscosity_pa_s"] = {"model": "piecewise-linear", "data": [[250.0, 1.5e-5], [400.0, 2.2e-5]]}
        rich["regions"]["r1"]["porous"] = {"viscous_resistance_1_m2": [1e6, 1e6], "inertial_resistance_1_m": [10.0, 10.0]}
        rich["named_expressions"] = {"q_box": {"definition": "100 [W m^-3]"}}
        s_rich = thermal_scope(rich, "quad")
        self.assertEqual(s_rich["property_laws"], ["boussinesq", "piecewise-linear"])
        self.assertTrue(s_rich["gravity"])
        self.assertEqual(s_rich["native_porous_regions"], 1)
        self.assertEqual(s_rich["named_expressions"], ["q_box"])

    def test_log_space_divergence_vector_recovery_fixed_point_and_fvm_surrogate(self) -> None:
        tw = TrendWindow({"window": 3, "min_span_iterations": 5, "stagnation_drop": 0.02})
        last = None
        for i, val in enumerate([2.0, 1.8, 8.0, 6.5, 25.0, 21.0, 90.0], start=1):
            last = tw.observe(i, {"energy": val}, {"t_max": 350.0})
        self.assertIn("divergence", last["signals"])
        self.assertGreater(last["evidence"]["divergence"]["residual:energy"]["log10_gain"], 1.0)

        sm = RecoveryStateMachine(RecoveryConfig(max_attempts=3, max_consecutive_worsening=1, worsening_factor=1.05))
        d1 = sm.evaluate(symptom="oscillation", current_residual=1e-2, equation_residuals={"momentum": 1e-2, "energy": 1e-4}, checkpoint_ref="ckpt-step-100", proposed_changes={"urf_momentum": 0.5})
        self.assertEqual(d1.action, "apply_single_variable_recovery")
        d2 = sm.evaluate(symptom="oscillation", current_residual=5e-3, equation_residuals={"momentum": 5e-3, "energy": 1e-3}, checkpoint_ref="ckpt-step-150", proposed_changes={"urf_momentum": 0.3})
        self.assertEqual(d2.action, "halt_residual_worsening")
        self.assertEqual(d2.details["rollback_checkpoint_ref"], "ckpt-step-100")
        self.assertEqual(RecoveryStateMachine.from_dict(sm.to_dict()).best_residuals, sm.best_residuals)

        coupler = FixedPointCoupler(rel_tol=1e-6, abs_tol=1e-7, max_iterations=25, relaxation=0.5, aitken=True, bounds=(0.0, 2.0))
        fp = coupler.solve(0.5, math.cos)
        self.assertTrue(fp["converged"])
        self.assertAlmostEqual(fp["final_value"], 0.7390851332, places=5)
        with self.assertRaisesRegex(ValueError, "nonfinite_fixed_point_value"):
            coupler.solve(0.5, lambda _: float("nan"))
        with self.assertRaisesRegex(ValueError, "fixed_point_out_of_bounds"):
            coupler.solve(0.5, lambda _: 5.0)

        # End-to-end FVM surrogate divergence -> recovery -> 3-mesh GCI
        solver = _Mini1DFVMConductionSolver(n_cells=12)
        ckpt_T = solver.T.copy()
        tw2 = TrendWindow({"window": 3, "min_span_iterations": 5, "stagnation_drop": 0.02})
        diag = None
        for step_idx in range(1, 20):
            r = solver.step(omega=2.25, n_iter=2)
            diag = tw2.observe(step_idx, {"energy": r / 1e-6}, {"q_wall": solver.left_wall_heat_flux_w_m2()})
            if "divergence" in diag["signals"]:
                break
        self.assertIn("divergence", diag["signals"])
        solver.T = ckpt_T.copy()
        self.assertLess(solver.step(omega=1.4, n_iter=300), 1e-8)

        mid_temps = []
        for n in (16, 32, 64):
            dx, k, m2, t_inf, m = 1.0 / n, 10.0, 40.0, 300.0, n - 1
            A = np.zeros((m, m), dtype=np.float64)
            b = np.full(m, m2 * t_inf, dtype=np.float64)
            inv_dx2 = k / (dx * dx)
            for i in range(m):
                A[i, i] = 2.0 * inv_dx2 + m2
                if i == 0:
                    b[i] += inv_dx2 * 380.0
                else:
                    A[i, i - 1] = -inv_dx2
                if i == m - 1:
                    b[i] += inv_dx2 * 320.0
                else:
                    A[i, i + 1] = -inv_dx2
            mid_temps.append(float(np.linalg.solve(A, b)[m // 2]))
        gci = compute_gci(mid_temps[0], mid_temps[1], mid_temps[2], 2.0, 2.0)
        self.assertEqual(gci["verdict"], "EVIDENCE-COMPLETE", gci)
        self.assertTrue(1.9 <= gci["apparent_order_p"] <= 2.0, gci)

    def test_transient_cfl_stationarity_and_doe_propose_next_batch(self) -> None:
        self.assertEqual(check_cfl_budget(dt_s=0.001, velocity_m_s=2.0, min_cell_size_m=0.005, max_cfl=1.0)["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(check_cfl_budget(dt_s=0.01, velocity_m_s=2.0, min_cell_size_m=0.005, max_cfl=1.0)["verdict"], "FAIL")

        win = TransientStatsWindow(burn_in_time_s=2.0, min_window_s=2.0, min_samples=10, mean_rel_tol=0.02)
        for i in range(41):
            t = i * 0.1
            win.observe(time_s=t, inner_converged=True, metrics={"drag_n": 100.0 + 50.0 * math.exp(-3.0 * t) + 2.0 * math.sin(2.0 * math.pi * t)})
        self.assertEqual(win.evaluate()["reason"], "statistically_stationary")
        win.observe(time_s=4.1, inner_converged=False, metrics={"drag_n": 100.0})
        self.assertEqual(win.evaluate()["reason"], "unconverged_inner_time_steps")

        variables = {"x": _DoeVar(0.0, 10.0), "y": _DoeVar(0.0, 10.0)}
        constraint = Constraint(coefficients={"x": 1.0, "y": 1.0}, upper=12.0)
        cold = propose_next_batch(variables=variables, observed=[], objective="loss", direction="min", batch_size=3, constraints=[constraint], seed=7)
        self.assertEqual(cold["strategy"], "maximin_space_filling")
        self.assertTrue(all(c["values"]["x"] + c["values"]["y"] <= 12.0 + 1e-9 for c in cold["candidates"]))
        obs = [{"values": {"x": float(x), "y": float(y)}, "metrics": {"loss": float((x - 3) ** 2 + (y - 4) ** 2)}} for x, y in ((1, 1), (1, 8), (8, 1), (5, 5), (2, 4), (4, 3), (6, 2))]
        warm = propose_next_batch(variables=variables, observed=obs, objective="loss", direction="min", batch_size=2, constraints=[constraint], exploration_weight=0.1, seed=11)
        self.assertEqual(warm["strategy"], "rbf_maximin_hybrid")
        top = warm["candidates"][0]["values"]
        self.assertLess(((top["x"] - 3.0) ** 2 + (top["y"] - 4.0) ** 2) ** 0.5, 2.5)


class RegionalBalanceGciAndReportRegressions(unittest.TestCase):
    def _mock_run_obs(self, *, sources, porous=None, cells=100, h_m=0.4, metric_field="pressure_pa",
                      metric=None, batches=None, derived=False, zone="inlet", zone_id=3, value=42.5):
        spec = {
            "physics": {"solver": "coupled", "energy": True, "turbulence": "laminar"},
            "materials": {"water": {"name": "water"}},
            "regions": {"fluid": {"kind": "fluid", "material": "water"}},
            "region_bindings": {"fluid": "fluid_zone"},
            "interfaces": {},
            "interface_bindings": {},
            "boundaries": {},
            "sources": sources,
            "porous": porous,
            "source": {"dimension": 2, "planar_depth_m": 1.0},
            "metrics": {"p_avg": metric or {"scope": "region", "role": "fluid", "field": metric_field, "reduction": "volume_average"}},
            "solution": {"stages": [{"monitor": {"window": 2}}]},
            "bindings": {"feed": {"zone": zone, "zone_id": zone_id}},
        }
        if derived:
            spec["engineering"] = {"derived": {"delta": {"expression": "p_avg * 2", "unit": "Pa"}}}
        check = {
            "verdict": MECHANICAL_MAX_VERDICT.value,
            "regional": {
                "regions": {"fluid": {"volume_m3": h_m ** 2 * cells, "min_k": 300.0, "max_k": 310.0, "volume_average_k": 305.0}},
                "source_power_w": {"fluid": 10.0},
                "observables": {"p_avg": value, "delta": 2 * value},
            },
        }
        receipt = {
            "pair": {"cell_count": cells},
            "cas_sha256": "1" * 64,
            "dat_sha256": "2" * 64,
            "stages": [{"batches": batches if batches is not None else [{"observables": {"p_avg": value, "delta": 2 * value}} for _ in range(2)]}],
        }
        source = {"tx_id": "tx-1", "receipt_sha256": "3" * 64}
        fake_store = MagicMock()
        fake_store.verify_spec_snapshot_integrity.return_value = {"ok": True, "spec": spec}
        fake_store.list_transactions.return_value = [{"tx_id": "tx-1", "preview_sha256": "4" * 64}]
        fake_store.get_run_meta.return_value = {"run_id": f"run-{cells}"}
        with tempfile.TemporaryDirectory() as tmp:
            with patch("omp_platform.post.study_validation.RunStore", return_value=fake_store), \
                 patch("omp_platform.post.study_validation.evidence_check", return_value=check), \
                 patch("omp_platform.post.study_validation.verified_solution", return_value=(receipt, source)):
                return _run_observation(Path(tmp), "delta" if derived else "p_avg")

    def test_regional_balance_ulp_high_temp_and_isothermal_mode(self) -> None:
        contract = {
            "regions": {"solid": {"kind": "solid", "volume_m3": 0.002}},
            "boundaries": {"outer": {"region": "solid", "kind": "wall"}},
            "bindings": {"outer": {"zone": "outer"}},
            "interfaces": {},
            "sources": {"heater": {"kind": "energy", "region": "solid", "power_density_w_m3": 500.0}},
            "metrics": {"q_total": {"scope": "region", "reduction": "integral", "role": "solid", "field": "source_power_w"}},
            "tolerances": {"energy_balance_abs_tol_w": 0.01, "energy_balance_rel_tol": 0.01, "energy_reference_w": 1.0},
        }
        sample = {
            "regions": {"solid": {"volume_m3": 0.002, "min_k": 300.0, "max_k": 310.0, "volume_average_k": 305.0}},
            "boundaries": {"outer": {"heat_rate_w": -1.0}},
            "interfaces": {},
            "metrics": {"q_total": 1.0 + 1e-13},
        }
        self.assertEqual(thermal_balance(contract, sample)["overall_verdict"], MECHANICAL_MAX_VERDICT.value)
        sample["metrics"]["q_total"] = 1.05
        with self.assertRaises(ValueError):
            thermal_balance(contract, sample)

        # High-T rounding slack vs real violation
        hot_c = {
            "regions": {"hot": {"kind": "solid", "material": "m"}},
            "region_bindings": {"hot": "hot_z"},
            "boundaries": {"wall": {"kind": "wall", "region": "hot"}},
            "bindings": {"wall": {"zone": "wall_z"}},
            "interfaces": {},
            "interface_bindings": {},
            "metrics": {"tmax": {"scope": "region", "field": "temperature_k", "reduction": "max"}},
            "sources": {},
            "tolerances": {"energy_balance_abs_tol_w": 1e-3},
            "dimension": 2,
        }
        hot_ok = {"regions": {"hot": {"volume_m3": 0.01, "min_k": 3000.0, "max_k": 3000.0, "volume_average_k": 3000.0 + 2e-8}}, "boundaries": {"wall_z": {"heat_rate_w": 0.0}}, "interfaces": {}, "metrics": {"tmax": 3000.0}}
        self.assertEqual(thermal_balance(hot_c, hot_ok)["overall_verdict"], "EVIDENCE-COMPLETE")
        with self.assertRaisesRegex(ValueError, "invalid_region_state:hot"):
            thermal_balance(hot_c, {**hot_ok, "regions": {"hot": {"volume_m3": 0.01, "min_k": 3000.0, "max_k": 3000.0, "volume_average_k": 3000.0 + 1e-4}}})

        # Isothermal regional balance + audit_run_flux without SV_T
        iso_c = {
            "regions": {"fluid": {"kind": "fluid", "material": "water"}},
            "region_bindings": {"fluid": "fluid_zone"},
            "boundaries": {"inlet": {"kind": "mass-flow-inlet", "region": "fluid"}, "outlet": {"kind": "pressure-outlet", "region": "fluid"}, "wall": {"kind": "wall", "region": "fluid"}},
            "bindings": {"inlet": {"zone": "inlet_z"}, "outlet": {"zone": "outlet_z"}, "wall": {"zone": "wall_z"}},
            "interfaces": {},
            "interface_bindings": {},
            "metrics": {"dp": {"scope": "boundary", "field": "pressure_pa", "reduction": "area_average"}},
            "sources": {},
            "tolerances": {"mass_balance_rel_tol": 1e-4},
            "dimension": 2,
        }
        iso_s = {"regions": {"fluid": {"volume_m3": 0.01}}, "boundaries": {"inlet_z": {"mass_flow_kg_s": 0.5}, "outlet_z": {"mass_flow_kg_s": -0.5}, "wall_z": {}}, "interfaces": {}, "metrics": {"dp": 125.0}}
        rep = thermal_balance(iso_c, iso_s, energy_enabled=False)
        self.assertEqual(rep["basis"], "isothermal_mass_balance")
        self.assertIsNone(rep["global_net_w"])
        pair = {"dimension": 2, "cell_count": 100, "fields": ["SV_P", "SV_U", "SV_V"], "regions": {"fluid": {"zone": "fluid_zone", "count": 100}}}
        with tempfile.TemporaryDirectory() as tmp:
            fs = MagicMock(run_dir=Path(tmp))
            with patch("omp_platform.post.solve_evidence.verified_solution", return_value=({"schema_version": 3, "pair": pair, "fluxes": iso_s, "methods": {}}, {"tx_id": "tx-iso", "receipt_sha256": "9" * 64})), \
                 patch("omp_platform.post.cff_pair.validate_pair", return_value=pair):
                flux_res = audit_run_flux(fs, {"execution": "regional_solve", "physics": {"solver": "coupled", "energy": False, "turbulence": "laminar"}, "source": {"dimension": 2, "planar_depth_m": 1.0}, **iso_c})
        self.assertEqual(flux_res["basis"], "isothermal_mass_balance")

    def test_research_report_structured_units_and_observation_dataset(self) -> None:
        self.assertEqual(len(_check_structured([{"metric": "metric.dt", "text": "Temperature rise is 500 K"}], {"entries": {"metric.dt": {"value": 5.0, "unit": "K", "source": "receipt"}}}, "md")), 1)
        ds = {"entries": {"metric.err": {"value": 0.0523, "unit": "1", "source": "receipt"}, "metric.flux": {"value": 1.2345e-4, "unit": "kg/s", "source": "receipt"}}}
        self.assertEqual(_check_structured([{"metric": "metric.err", "text": "Relative error is 5.23%"}], ds, "md"), [])
        self.assertEqual(_check_structured([{"metric": "metric.flux", "text": "Flux is 1.23e-04 kg/s"}], ds, "md"), [])
        self.assertEqual(len(_check_structured([{"metric": "metric.flux", "text": "Flux is 1.99e-04 kg/s"}], ds, "md")), 1)

        spec = {"metrics": {"vol": {"field": "volume_m3"}, "pwr": {"field": "source_power_w"}, "tint": {"field": "temperature_integral_k_m3"}, "dp": {"field": "pressure_pa"}}}
        check = {"verdict": MECHANICAL_MAX_VERDICT.value, "balance": {"regions": {"fluid": {"volume_m3": 0.02}}, "source_power_w": {}, "interfaces": {}, "observables": {"vol": 0.02, "pwr": 15.0, "tint": 6.0, "dp": 120.0}, "source": {"receipt_sha256": "a" * 64}}}
        with tempfile.TemporaryDirectory() as tmp:
            fs = MagicMock(run_dir=Path(tmp))
            fs.verify_spec_snapshot_integrity.return_value = {"ok": True, "spec": spec, "spec_sha256": "b" * 64, "snapshot_file_sha256": "c" * 64}
            fs.get_run_meta.return_value = {"run_id": "run-obs"}
            with patch("omp_platform.post.research_report.RunStore", return_value=fs), patch("omp_platform.post.research_report.evidence_check", return_value=check):
                out = observation_dataset(Path(tmp))
        self.assertEqual((out["entries"]["metric.vol"]["unit"], out["entries"]["metric.pwr"]["unit"], out["entries"]["metric.tint"]["unit"], out["entries"]["metric.dp"]["unit"]), ("m3", "W", "K m3", "Pa"))
        self.assertNotIn("region.fluid.min_k", out["entries"])

    def test_gci_signature_sequence_window_and_source_mismatches(self) -> None:
        self.assertEqual(classify_gci_sequence(12.0, 11.0, 10.75), "monotone")
        self.assertEqual(classify_gci_sequence(10.0, 11.0, 10.5), "oscillatory")
        self.assertEqual(classify_gci_sequence(10.0, 11.0, 9.0), "oscillatory_divergent")
        self.assertEqual(classify_gci_sequence(10.0, 11.0, 13.0), "divergent")
        self.assertEqual(classify_gci_sequence(10.0, 10.0, 10.0), "indeterminate")
        pairs = evaluate_gci_iteration_pairs([12.0, 11.0, 10.75], [0.01, 0.01, 0.01], 0.25, index_key="pair", allowed_key="allowed_change")
        self.assertTrue(len(pairs) == 2 and all(p["resolved"] for p in pairs))

        metric = dict(scope="boundary", role="feed", reference_role="exit", field="pressure_pa", reduction="area_average")
        for derived in (False, True):
            coarse = self._mock_run_obs(sources={}, derived=derived, metric=metric)
            fine = self._mock_run_obs(sources={}, derived=derived, metric=metric, cells=1600, h_m=0.1, zone_id=13)
            self.assertEqual(coarse["signature"], fine["signature"])
            for change in (dict(role="other"), dict(reference_role="another"), dict(scope="interface"), dict(reduction="mass_weighted_average"), dict(side="b"), dict(zone="renamed")):
                medium = self._mock_run_obs(sources={}, derived=derived, metric=metric if "zone" in change else metric | change, cells=400, h_m=0.2, zone=change.get("zone", "inlet"))
                with patch("omp_platform.post.study_validation._run_observation", side_effect=[coarse, medium, fine]):
                    with self.assertRaisesRegex(ValueError, "incompatible_physics_or_metric"):
                        three_mesh_gci(["r0", "r1", "r2"], "delta" if derived else "p_avg")

        rows = [self._mock_run_obs(sources={}, zone_id=zid, cells=c, h_m=h, value=v) for zid, c, h, v in ((3, 100, 0.4, 12.0), (5, 400, 0.2, 11.0), (13, 1600, 0.1, 10.75))]
        with patch("omp_platform.post.study_validation._run_observation", side_effect=rows):
            self.assertTrue(three_mesh_gci(["r0", "r1", "r2"], "p_avg")["meets_limit"])

        valid = dict(observables=dict(p_avg=42.5))
        for batches in ([], [valid], [valid, {}], [valid, dict(valid, window_reset=True)], [valid, dict(observables=dict(p_avg=True))], [valid, dict(observables=dict(p_avg=float("nan")))]):
            row = self._mock_run_obs(sources={}, batches=batches)
            self.assertFalse(row["iteration_ok"])
            with patch("omp_platform.post.study_validation._run_observation", side_effect=[dict(row, cells=c, h_m=h, value=v) for c, h, v in ((100, 0.4, 12.0), (400, 0.2, 11.0), (1600, 0.1, 10.75))]):
                self.assertEqual(three_mesh_gci(["r0", "r1", "r2"], "p_avg")["mode"], "sensitivity_only")

        obs = self._mock_run_obs(sources={"q": {"region": "fluid", "power_density_w_m3": 100.0}})
        self.assertEqual((obs["unit"], round(obs["value"], 1)), ("Pa", 42.5))
        for mismatch in (
            [self._mock_run_obs(sources={"q": {"power_density_w_m3": p}}, cells=c, h_m=h) for p, c, h in ((100.0, 100, 0.4), (150.0, 400, 0.2), (100.0, 1600, 0.1))],
            [self._mock_run_obs(sources={}, porous={"fluid": {"viscous": [v, v]}}, cells=c, h_m=h) for v, c, h in ((1e6, 100, 0.4), (2e6, 400, 0.2), (1e6, 1600, 0.1))],
        ):
            with patch("omp_platform.post.study_validation._run_observation", side_effect=mismatch):
                with self.assertRaisesRegex(ValueError, "incompatible_physics_or_metric_across_grids"):
                    three_mesh_gci(["r0", "r1", "r2"], "p_avg")


class MonitoredSuppressionAndMeshVerbosityRegressions(unittest.TestCase):
    def test_suppress_and_restore_fluent_early_stop_with_preflight_and_compensation(self) -> None:
        eqs = {"continuity": _FakeEqNode(True), "x-velocity": _FakeEqNode(True), "energy": _FakeEqNode(False)}
        session = MagicMock()
        session.settings.solution.monitor.residual.equations = eqs
        control = RecordingControl()
        suppressed = _suppress_fluent_early_stop(session, ["continuity", "x-velocity", "energy"], control)
        self.assertEqual(suppressed, ["continuity", "x-velocity"])
        self.assertFalse(eqs["continuity"].check_convergence.get_state())
        _restore_fluent_early_stop(session, suppressed, control.check_owner)
        self.assertTrue(eqs["continuity"].check_convergence.get_state())
        self.assertFalse(eqs["energy"].check_convergence.get_state())

        # Preflight rejects before any mutation
        eq2 = {"a": _FakeEqNode(True), "b": _FakeEqNode(True)}
        session.settings.solution.monitor.residual.equations = eq2
        with patch.object(eq2["a"].check_convergence, "set_state") as setter:
            with self.assertRaises(KeyError):
                _suppress_fluent_early_stop(session, ["a", "missing"], RecordingControl())
            eq2["b"].monitor.set_state(False)
            with self.assertRaisesRegex(ValueError, "unmonitored_equation"):
                _suppress_fluent_early_stop(session, eq2, RecordingControl())
            eq2["b"].monitor.set_state(True)
            for invalid in (None, 0, 1, "false"):
                eq2["b"].check_convergence.set_state(invalid)
                with self.assertRaisesRegex(ValueError, "unknown_residual_check"):
                    _suppress_fluent_early_stop(session, eq2, RecordingControl())
            setter.assert_not_called()

        # Partial write compensation + preserving first error
        eq3 = {"a": _FakeEqNode(True), "b": _FakeEqNode(True), "c": _FakeEqNode(False)}
        session.settings.solution.monitor.residual.equations = eq3
        b = eq3["b"].check_convergence
        update = b.set_state

        def interrupted(value):
            update(value)
            if value is False:
                raise RuntimeError("connection lost after mutation")

        for setter_fn, reason in [(interrupted, "connection lost"), (lambda value: None, "suppression_unverified")]:
            with patch.object(b, "set_state", side_effect=setter_fn):
                with self.assertRaisesRegex((RuntimeError, ValueError), reason):
                    _suppress_fluent_early_stop(session, eq3, RecordingControl())
            self.assertEqual([v.check_convergence.get_state() for v in eq3.values()], [True, True, False])

        eq4 = _FakeEqNode(True)
        session.settings.solution.monitor.residual.equations = {"a": eq4}
        with patch.object(eq4.check_convergence, "set_state", side_effect=[ValueError("license_lost"), RuntimeError("disconnected")]):
            with self.assertRaisesRegex(ValueError, "^license_lost$") as caught:
                _suppress_fluent_early_stop(session, ["a"], RecordingControl())
        self.assertEqual(str(caught.exception.__cause__), "native_residual_restore_failed")

        eq5 = {"a": _FakeEqNode(False), "b": _FakeEqNode(False)}
        session.settings.solution.monitor.residual.equations = eq5
        with patch.object(eq5["a"].check_convergence, "set_state", side_effect=KeyError("lost")):
            with self.assertRaisesRegex(RuntimeError, "restore_failed"):
                _restore_fluent_early_stop(session, ["a", "b"], RecordingControl().check_owner)
        self.assertIs(eq5["b"].check_convergence.get_state(), True)
        with patch.object(eq5["a"].check_convergence, "set_state", return_value=None):
            with self.assertRaisesRegex(ValueError, "restore_unverified"):
                _restore_fluent_early_stop(session, ["a", "b"], RecordingControl().check_owner)

    def test_set_mesh_check_verbosity_prefers_settings_api(self) -> None:
        class _VerbosityNode:
            def __init__(self) -> None:
                self.value = 0

            def set_state(self, val: int) -> None:
                self.value = val

        class _MeshSettings:
            def __init__(self) -> None:
                self.check_verbosity = _VerbosityNode()

        session = MagicMock()
        session.settings.mesh = _MeshSettings()
        _set_mesh_check_verbosity(session, 2)
        self.assertEqual(session.settings.mesh.check_verbosity.value, 2)
        session.tui.mesh.check_verbosity.assert_not_called()

        legacy = MagicMock()
        legacy.settings.mesh = object()
        _set_mesh_check_verbosity(legacy, 2)
        legacy.tui.mesh.check_verbosity.assert_called_once_with(2)


if __name__ == "__main__":
    unittest.main()
