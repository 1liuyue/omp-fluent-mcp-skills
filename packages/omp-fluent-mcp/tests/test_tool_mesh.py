"""Synchronous unit tests for offline HDF5 mesh auditor audit_mesh_h5."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import h5py
import numpy as np

from pyfluent_mcp_compat.tool_mesh import audit_mesh_h5


def _write_synthetic_mesh_h5(
    path: Path,
    *,
    face_names: list[str],
    face_types: list[int],
    face_counts: list[int],
    cell_zone_name: str,
    ctypes: np.ndarray,
    coords: np.ndarray,
    nested_ctype: bool = True,
) -> None:
    with h5py.File(path, "w") as f:
        fz = f.create_group("meshes/1/faces/zoneTopology")
        fz.create_dataset("name", data=np.array([";".join(face_names).encode("utf-8")]))
        fz.create_dataset("zoneType", data=np.asarray(face_types, dtype=np.int32))
        min_ids = []
        max_ids = []
        cur = 1
        for cnt in face_counts:
            min_ids.append(cur)
            cur += cnt - 1
            max_ids.append(cur)
            cur += 1
        fz.create_dataset("minId", data=np.asarray(min_ids, dtype=np.int64))
        fz.create_dataset("maxId", data=np.asarray(max_ids, dtype=np.int64))

        cz = f.create_group("meshes/1/cells/zoneTopology")
        cz.create_dataset("name", data=np.array([cell_zone_name.encode("utf-8")]))

        ctype_grp = f.create_group("meshes/1/cells/ctype")
        if nested_ctype:
            sub = ctype_grp.create_group("1")
            sub.create_dataset("cell-types", data=ctypes)
        else:
            ctype_grp.create_dataset("cell-types", data=ctypes)

        coords_grp = f.create_group("meshes/1/nodes/coords")
        coords_grp.create_dataset("1", data=coords)


class AuditMeshH5Test(unittest.TestCase):
    def test_parses_nested_ctype_boundaries_garbled_names_and_density_ratios(self):
        with tempfile.TemporaryDirectory() as tmp:
            msh = Path(tmp) / "test.msh.h5"
            ctypes = np.array([4, 4, 4, 7, 7], dtype=np.int32)  # 3 hex, 2 poly
            coords = np.array(
                [
                    [0.0, 20.0, 0.0],
                    [0.2, 25.0, 0.0],
                    [0.4, 30.0, 0.0],
                    [0.0, 110.0, 0.0],
                ],
                dtype=np.float64,
            )
            _write_synthetic_mesh_h5(
                msh,
                face_names=["interior-1", "inlet", "outlet", "wall"],
                face_types=[2, 10, 5, 3],
                face_counts=[50, 12, 8, 40],
                cell_zone_name="fluid",
                ctypes=ctypes,
                coords=coords,
                nested_ctype=True,
            )
            res = audit_mesh_h5(
                msh,
                expected_boundaries=["inlet", "outlet", "wall"],
                density_boxes={
                    "lower": {"xmin": -1.0, "xmax": 1.0, "ymin": 15.0, "ymax": 50.0, "zmin": -1.0, "zmax": 1.0},
                    "upper": {"xmin": -1.0, "xmax": 1.0, "ymin": 100.0, "ymax": 135.0, "zmin": -1.0, "zmax": 1.0},
                },
                reference_box="upper",
            )
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["boundary_zone_count"], 3)
            self.assertEqual(res["all_face_zone_count"], 4)
            self.assertTrue(res["boundary_check"]["matches"])
            self.assertEqual(res["cell_zone_names"], ["fluid"])
            self.assertFalse(res["has_garbled_names"])
            self.assertEqual(res["total_cells"], 5)
            self.assertEqual(res["cell_type_counts"], {"hex": 3, "poly": 2})
            self.assertAlmostEqual(res["cell_type_percentages"]["hex"], 60.0)
            self.assertAlmostEqual(res["cell_type_percentages"]["poly"], 40.0)
            self.assertEqual(res["density_boxes"], {"lower": 3, "upper": 1})
            self.assertAlmostEqual(res["density_ratios"]["lower"], 3.0)

    def test_flags_garbled_cad_names_and_boundary_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            msh = Path(tmp) / "garbled.msh.h5"
            _write_synthetic_mesh_h5(
                msh,
                face_names=["inlet", "wall-01", "wall-02"],
                face_types=[10, 3, 3],
                face_counts=[10, 20, 30],
                cell_zone_name="freeparts-____-____5",
                ctypes=np.array([4, 7], dtype=np.int32),
                coords=np.array([[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]], dtype=np.float64),
                nested_ctype=False,
            )
            res = audit_mesh_h5(msh, expected_boundaries=["inlet", "outlet", "wall"])
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["has_garbled_names"])
            self.assertEqual(res["garbled_names"], ["freeparts-____-____5"])
            self.assertFalse(res["boundary_check"]["matches"])
            self.assertEqual(res["boundary_check"]["missing"], ["outlet", "wall"])
            self.assertEqual(res["boundary_check"]["unexpected"], ["wall-01", "wall-02"])

    def test_rejects_missing_file_and_invalid_density_boxes(self):
        missing = audit_mesh_h5("does-not-exist.msh.h5")
        self.assertEqual(missing["status"], "error")
        self.assertEqual(missing["error_code"], "input_missing")

        with tempfile.TemporaryDirectory() as tmp:
            msh = Path(tmp) / "valid.msh.h5"
            _write_synthetic_mesh_h5(
                msh,
                face_names=["wall"],
                face_types=[3],
                face_counts=[5],
                cell_zone_name="fluid",
                ctypes=np.array([4], dtype=np.int32),
                coords=np.array([[0.0, 0.0, 0.0]], dtype=np.float64),
            )
            bad_ref = audit_mesh_h5(msh, reference_box="upper")
            self.assertEqual(bad_ref["error_code"], "invalid_arguments")
            bad_bounds = audit_mesh_h5(
                msh,
                density_boxes={"b": {"xmin": 5.0, "xmax": 1.0, "ymin": 0.0, "ymax": 1.0, "zmin": 0.0, "zmax": 1.0}},
            )
            self.assertEqual(bad_bounds["error_code"], "invalid_arguments")

    def test_counts_homogeneous_empty_ctype_group_attributes(self):
        with tempfile.TemporaryDirectory() as tmp:
            msh = Path(tmp) / "pure_poly.cas.h5"
            with h5py.File(msh, "w") as f:
                fz = f.create_group("meshes/1/faces/zoneTopology")
                fz.create_dataset("name", data=np.array([b"wall"]))
                fz.create_dataset("zoneType", data=np.asarray([3], dtype=np.int32))
                fz.create_dataset("minId", data=np.asarray([1], dtype=np.int64))
                fz.create_dataset("maxId", data=np.asarray([100], dtype=np.int64))

                cz = f.create_group("meshes/1/cells/zoneTopology")
                cz.create_dataset("name", data=np.array([b"fluid"]))

                sec = f.create_group("meshes/1/cells/ctype/1")
                sec.attrs["elementType"] = np.asarray([7], dtype=np.int32)
                sec.attrs["minId"] = np.asarray([1], dtype=np.int64)
                sec.attrs["maxId"] = np.asarray([356573], dtype=np.int64)

                coords_grp = f.create_group("meshes/1/nodes/coords")
                coords_grp.create_dataset("1", data=np.array([[0.0, 0.0, 0.0], [1.0, 2.0, 3.0]], dtype=np.float64))

            res = audit_mesh_h5(msh)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["total_cells"], 356573)
            self.assertEqual(res["cell_type_counts"], {"poly": 356573})
            self.assertAlmostEqual(res["cell_type_percentages"]["poly"], 100.0)


if __name__ == "__main__":
    unittest.main()
