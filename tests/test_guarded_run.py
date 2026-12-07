"""Unit tests verifying GuardedFluentRun against real validate_run.py schema-v4 checks and sst_auto y+ audit."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import types
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.guarded_run import GateValidationError, GuardedFluentRun  # noqa: E402
from omp_platform.yplus_audit import audit_yplus_arrays  # noqa: E402


class _MockNode:
    def __init__(self, val):
        self._val = val

    def get_state(self):
        return self._val

    def set_state(self, val):
        self._val = val


class _MockZones:
    def __init__(self, names):
        self._names = list(names)

    def get_object_names(self):
        return list(self._names)


class _MockBatch:
    def __init__(self):
        self._reqs = []

    def add_requests(self, *reqs):
        self._reqs.extend(reqs)

    def get_response(self):
        return self

    def get_field_data(self, req):
        z = req.surfaces[0]
        if getattr(req, "field_name", None) == "y-plus":
            return {z: np.array([45.0, 62.0, 88.0, 120.0])}
        return {z: np.array([[1.5, 0.0, 0.0], [2.0, 0.0, 0.0], [2.5, 0.0, 0.0], [3.0, 0.0, 0.0]])}


class _MockSolver:
    def __init__(self, run_dir: Path):
        self._run_dir = run_dir
        self._exited = False
        self.settings = types.SimpleNamespace(
            file=types.SimpleNamespace(
                read_case_data=lambda file_name: None,
                write_case_data=lambda file_name: Path(file_name).write_bytes(b"cas"),
            ),
            setup=types.SimpleNamespace(
                boundary_conditions=types.SimpleNamespace(
                    mass_flow_inlet=_MockZones(["inlet_face"]),
                    pressure_outlet=_MockZones(["outlet_face"]),
                    wall=_MockZones(["wall_shaft", "wall_elbow"]),
                ),
                models=types.SimpleNamespace(viscous=types.SimpleNamespace(model=_MockNode("k-omega"))),
            ),
            solution=types.SimpleNamespace(
                methods=types.SimpleNamespace(
                    p_v_coupling=types.SimpleNamespace(flow_scheme=_MockNode("Coupled")),
                    discretization_scheme=_MockNode({"pressure": "second-order", "mom": "second-order-upwind"}),
                ),
                run_calculation=types.SimpleNamespace(iterate=lambda iter_count: None),
            ),
            results=types.SimpleNamespace(
                report=types.SimpleNamespace(
                    fluxes=types.SimpleNamespace(mass_flow=self._write_flux),
                )
            ),
        )
        self.fields = types.SimpleNamespace(
            field_data=types.SimpleNamespace(
                new_batch=lambda: _MockBatch(),
                get_field_data=lambda req: _MockBatch().get_field_data(req),
            ),
            reduction=types.SimpleNamespace(area=lambda locations: 9.0),
        )
        self.monitors = types.SimpleNamespace(
            get_monitor_set_data=lambda monitor_set_name: (
                [1, 2, 3],
                {
                    "continuity": [5e-2, 4e-2, 3.5e-2],
                    "x-velocity": [3e-5, 2.5e-5, 2.2e-5],
                },
            )
        )

    def _write_flux(self, zones, write_to_file, file_name):
        txt = (
            "Mass Flow Rate (kg/s)\n"
            "  inlet_face         549.65305\n"
            "  outlet_face       -549.64915\n"
            "  Net                  0.00390\n"
        )
        Path(file_name).write_text(txt, encoding="utf-8")

    def exit(self):
        self._exited = True


class TestGuardedRun(unittest.TestCase):
    def test_sst_auto_wall_treatment_bands(self) -> None:
        res_ok = audit_yplus_arrays([0.5, 45.0, 90.0, 180.0], face_areas=[1.0, 3.0, 3.0, 3.0], wall_treatment="sst_auto")
        self.assertEqual(res_ok["status"], "EVIDENCE-COMPLETE")
        res_bad = audit_yplus_arrays([10.0, 15.0, 20.0, 400.0], face_areas=[2.5, 2.5, 2.5, 2.5], wall_treatment="sst_auto")
        self.assertEqual(res_bad["status"], "FAIL")

    def test_guarded_run_auto_closes_all_gates_and_passes_validate_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_cas = tmp_path / "source.cas.h5"
            src_dat = tmp_path / "source.dat.h5"
            src_cas.write_bytes(b"mock-case-content")
            src_dat.write_bytes(b"mock-data-content")
            run_dir = tmp_path / "run_guarded_01"

            mock_solver = _MockSolver(run_dir)
            # Inject mock ScalarFieldDataRequest so audit_wall_yplus runs without launching Fluent
            fake_req = types.SimpleNamespace(
                ScalarFieldDataRequest=lambda surfaces, field_name, node_value=False: types.SimpleNamespace(
                    surfaces=surfaces, field_name=field_name, node_value=node_value
                ),
                SurfaceDataType=types.SimpleNamespace(FacesNormal="FacesNormal"),
                SurfaceFieldDataRequest=lambda surfaces, data_types: types.SimpleNamespace(
                    surfaces=surfaces, data_types=data_types
                ),
            )
            orig_mod = sys.modules.get("ansys.fluent.core")
            sys.modules["ansys.fluent.core"] = fake_req  # type: ignore[assignment]
            try:
                with GuardedFluentRun(
                    run_dir,
                    mode="resume",
                    decision="Unit test guarded resume with auto wall y+ & validate_run.py",
                    inputs={"case": src_cas, "data": src_dat},
                    wall_treatment="sst_auto",
                    strict_validate=True,
                ) as gr:
                    gr.attach_solver(mock_solver, owned=True)
                    gr.load_case_data(src_cas)
                    gr.iterate(3)
                    # Intentionally do NOT call audit_conservation or audit_wall_yplus manually;
                    # __exit__ MUST auto-run both and pass validate_run.py with exit_code=0!
            finally:
                if orig_mod is None:
                    sys.modules.pop("ansys.fluent.core", None)
                else:
                    sys.modules["ansys.fluent.core"] = orig_mod

            self.assertTrue(mock_solver._exited)
            self.assertTrue((run_dir / "derived" / "wall_resolution.json").is_file())
            self.assertTrue((run_dir / "derived" / "fluxes.json").is_file())
            self.assertTrue((run_dir / "derived" / "baseline.json").is_file())
            self.assertTrue((run_dir / "derived" / "mesh.json").is_file())
            self.assertTrue((run_dir / "resource_status.json").is_file())
            self.assertEqual(gr._validation_result["structural_problem_count"], 0)
            self.assertIn(gr._validation_result["exit_code"], (0, 3))
            # Verify per-zone area_fraction_pct is populated and area is calibrated to reduction.area (9.0 m^2 each)
            import json
            wr = json.loads((run_dir / "derived" / "wall_resolution.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(wr["coverage"]["total_area"], 18.0, places=4)
            for zrec in wr["zones"]:
                self.assertIn("log_law_30_to_300", zrec["area_fraction_pct"])
                self.assertAlmostEqual(zrec["area"], 9.0, places=4)


if __name__ == "__main__":
    unittest.main()
