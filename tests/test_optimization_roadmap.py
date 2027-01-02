"""Regression tests for P0-P2 optimization roadmap items."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omp_platform.post.solve_evidence import conservation_metrics
from omp_platform.viz.renderer import render_exploratory_figure_contract
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.profile import (
    SUPPORTED_FLUENT_PROFILES,
    generate_profile,
    resolve_fluent_profile,
    verify_profile,
)


class OptimizationRoadmapTests(unittest.TestCase):
    def test_pyfluent_backend_connect_isolates_process_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "run-1"
            work_dir.mkdir()
            observed_cwds: list[Path] = []
            original_cwd = Path.cwd().resolve()

            def _fake_launcher(**kwargs):
                observed_cwds.append(Path.cwd().resolve())
                return mock.MagicMock()

            backend = PyFluentBackend(dimension=3, work_dir=work_dir, launcher=_fake_launcher)
            backend.connect()
            self.assertEqual(len(observed_cwds), 1)
            self.assertEqual(observed_cwds[0], (work_dir / "_fluent_cwd").resolve())
            self.assertEqual(Path.cwd().resolve(), original_cwd)

    def test_profile_drift_reports_categories_and_remediation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "expected-tools.json"
            tools.write_text('{"tools": ["a"]}\n', encoding="utf-8")
            gen = generate_profile(root, expected_tools_path=tools, build_id="10192")
            tools.write_text('{"tools": ["a", "b"]}\n', encoding="utf-8")
            res = verify_profile(gen["lock_path"], expected_tools_path=tools)
            self.assertEqual(res["reason"], "profile_hash_drift")
            self.assertEqual(res["drift_categories"], ["tool_surface_contract"])
            self.assertIn("omp-fluent profile generate", res["remediation"])

    def test_exploratory_figure_contract_isolated_from_delivery_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-exp"
            run_dir.mkdir()
            res = render_exploratory_figure_contract(
                run_dir,
                figure_id="explore-velocity",
                template="contour_2d",
                backend="auto",
                preset="thesis-cn",
            )
            self.assertTrue(res["exploratory"])
            self.assertFalse(res["delivery_eligible"])
            self.assertTrue(Path(res["recipe_path"]).is_file())
            self.assertIn("exploratory_figures", res["recipe_path"])
            self.assertFalse((run_dir / "result" / "figures" / "figure_manifest.json").exists())

    def test_multi_version_fluent_profile_registry(self) -> None:
        self.assertIn(("24.2.0", 0), SUPPORTED_FLUENT_PROFILES)
        self.assertNotIn(("25.1.0", 0), SUPPORTED_FLUENT_PROFILES)
        sp0 = resolve_fluent_profile("24.2.0", 0)
        self.assertEqual(sp0.official_support, "unsupported-below-sp05")
        sp5 = resolve_fluent_profile("24.2.0", 5)
        self.assertEqual(sp5.official_support, "supported")
        self.assertEqual(sp5.env_var, "AWP_ROOT242")
        with self.assertRaisesRegex(ValueError, "unsupported_fluent_version"):
            resolve_fluent_profile("23.1.0", 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "expected-tools.json"
            tools.write_text('{"tools": ["a"]}\n', encoding="utf-8")
            gen = generate_profile(root, expected_tools_path=tools, build_id="test", product_version="24.2.0", service_pack=5)
            self.assertEqual(gen["profile"]["profile_id"], "fluent-242-sp05-host")
            self.assertEqual(gen["profile"]["compatibility"]["official_support"], "supported")
            res = verify_profile(gen["lock_path"], expected_tools_path=tools)
            self.assertEqual(res["verdict"], "EVIDENCE-COMPLETE")
            self.assertEqual(res["product_version"], "24.2.0")
            self.assertEqual(res["service_pack"], 5)

    def test_thermal_balance_fluid_continuity_closure(self) -> None:
        from omp_platform.ir import compile_case_graph
        from tests._demo_fixtures import planar_isothermal
        graph = compile_case_graph(planar_isothermal())["spec"]
        flux = {"cold-inlet": dict(mass_flow_kg_s=1.), "outlet": dict(mass_flow_kg_s=-1.)}
        self.assertEqual(conservation_metrics(graph, flux)["mass_balance_rel_err"], 0.)
        flux["outlet"]["mass_flow_kg_s"] = -.5
        self.assertEqual(conservation_metrics(graph, flux)["mass_balance_rel_err"], .5)


from dataclasses import dataclass
import importlib.util
import math
from unittest.mock import MagicMock, patch
import numpy as np
from omp_platform.convergence import FixedPointCoupler
from omp_platform.convergence.diagnostics import TrendWindow
from omp_platform.convergence.transient import TransientStatsWindow, check_cfl_budget
from omp_platform.meshing.h5_audit import audit_mesh_h5
from omp_platform.physics.scales import classify_gci_sequence, compute_gci, evaluate_gci_iteration_pairs
from omp_platform.post.cff_pair import _regional_fields
from omp_platform.post.cff_reader import extract_wall_yplus_stats, read_cff_face_field_slices, reconstruct_cff_cell_centroids
from omp_platform.post.contact import _parent_zone
from omp_platform.post.research_report import _check_structured, observation_dataset
from omp_platform.post.study_validation import _run_observation, three_mesh_gci
from omp_platform.recovery import RecoveryConfig, RecoveryStateMachine
from omp_platform.studies.experiments import Constraint, propose_next_batch
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from omp_platform.viz import check_image_content, check_text_bbox_collisions
from pyfluent_mcp_compat.backends.meshing import _set_mesh_check_verbosity
from pyfluent_mcp_compat.backends.monitored import _restore_fluent_early_stop, _suppress_fluent_early_stop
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
        target = dict(metric or {"scope": "region", "role": "fluid", "reduction": "volume-average"})
        target.pop("field", None)
        observation = dict(target=target, field=dict(kind="standard", name="pressure"))
        spec = dict(schema_version=4, physics=dict(turbulence="laminar", thermal=dict(enabled=True)),
                    materials={"water": {"kind": "fluid"}},
                    topology=dict(regions={"fluid": dict(kind="fluid", material="water", zone="fluid_zone",
                                                         porous=porous)}, interfaces={}),
                    expanded_boundaries={"feed": dict(zone=zone, kind="velocity-inlet")},
                    sources=sources, source=dict(dimension=2, planar_depth_m=1.),
                    observations={"p_avg": observation}, execution={"stages": [{"monitor": {"window": 2}}]})
        if derived:
            spec["observations"]["delta"] = dict(observation, reference_target=dict(kind="boundary", role="exit"))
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
            "stages": [{"batches": batches if batches is not None else [{"observables": {"measurement:p_avg": value, "measurement:delta": 2 * value}} for _ in range(2)]}],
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

        valid = dict(observables={"measurement:p_avg":42.5})
        for batches in ([], [valid], [valid, {}], [valid, dict(valid, window_reset=True)], [valid, dict(observables={"measurement:p_avg":True})], [valid, dict(observables={"measurement:p_avg":float("nan")})]):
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


from types import SimpleNamespace
from tests._demo_fixtures import prepare_synthetic_project as prepare_case_project
from omp_platform.jobs.supervision import check_budget, estimate_admission_ram_gb, host_budget_advisory
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, RunStoreError


class TestP0P2Refactors(unittest.TestCase):
    def test_layered_memory_admission_and_host_budget_advisory(self) -> None:
        limits = {"max_cores": 2, "max_ram_gb": 8.0, "min_free_disk_gb": 0.0, "max_wall_seconds": 600}
        floor = estimate_admission_ram_gb(limits, cell_count=255_000)
        self.assertIsNotNone(floor)
        self.assertAlmostEqual(floor, 2.206, places=2)

        with tempfile.TemporaryDirectory() as tmp:
            # 3.37 GB available on 16 GB host should admit an 8 GB capped 2-core 255k case
            with mock.patch("psutil.virtual_memory", return_value=mock.MagicMock(available=int(3.37 * 1e9))), mock.patch(
                "omp_platform.jobs.supervision.reserved_workstation_resources", return_value={"reserved_ram_gb": 0.0, "reserved_cores": 0.0}
            ):
                advisory = host_budget_advisory(tmp, limits, cell_count=255_000)
                self.assertTrue(advisory["would_pass_admission"])
                check_budget(tmp, limits, 0, admission=True, cell_count=255_000)

            # 1.8 GB available is below the 2.206 GB startup floor -> must still block
            with mock.patch("psutil.virtual_memory", return_value=mock.MagicMock(available=int(1.8 * 1e9))), mock.patch(
                "omp_platform.jobs.supervision.reserved_workstation_resources", return_value={"reserved_ram_gb": 0.0, "reserved_cores": 0.0}
            ):
                advisory_low = host_budget_advisory(tmp, limits, cell_count=255_000)
                self.assertFalse(advisory_low["would_pass_admission"])
                with self.assertRaisesRegex(RunStoreError, "insufficient_available_memory"):
                    check_budget(tmp, limits, 0, admission=True, cell_count=255_000)

    @unittest.skipUnless(
        all(importlib.util.find_spec(mod) is not None for mod in ("matplotlib", "pymupdf", "PIL")),
        "requires optional figures dependencies (matplotlib, pymupdf, pillow)",
    )
    def test_convergence_dashboard_end_to_end_print_and_pixel_qc(self) -> None:
        from omp_platform.viz.solve_figures import legacy_plan
        from omp_platform.viz.execute import execute

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_case_project(root, "02-conjugate-heat-transfer")
            run = init_project_run(proj, decision="test convergence dashboard print QC")
            store = RunStore(run["run_dir"])
            spec = store.verify_spec_snapshot_integrity()["spec"]
            fake_audit = {
                "overall_verdict": "EVIDENCE-COMPLETE",
                "matrix": [
                    {"metric": "mass:fluid_fin", "observed": 1.2e-11, "tolerance": 1e-3, "basis": "incoming_mass", "verdict": "EVIDENCE-COMPLETE"},
                    {"metric": "interface:tube_to_fin:relative", "observed": 7.4e-14, "tolerance": 1e-2, "basis": "frozen_reference_w", "verdict": "EVIDENCE-COMPLETE"},
                    {"metric": "global:relative", "observed": 4.0e-10, "tolerance": 1e-2, "basis": "frozen_reference_w", "verdict": "EVIDENCE-COMPLETE"},
                ],
                "regions": {
                    "fluid_fin": {"volume_average_k": 294.0},
                    "solid_fin": {"volume_average_k": 352.18},
                    "solid_tube": {"volume_average_k": 352.20},
                },
                "observables": {"fin_heat_duty": 0.3975},
            }
            fake_obs = {
                "stages": [
                    {
                        "last": {
                            "iter": 100,
                            "values": {
                                "continuity": 1.1e-6,
                                "x-velocity": 1.8e-10,
                                "y-velocity": 1.0e-10,
                                "z-velocity": 1.3e-10,
                                "energy": 3.1e-14,
                            },
                        }
                    }
                ]
            }
            receipt = {"cas_sha256": "a" * 64, "dat_sha256": "b" * 64}
            # Layout samples must not become evidence of the frozen simulation.
            layout = RunStore(root / "layout-sample")
            layout.init_run(decision="diagnostic print and pixel checks")
            with mock.patch("omp_platform.viz.solve_figures.audit_run_flux", return_value=fake_audit), mock.patch(
                "omp_platform.viz.solve_figures.terminal_observation", return_value=fake_obs
            ):
                plan, inputs, style, job, metadata = legacy_plan(
                    layout, spec, receipt, {"macro": "convergence_dashboard"}, {"preset": "thesis-cn"}, None
                )
                self.assertEqual([v for _, v in metadata["panel_rows"][1]], [294., 352.18, 352.20])
                self.assertAlmostEqual(metadata["panel_rows"][2][0][1], 1.2e-8)
                out = execute(plan, layout.run_dir, "convergence_dashboard",
                              inputs=inputs, publication=style, document=job)
            self.assertFalse(out["delivery_eligible"])
            self.assertTrue(out.get("image_rendered"), out)
            self.assertEqual(out.get("verdict"), "EVIDENCE-COMPLETE")
            self.assertTrue(Path(out["image_path"]).is_file())
            self.assertTrue(Path(out["image_path"]).is_relative_to(layout.run_dir))
            self.assertFalse(store.list_artifacts())


if __name__ == "__main__":
    unittest.main()
