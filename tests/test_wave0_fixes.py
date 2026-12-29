"""Regression tests for Wave 0 correctness fixes (W0-1 through W0-4)."""
from __future__ import annotations

import contextlib
import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from omp_platform.post.sections import check_closed_sections
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.monitoring import run_monitor
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.spec_upgrade import upgrade_v2_to_v3

REPO_ROOT = Path(__file__).resolve().parents[1]


def _minimal_v2_transient_spec(*, with_monitor: bool = False) -> dict:
    stage: dict = {
        "time_step_s": 0.005,
        "num_time_steps": 40,
        "max_iter_per_step": 15,
    }
    if not with_monitor:
        stage["monitor"] = None
    else:
        stage["monitor"] = {
            "batch_iterations": 10,
            "window": 3,
            "residual_limits": {"continuity": 1e-3},
        }
    return {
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
            "turbulence": "laminar",
            "energy": False,
            "operating_pressure_pa": 101325.0,
        },
        "materials": {"air": {"name": "air", "density_kg_m3": 1.225, "viscosity_pa_s": 1.7894e-5}},
        "regions": {"fluid": "air"},
        "boundaries": {
            "inlet": {"kind": "velocity-inlet", "zone": "inlet", "velocity_m_s": 1.0},
            "outlet": {
                "kind": "pressure-outlet",
                "zone": "outlet",
                "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True},
            },
            "wall": {"kind": "wall", "zone": "wall"},
        },
        "characteristic_length": {"value": 0.1, "unit": "m", "origin": "test", "confirmed": True},
        "solution": {
            "initialization": "hybrid",
            "coupling": "SIMPLE",
            "stages": [stage],
        },
        "acceptance": {"mass_balance_rel_tol": 1e-3},
        "resources": {"max_cores": 2, "max_ram_gb": 4.0},
        "confirmed": True,
        "origin": "wave0-test",
    }


def _minimal_v3_closed_cavity_spec(*, include_rel_tol: bool = True) -> dict:
    acceptance: dict = {
        "closed_section_abs_tol_kg_s": 1e-6,
        "energy_balance_rel_tol": 1e-2,
        "energy_balance_abs_tol_w": 1e-3,
    }
    if include_rel_tol:
        acceptance["closed_section_rel_tol"] = 1e-2
    return {
        "schema_version": 3,
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/geometry/cavity.msh",
            "sha256": "b" * 64,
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
        },
        "materials": {
            "air": {
                "kind": "fluid",
                "name": "air",
                "density_kg_m3": 1.2,
                "viscosity_pa_s": 1.8e-5,
                "specific_heat_j_kg_k": 1006.0,
                "thermal_conductivity_w_m_k": 0.025,
            }
        },
        "regions": {"cavity": {"kind": "fluid", "material": "air", "zone": "fluid"}},
        "interfaces": {},
        "boundaries": {
            "top": {"kind": "wall", "region": "cavity", "zone": "top", "wall_velocity_m_s": [1.0, 0.0], "temperature_k": 310.0},
            "bottom": {"kind": "wall", "region": "cavity", "zone": "bottom", "temperature_k": 300.0},
        },
        "sources": {},
        "metrics": {
            "bulk_t": {
                "scope": "region",
                "role": "cavity",
                "field": "temperature_k",
                "reduction": "volume_average",
                "absolute_tol": 1e-3,
                "relative_tol": 1e-4,
            }
        },
        "closed_sections": [
            {"name": "mid_x", "axis": 0, "origin_m": [0.5, 0.5]},
            {"name": "mid_y", "axis": 1, "origin_m": [0.5, 0.5]},
        ],
        "characteristic_length": {"value": 1.0, "unit": "m", "origin": "test", "confirmed": True},
        "execution": "regional_solve",
        "solution": {
            "initialization": "hybrid",
            "coupling": "SIMPLE",
            "stages": [
                {
                    "iterations": 50,
                    "monitor": {
                        "batch_iterations": 10,
                        "window": 3,
                        "residual_limits": {
                            "continuity": 1e-3,
                            "x-velocity": 1e-3,
                            "y-velocity": 1e-3,
                            "energy": 1e-6,
                        },
                    },
                }
            ],
        },
        "acceptance": acceptance,
        "resources": {"max_cores": 2, "max_ram_gb": 4.0},
        "confirmed": True,
        "origin": "wave0-test",
    }


class TestWave0Fixes(unittest.TestCase):
    # --- W0-1: Transient stage rejected by steady monitored batch runner ---
    def test_w0_1_transient_with_monitor_rejected_at_normalize(self) -> None:
        spec_with_mon = _minimal_v2_transient_spec(with_monitor=True)
        with self.assertRaisesRegex(ValueError, "transient_steady_monitor_unsupported"):
            normalize_project(spec_with_mon)

        # Transient with monitor=None remains valid
        spec_no_mon = _minimal_v2_transient_spec(with_monitor=False)
        norm, _ = normalize_project(spec_no_mon)
        self.assertEqual(norm["physics"]["time_mode"], "transient")
        self.assertIsNone(norm["solution"]["stages"][0].get("monitor"))

    def test_w0_1_monitored_batches_rejects_transient_before_run_stage(self) -> None:
        called = False

        def _fake_run_stage(*_args, **_kwargs):
            nonlocal called
            called = True

        spec, _ = normalize_project(_minimal_v2_transient_spec())
        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source="mesh")
        with self.assertRaisesRegex(ValueError, "transient_steady_monitor_unsupported"):
            run_monitor(plan, None, None, None, 0, {}, {}, [], SimpleNamespace(iterate=_fake_run_stage))
        self.assertFalse(called)

    # --- W0-2: Steady RegionalStage forbids transient time-step fields ---
    def test_w0_2_regional_stage_forbids_transient_fields(self) -> None:
        spec = _minimal_v3_closed_cavity_spec(include_rel_tol=True)
        # Valid steady regional spec normalizes cleanly
        norm, _ = normalize_project(spec)
        self.assertEqual(norm["physics"]["time_mode"], "steady")
        self.assertAlmostEqual(norm["tolerances"]["closed_section_rel_tol"], 1e-2)

        # Adding transient fields to RegionalStage must fail closed
        bad = copy.deepcopy(spec)
        bad["solution"]["stages"] = [
            {"time_step_s": 0.01, "num_time_steps": 10, "max_iter_per_step": 10, "monitor": None}
        ]
        with self.assertRaisesRegex(ValueError, "regional steady stage forbids transient time-step fields"):
            normalize_project(bad)

    # --- W0-3: upgrade_v2_to_v3 canonical `materials` dict & fail-closed checks ---
    def test_w0_3_upgrade_v2_canonical_materials_and_fail_closed(self) -> None:
        v2 = {
            "schema_version": 2,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/pipe.msh.h5",
                "sha256": "c" * 64,
                "dimension": 3,
                "coord_unit": "m",
            },
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
            "materials": {"water": {"name": "water-liquid", "density_kg_m3": 998.2, "viscosity_pa_s": 0.001003}},
            "regions": {"fluid-pipe": "water"},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "zone": "in", "velocity_m_s": 0.5},
                "outlet": {
                    "kind": "pressure-outlet",
                    "zone": "out",
                    "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True},
                },
                "wall": {"kind": "wall", "zone": "wall"},
            },
            "characteristic_length": {"value": 0.08, "unit": "m", "origin": "pipe-d", "confirmed": True},
            "acceptance": {"mass_balance_rel_tol": 1e-3},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "wave0-test",
        }
        v3 = upgrade_v2_to_v3(v2)
        self.assertEqual(v3["schema_version"], 3)
        self.assertEqual(v3["regions"]["fluid"]["zone"], "fluid-pipe")
        self.assertEqual(v3["regions"]["fluid"]["material"], "water")
        self.assertAlmostEqual(v3["characteristic_length"]["value"], 0.08)

        # Must fail closed instead of silently dropping genuinely unsupported v2-only fields
        for mutate, expected in [
            (lambda d: d["source"].update({"scale_factor": 0.001}), "source_scale_factor"),
            (lambda d: d.update({"mesh": {"kind": "fluent-meshing"}}), "inline_mesh_recipe"),
            (lambda d: d["regions"].update({"second-zone": "water"}), "multiple_regions"),
        ]:
            bad = copy.deepcopy(v2)
            mutate(bad)
            with self.assertRaisesRegex(ValueError, f"v2_upgrade_unsupported:{expected}"):
                upgrade_v2_to_v3(bad)

        # Unified orthogonal physics (enhanced_wall + hydraulic_diameter_m) now upgrade losslessly to v3
        v2_turb = copy.deepcopy(v2)
        v2_turb["physics"].update({"turbulence": "k-epsilon-realizable", "enhanced_wall": True})
        v2_turb["boundaries"]["inlet"].update({"turbulence_intensity": 0.05, "hydraulic_diameter_m": 0.05})
        v2_turb["boundaries"]["outlet"].update({"turbulence_intensity": 0.05, "hydraulic_diameter_m": 0.05})
        v3_turb = upgrade_v2_to_v3(v2_turb)
        self.assertTrue(v3_turb["physics"]["enhanced_wall"])
        self.assertAlmostEqual(v3_turb["boundaries"]["inlet"]["hydraulic_diameter_m"], 0.05)

        # Official v2 demo specs must never crash with KeyError('material');
        # they use v2-specific features and must raise explicit v2_upgrade_unsupported errors.
        demo_root = REPO_ROOT / "demo" / "basic-flow-heat-mixing"
        v2_demos = [
            "01-mixing-elbow",
            "03-parametric-static-mixer",
            "04-species-combustion",
            "06-exhaust-system-ftm",
        ]
        for slug in v2_demos:
            spec_path = demo_root / slug / "legacy_spec.json"
            if not spec_path.exists():
                continue
            raw = json.loads(spec_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema_version"], 2)
            with self.assertRaisesRegex(ValueError, "v2_upgrade_unsupported:"):
                upgrade_v2_to_v3(raw)

    # --- W0-4: Closed-section dimensionless rel_tol vs absolute kg/s tol ---
    def test_w0_4_closed_section_rel_tol_and_abs_tol_separation(self) -> None:
        # Reject closed_section_rel_tol on open loops
        open_v3 = {
            "schema_version": 3,
            "source": {"kind": "mesh", "rel_path": "inputs/geometry/open.msh", "sha256": "d" * 64, "dimension": 3, "coord_unit": "m"},
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
            "materials": {"air": {"kind": "fluid", "name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5}},
            "regions": {"fluid": {"kind": "fluid", "material": "air", "zone": "fluid"}},
            "interfaces": {},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "region": "fluid", "zone": "in", "velocity_m_s": 1.0},
                "outlet": {"kind": "pressure-outlet", "region": "fluid", "zone": "out", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True}},
                "wall": {"kind": "wall", "region": "fluid", "zone": "wall"},
            },
            "sources": {},
            "metrics": {},
            "characteristic_length": {"value": 1.0, "unit": "m", "origin": "test", "confirmed": True},
            "acceptance": {"mass_balance_rel_tol": 1e-3, "closed_section_rel_tol": 1e-2},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "wave0-test",
        }
        with self.assertRaisesRegex(ValueError, "closed_section tolerances require a closed fluid loop"):
            normalize_project(open_v3)

        # Build a synthetic 2D two-face interior cut at x=0.5:
        # face 0: forward flux = +1.0 kg/s, face 1: reverse flux = -0.999 kg/s
        # => throughflow = 1.0 kg/s, abs_error_kg_s = 1e-3 kg/s, rel_error = 1e-3 (dimensionless)
        # face 2: outer boundary wall flux = outer_flux kg/s
        points = np.array([
            [0.5, 0.0], [0.5, 0.5], [0.5, 1.0],
            [0.0, 0.0], [0.0, 1.0],
        ], dtype=float)
        faces = [np.array([0, 1]), np.array([1, 2]), np.array([3, 4])]
        owners = np.array([0, 2, 0], dtype=int)
        others = np.array([1, 3, -1], dtype=int)
        centers = np.array([
            [0.25, 0.25, 0.0],
            [0.75, 0.25, 0.0],
            [0.25, 0.75, 0.0],
            [0.75, 0.75, 0.0],
        ], dtype=float)
        fake_grid = SimpleNamespace(cell_centers=lambda: SimpleNamespace(points=centers))
        fake_zones = {"interior": (slice(0, 2), True), "outer_wall": (slice(2, 3), False)}

        @contextlib.contextmanager
        def _fake_h5(_path, _mode="r"):
            yield {"meshes/1": object()}

        def _run_check(spec_tol: dict, outer_flux: float = 0.0):
            spec = {
                "source": {"dimension": 2},
                "closed_sections": [{"name": "mid_x", "axis": 0, "origin_m": [0.5, 0.5]}],
                "tolerances": spec_tol,
            }
            flux_vals = np.array([1.0, -0.999, outer_flux], dtype=float)
            with patch("omp_platform.post.sections.h5py.File", side_effect=_fake_h5), \
                 patch("omp_platform.post.sections.face_topology", return_value=(points, faces, fake_zones, owners, others)), \
                 patch("omp_platform.post.sections.read_cff_face_field_merged", return_value={"values": flux_vals}), \
                 patch("omp_platform.post.sections.cell_grid", return_value=fake_grid), \
                 patch("omp_platform.post.sections.zone_ranges", return_value=fake_zones):
                return check_closed_sections("fake.cas.h5", "fake.dat.h5", spec)

        # Case 1: Frozen rel_tol=1e-2, tight abs_tol=1e-6 -> rel_error=1e-3 <= 1e-2 PASSES (outer=0 <= 1e-6)
        res = _run_check({"closed_section_abs_tol_kg_s": 1e-6, "closed_section_rel_tol": 1e-2}, outer_flux=0.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["tolerance_source"], "frozen_spec")
        self.assertAlmostEqual(res["sections"][0]["error"], 1e-3, places=6)
        self.assertAlmostEqual(res["sections"][0]["abs_error_kg_s"], 1e-3, places=6)
        self.assertEqual(res["sections"][0]["rel_tolerance"], 1e-2)
        self.assertEqual(res["sections"][0]["abs_tolerance_kg_s"], 1e-6)

        # Case 2: Frozen rel_tol=5e-4 -> rel_error=1e-3 > 5e-4 FAILS
        with self.assertRaisesRegex(ValueError, "closed_section_imbalance"):
            _run_check({"closed_section_abs_tol_kg_s": 1e-2, "closed_section_rel_tol": 5e-4}, outer_flux=0.0)

        # Case 3: Legacy snapshot (abs_tol_kg_s only, no rel_tol) compares kg/s vs kg/s
        res_legacy = _run_check({"closed_section_abs_tol_kg_s": 2e-3}, outer_flux=0.0)
        self.assertTrue(res_legacy["ok"])
        self.assertEqual(res_legacy["tolerance_source"], "legacy_abs_kg_s_only")
        with self.assertRaisesRegex(ValueError, "closed_section_imbalance"):
            _run_check({"closed_section_abs_tol_kg_s": 5e-4}, outer_flux=0.0)

        # Case 4: Outer boundary flux exceeding abs_tol_kg_s FAILS even if section rel_error passes
        with self.assertRaisesRegex(ValueError, "closed_section_imbalance"):
            _run_check({"closed_section_abs_tol_kg_s": 1e-6, "closed_section_rel_tol": 1e-2}, outer_flux=1e-4)


if __name__ == "__main__":
    unittest.main()
