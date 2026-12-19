"""Phase 2B regressions: case reader distinguishes empty, unsupported and failed probes."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


class _Param:
    def __init__(self, name, value="1", units="m/s"):
        self.name = name
        self.value = value
        self.units = units


def _install_fake_readers(
    *,
    case_cls,
    data_cls=None,
    with_data_module: bool = True,
):
    modules = {
        name: types.ModuleType(name)
        for name in (
            "ansys",
            "ansys.fluent",
            "ansys.fluent.core",
            "ansys.fluent.core.filereader",
            "ansys.fluent.core.filereader.case_file",
        )
    }
    modules["ansys.fluent.core.filereader.case_file"].CaseFile = case_cls
    if with_data_module:
        modules["ansys.fluent.core.filereader.data_file"] = types.ModuleType(
            "ansys.fluent.core.filereader.data_file"
        )
        modules["ansys.fluent.core.filereader.data_file"].DataFile = data_cls
    return modules


class BaseCase:
    def __init__(self, case_file_name):
        self.name = case_file_name

    def precision(self):
        return "double"

    def num_dimensions(self):
        return 3

    def input_parameters(self):
        return []

    def output_parameters(self):
        return []

    def rp_vars(self):
        return {}

    def get_mesh(self):
        class Mesh:
            def get_surface_names(self):
                return []

        return Mesh()


class BaseData:
    def __init__(self, data_file_name):
        self.name = data_file_name

    def get_phases(self):
        return []

    def get_face_variables(self, phase):
        return []

    def get_cell_variables(self, phase):
        return []

    def variables(self):
        return {}


class CaseReaderSemanticsTests(unittest.TestCase):
    def _run(self, case_cls, data_cls=None, *, with_data=False, **kwargs):
        from omp_platform.case_reader_fast import inspect_case_fast

        modules = _install_fake_readers(
            case_cls=case_cls, data_cls=data_cls or BaseData, with_data_module=True
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas = root / "x.cas.h5"
            cas.write_bytes(b"case")
            dat = None
            if with_data:
                dat = root / "x.dat.h5"
                dat.write_bytes(b"data")
            with mock.patch.dict(sys.modules, modules):
                return inspect_case_fast(cas, dat, **kwargs)

    def test_truly_empty_collections_are_empty_not_failed(self) -> None:
        result = self._run(BaseCase, with_data=True)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("warnings", result)
        self.assertEqual(result["surfaces"], [])
        self.assertEqual(result["surface_count"], 0)
        self.assertEqual(result["input_parameters"], {})
        self.assertEqual(result["output_parameters"], {})
        self.assertEqual(result["rp_vars_sample_keys"], [])
        self.assertEqual(result["phases"], [])
        self.assertEqual(result["face_variables"], None)
        self.assertEqual(result["probes"]["surfaces"]["state"], "empty")
        self.assertEqual(result["probes"]["surfaces"]["total_count"], 0)
        self.assertEqual(result["probes"]["input_parameters"]["state"], "empty")
        self.assertEqual(result["probes"]["phases"]["state"], "empty")

    def test_read_error_is_partial_with_none_and_error_text(self) -> None:
        class BrokenCase(BaseCase):
            def input_parameters(self):
                raise RuntimeError("boom input")

            def get_mesh(self):
                raise RuntimeError("boom mesh")

        result = self._run(BrokenCase, with_data=True)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["surfaces"])
        self.assertIsNone(result["surface_count"])
        self.assertIsNone(result["input_parameters"])
        self.assertTrue(any("input_parameters" in w for w in result["warnings"]))
        self.assertEqual(result["probes"]["input_parameters"]["state"], "read_error")
        self.assertIn("boom input", result["probes"]["input_parameters"]["error"])
        self.assertEqual(result["probes"]["surfaces"]["state"], "read_error")
        # Unaffected probes remain available.
        self.assertEqual(result["probes"]["output_parameters"]["state"], "empty")
        self.assertEqual(result["probes"]["rp_vars"]["state"], "empty")

    def test_truncation_reports_returned_and_total(self) -> None:
        class ManySurfacesCase(BaseCase):
            def get_mesh(self):
                class Mesh:
                    def get_surface_names(self):
                        return [f"s{i}" for i in range(250)]

                return Mesh()

            def rp_vars(self):
                return {f"k{i}": i for i in range(50)}

        result = self._run(ManySurfacesCase, max_surfaces=200, max_rp_vars=10)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["surfaces"]), 200)
        self.assertEqual(result["surface_count"], 250)
        probe = result["probes"]["surfaces"]
        self.assertEqual(
            {k: probe[k] for k in ("state", "returned_count", "total_count", "truncated")},
            {"state": "available", "returned_count": 200, "total_count": 250, "truncated": True},
        )
        rp_probe = result["probes"]["rp_vars"]
        self.assertEqual(len(result["rp_vars_sample_keys"]), 10)
        self.assertEqual(rp_probe["total_count"], 50)
        self.assertTrue(rp_probe["truncated"])

    def test_multiphase_records_phase_selection(self) -> None:
        seen_phases: list[str] = []

        class MultiPhaseData(BaseData):
            def get_phases(self):
                return ["phase-1", "phase-2"]

            def get_face_variables(self, phase):
                seen_phases.append(phase)
                return ["pressure", "velocity"]

            def get_cell_variables(self, phase):
                return ["temperature"]

            def variables(self):
                return {"flow-time": 1.5, "other": 2}

        class NonEmptyParamsCase(BaseCase):
            def input_parameters(self):
                return [_Param("inlet_velocity", "2.5", "m/s")]

            def output_parameters(self):
                return [_Param("dp", "100", "Pa")]

            def rp_vars(self):
                return {"a": 1}

        result = self._run(NonEmptyParamsCase, MultiPhaseData, with_data=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["phases"], ["phase-1", "phase-2"])
        self.assertEqual(result["primary_phase"], "phase-1")
        self.assertEqual(
            result["phase_selection"],
            {"primary_phase": "phase-1", "selection": "first_available"},
        )
        self.assertEqual(seen_phases, ["phase-1"])
        self.assertEqual(result["face_variables"], ["pressure", "velocity"])
        self.assertEqual(result["cell_variables"], ["temperature"])
        self.assertEqual(result["time_metadata"], {"flow-time": 1.5})
        self.assertEqual(result["probes"]["phases"]["total_count"], 2)
        self.assertEqual(result["probes"]["time_metadata"]["state"], "available")

    def test_unknown_phase_is_not_replaced_with_default_label(self) -> None:
        calls: list[str] = []

        class TrackingData(BaseData):
            def get_phases(self):
                return []

            def get_face_variables(self, phase):
                calls.append(phase)
                return []

        result = self._run(BaseCase, TrackingData, with_data=True)
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["primary_phase"])
        self.assertEqual(result["phase_selection"]["selection"], "none")
        self.assertIsNone(result["face_variables"])
        self.assertIsNone(result["cell_variables"])
        self.assertEqual(calls, [])
        self.assertEqual(result["probes"]["face_variables"]["state"], "unsupported")

    def test_unsupported_probe_is_distinct_from_empty(self) -> None:
        class MinimalCase(BaseCase):
            def input_parameters(self):
                raise NotImplementedError("not exposed by this reader")

            def get_mesh(self):
                return None

            def rp_vars(self):
                return None

        result = self._run(MinimalCase)
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["input_parameters"])
        self.assertIsNone(result["surfaces"])
        self.assertIsNone(result["rp_vars_sample_keys"])
        self.assertEqual(result["probes"]["input_parameters"]["state"], "unsupported")
        self.assertEqual(result["probes"]["surfaces"]["state"], "unsupported")
        self.assertEqual(result["probes"]["rp_vars"]["state"], "unsupported")
        self.assertNotIn("warnings", result)

    def test_compat_metadata_path_exposes_same_probe_semantics(self) -> None:
        from pyfluent_mcp_compat.adapter_file import inspect_saved_case_tool

        class BrokenCase(BaseCase):
            def get_mesh(self):
                raise RuntimeError("boom mesh")

        modules = _install_fake_readers(case_cls=BrokenCase, data_cls=BaseData)
        with tempfile.TemporaryDirectory() as tmp:
            cas = Path(tmp) / "x.cas.h5"
            cas.write_bytes(b"case")
            with mock.patch.dict(sys.modules, modules):
                payload = asyncio.run(
                    inspect_saved_case_tool(
                        None, case_file=str(cas), metadata_only=True
                    )
                )
        self.assertEqual(payload["status"], "partial")
        self.assertIsNone(payload["surfaces"])
        self.assertTrue(payload["inputs_unchanged"])
        self.assertEqual(payload["probes"]["surfaces"]["state"], "read_error")


if __name__ == "__main__":
    unittest.main()
