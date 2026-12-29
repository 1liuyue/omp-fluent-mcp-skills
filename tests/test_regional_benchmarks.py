"""Multi-region closed-shell mesh, thermal scope, reference balance and batch approval tests on PyFluent demos."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from demo.pyfluent_cases import prepare_live_run, submit_live_batch
from tests._demo_fixtures import prepare_synthetic_project as prepare_case_project
from omp_platform.post.regional_reference import compare, validate_reference
from omp_platform.project import check_project, verify_inputs_integrity
from omp_platform.store import RunStore
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.regional_qualification import thermal_scope


def _check_closed_hexahedra(mesh_path: Path, expected_cells: int) -> np.ndarray:
    lines = iter(mesh_path.read_text(encoding="ascii").splitlines())
    points = None
    faces = []
    for line in lines:
        if line.startswith("(10 (1 "):
            points = np.array([list(map(float, row.split())) for row in iter(lines.__next__, "))")])
        if line.startswith("(13 (") and line.endswith(" ("):
            faces.extend([int(x, 16) for x in row.split()] for row in iter(lines.__next__, "))"))
    assert points is not None
    faces_arr = np.asarray(faces)
    xyz = points[faces_arr[:, :4] - 1]
    normals = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 3] - xyz[:, 0])
    inner = faces_arr[:, 5] != 0
    ids = np.r_[faces_arr[:, 4], faces_arr[inner, 5]] - 1
    inward = np.vstack([normals, -normals[inner]])
    centers = xyz.mean(axis=1)
    locations = np.vstack([centers, centers[inner]])
    assert len(np.bincount(ids)) == expected_cells
    np.testing.assert_equal(np.bincount(ids), 6)
    closure = np.zeros((expected_cells, 3))
    np.add.at(closure, ids, inward)
    np.testing.assert_allclose(closure, 0.0, atol=1.0e-15)
    volumes = np.bincount(ids, weights=-np.einsum("ij,ij->i", locations, inward) / 3)
    return volumes


class RegionalPyFluentDemos(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_batch_rejects_aliases_and_unapproved_runs_before_enqueue(self):
        project = prepare_case_project(self.root, "02-conjugate-heat-transfer")
        first, second = (Path(prepare_live_run(project, backend_mode="fake")["run_dir"]) for _ in range(2))
        with self.assertRaisesRegex(ValueError, "distinct"):
            submit_live_batch([first, first / ".." / first.name])
        with self.assertRaisesRegex(ValueError, "operation_not_verified"):
            submit_live_batch([first, second])
        for run in (first, second):
            store = RunStore(run)
            self.assertFalse(store.has_activated_grant())
            self.assertIsNone(store.get_kv("solve_job"))
            self.assertFalse(store.has_unresolved_transactions())

    def test_migrated_regional_meshes_have_closed_shells_and_positive_volumes(self):
        for case_id in ("02-conjugate-heat-transfer", "05-catalytic-converter"):
            with self.subTest(case_id=case_id):
                project = prepare_case_project(self.root, case_id)
                self.assertEqual(check_project(project)["route"], "regional_solve")
                self.assertEqual(verify_inputs_integrity(project)["verdict"], "EVIDENCE-COMPLETE")
                spec = json.loads((project / "project.json").read_bytes())
                volumes = _check_closed_hexahedra(project / spec["source"]["rel_path"], spec["source"]["cell_count"])
                self.assertGreater(volumes.min(), 0.0)

    def test_thermal_scope_ignores_labels_but_separates_topology_and_contact_features(self):
        project = prepare_case_project(self.root, "02-conjugate-heat-transfer")
        spec, _ = normalize_project(json.loads((project / "project.json").read_bytes()))
        scope = thermal_scope(spec, ["hex"])
        changed = deepcopy(spec)
        changed["region_bindings"]["solid_fin"] = "different-mesh-label"
        changed["interfaces"]["other_contact"] = changed["interfaces"].pop("tube_to_fin")
        changed["interface_bindings"]["other_contact"] = changed["interface_bindings"].pop("tube_to_fin")
        self.assertEqual(scope, thermal_scope(changed, ["hex"]))
        self.assertNotEqual(scope, thermal_scope(changed, ["tet"]))
        changed["interfaces"]["other_contact"]["contact_resistance_m2_k_w"] = 0.002
        self.assertNotEqual(scope, thermal_scope(changed, ["hex"]))
        changed["interface_bindings"]["other_contact"]["connection"] = "conformal"
        changed["interfaces"]["other_contact"]["contact_resistance_m2_k_w"] = 0.0
        self.assertNotEqual(scope, thermal_scope(changed, ["hex"]))

    def test_cht_reference_inlet_conduction_and_direction_checks(self):
        project = prepare_case_project(self.root, "02-conjugate-heat-transfer")
        spec, _ = normalize_project(json.loads((project / "project.json").read_bytes()))
        # Build an independent thermal reference matching 02-conjugate-heat-transfer stream & contacts.
        mass = 1.2 * 4.0 * 0.006 * 0.01
        cap = mass * 1006.0
        ref = {
            "volumes_m3": {"fluid_fin": 2.4e-6, "solid_fin": 1.6e-6, "solid_tube": 1.6e-6},
            "areas_m2": {"fin_to_fluid": 4.0e-4, "tube_to_fin": 4.0e-4},
            "source_w": {"fluid_fin": 0.0, "solid_fin": 0.0, "solid_tube": 2.0},
            "streams": {"fluid_fin": {"inlet_k": 293.15, "mass_kg_s": mass, "capacity_w_k": cap}},
            "duty_w": {"fin_to_fluid": 2.0, "tube_to_fin": 2.0},
            "ordered_duty": [],
            "stream_basis": "uniform-cartesian-inlet-conduction",
            "cartesian_geometry": {"min_cell_volume": 1.0e-7, "dx_m": 0.01},
            "abs_tol_w": 1.0e-3,
            "rel_tol": 0.01,
            "outlet_tol_k": 0.05,
        }
        validate_reference(spec, ref)
        tout = 293.15 + 2.0 / cap
        report = {
            "regions": {k: {"volume_m3": v} for k, v in ref["volumes_m3"].items()},
            "source_power_w": ref["source_w"],
            "observables": {
                "avg_pressure_drop": 12.5,
                "outlet_temp": tout,
                "fin_heat_duty": 2.0,
                "tube_heat_duty": 2.0,
                "tube_peak_temp": 345.0,
            },
            "boundaries": {
                "inlet": {"mass_flow_kg_s": mass, "temperature_k": 293.15},
                "outlet": {"mass_flow_kg_s": -mass, "temperature_k": tout},
            },
            "interfaces": {
                "fin_to_fluid": {"into_a_w": -2.0},
                "tube_to_fin": {"into_a_w": -2.0},
            },
            "interface_temperature_k": {
                "fin_to_fluid": {"area_a_m2": 4.0e-4},
                "tube_to_fin": {"area_a_m2": 4.0e-4},
            },
        }
        with self.assertRaisesRegex(ValueError, "Missing inlet conduction"):
            compare(spec, ref, report)
        checked_ok = compare(spec, ref, report, inlet_heat={"fluid_fin": 0.0})
        self.assertTrue(all(v["ok"] for v in checked_ok.values()), checked_ok)
        # Reversed pressure drop must fail
        bad_report = deepcopy(report)
        bad_report["observables"]["avg_pressure_drop"] = -5.0
        checked_bad = compare(spec, ref, bad_report, inlet_heat={"fluid_fin": 0.0})
        self.assertFalse(all(v["ok"] for v in checked_bad.values()))
        # Invalid reference payloads rejected
        for bad in (
            dict(ref, ordered_duty=["fin_to_fluid", "fin_to_fluid"]),
            dict(ref, areas_m2={}),
            dict(ref, source_w={}),
            dict(ref, abs_tol_w=float("inf")),
        ):
            with self.assertRaises(ValueError):
                validate_reference(spec, bad)
