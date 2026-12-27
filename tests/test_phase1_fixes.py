"""Regression tests for Phase 1 P0/P1 fixes (#1-#7)."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import h5py
import numpy as np

from omp_platform.convergence.criteria import suggested_observables
from omp_platform.meshing.quality import measured_mesh_quality
from omp_platform.post.solve_evidence import _port_integral_scale, conservation_metrics
from omp_platform.project.manager import compute_required_actions
from omp_platform.tx.simulation_spec import Boundary, MeshRecipe, validate_workflow_tasks


def _write_two_tet_zones_h5(path: Path, *, split_second_zone: bool = False) -> None:
    """Write a minimal valid 3D CFF .cas.h5 with two disjoint cell zones (e.g. non-conformal CHT)."""
    # Tet 1: (0,0,0), (1,0,0), (0,1,0), (0,0,1)
    # Tet 2: (2,0,0), (3,0,0), (2,1,0), (2,0,1)
    # Optional Tet 3 (disconnected fragment inside zone 2): (4,0,0), (5,0,0), (4,1,0), (4,0,1)
    tets = [
        np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float),
        np.array([[2, 0, 0], [3, 0, 0], [2, 1, 0], [2, 0, 1]], dtype=float),
    ]
    if split_second_zone:
        tets.append(np.array([[4, 0, 0], [5, 0, 0], [4, 1, 0], [4, 0, 1]], dtype=float))
    pts = np.vstack(tets)
    # Outward-to-c0 orientation: CFF face loops point INTO c0.
    # For tet (v0, v1, v2, v3) with positive signed volume (v1-v0, v2-v0, v3-v0) > 0:
    # inward-pointing face normals are: (v0, v1, v2), (v0, v3, v1), (v1, v3, v2), (v2, v3, v0)
    loops = []
    owners = []
    for ci in range(len(tets)):
        base = ci * 4 + 1
        v0, v1, v2, v3 = base, base + 1, base + 2, base + 3
        loops.extend([[v0, v1, v2], [v0, v3, v1], [v1, v3, v2], [v2, v3, v0]])
        owners.extend([ci + 1] * 4)

    n_cells = len(tets)
    n_faces = len(loops)
    with h5py.File(path, "w") as h5:
        m = h5.create_group("meshes/1")
        m.attrs["dimension"] = np.int32(3)
        m.attrs["nodeCount"] = np.uint64(len(pts))
        m.attrs["faceCount"] = np.uint64(n_faces)
        m.attrs["cellCount"] = np.uint64(n_cells)
        c = m.create_dataset("nodes/coords/1", data=pts)
        c.attrs["minId"], c.attrs["maxId"] = np.uint64(1), np.uint64(len(pts))
        ct = m.create_group("cells/zoneTopology")
        ct.create_dataset("name", data=np.array(["fluid-1;solid-1"], dtype="S32"))
        ct.create_dataset("id", data=np.array([1, 2], dtype=np.int32))
        ct.create_dataset("cellType", data=np.array([2, 2], dtype=np.int32))
        ct.create_dataset("minId", data=np.array([1, 2], dtype=np.uint64))
        ct.create_dataset("maxId", data=np.array([1, n_cells], dtype=np.uint64))
        ft = m.create_group("faces/zoneTopology")
        ft.create_dataset("name", data=np.array(["wall-fluid;wall-solid"], dtype="S32"))
        ft.create_dataset("id", data=np.array([10, 11], dtype=np.int32))
        ft.create_dataset("zoneType", data=np.array([3, 3], dtype=np.int32))
        ft.create_dataset("minId", data=np.array([1, 5], dtype=np.uint64))
        ft.create_dataset("maxId", data=np.array([4, n_faces], dtype=np.uint64))
        ft.create_dataset("c0", data=np.array([1, 2], dtype=np.int32))
        ft.create_dataset("c1", data=np.array([0, 0], dtype=np.int32))
        c0 = m.create_dataset("faces/c0/1", data=np.array(owners, dtype=np.int32))
        c0.attrs["minId"], c0.attrs["maxId"] = np.uint64(1), np.uint64(n_faces)
        fn = m.create_group("faces/nodes/1")
        fn.attrs["minId"], fn.attrs["maxId"] = np.uint64(1), np.uint64(n_faces)
        fn.create_dataset("nnodes", data=np.full(n_faces, 3, dtype=np.int32))
        fn.create_dataset("nodes", data=np.array([v for loop in loops for v in loop], dtype=np.int32))


class TestPhase1Fixes(unittest.TestCase):
    def test_axisymmetric_port_integral_scale_and_reacting_enthalpy(self) -> None:
        axi_spec = {
            "schema_version": 2,
            "source": {"dimension": 2},
            "physics": {"two_dim_space": "axisymmetric", "energy": True, "reactions": "eddy-dissipation"},
            "fluid": {"species": ["ch4", "o2", "co2", "h2o", "n2"]},
            "bindings": {
                "air": {"zone": "in-air"},
                "fuel": {"zone": "in-fuel"},
                "out": {"zone": "out"},
                "wall": {"zone": "w"},
                "axis": {"zone": "sym"},
            },
            "boundaries": {
                "air": {"kind": "velocity-inlet"},
                "fuel": {"kind": "velocity-inlet"},
                "out": {"kind": "pressure-outlet"},
                "wall": {"kind": "wall"},
                "axis": {"kind": "axis"},
            },
            "tolerances": {"mass_balance_rel_tol": 0.002},
        }
        self.assertAlmostEqual(_port_integral_scale(axi_spec), 2.0 * math.pi, places=12)
        self.assertEqual(_port_integral_scale({"physics": {"two_dim_space": "planar"}}), 1.0)
        self.assertEqual(
            _port_integral_scale({"execution": "regional_solve", "source": {"integral_scale": 0.5}}),
            0.5,
        )

        balanced_fluxes = {
            "in-air": {"mass_flow_kg_s": 0.09, "heat_rate_w": 170.0, "fractions": {"ch4": 0.0, "o2": 0.23, "co2": 0.0, "h2o": 0.0, "n2": 0.77}},
            "in-fuel": {"mass_flow_kg_s": 0.01, "heat_rate_w": -19000.0, "fractions": {"ch4": 1.0, "o2": 0.0, "co2": 0.0, "h2o": 0.0, "n2": 0.0}},
            "out": {"mass_flow_kg_s": -0.10, "heat_rate_w": 28200.0, "fractions": {"ch4": 0.0, "o2": 0.05, "co2": 0.12, "h2o": 0.09, "n2": 0.74}},
            "w": {"heat_rate_w": -9370.0},
        }
        m_default = conservation_metrics(axi_spec, balanced_fluxes)
        self.assertNotIn("total_enthalpy_balance_rel_err", m_default)
        m_full = conservation_metrics(axi_spec, balanced_fluxes, include_reacting_enthalpy=True)
        self.assertAlmostEqual(m_full["total_enthalpy_balance_rel_err"], 0.0, places=12)

        unbalanced_fluxes = dict(balanced_fluxes, w={"heat_rate_w": -7000.0})
        m_bad = conservation_metrics(axi_spec, unbalanced_fluxes, include_reacting_enthalpy=True)
        self.assertGreater(m_bad["total_enthalpy_balance_rel_err"], 0.05)

    def test_compute_required_actions_raw_vs_normalized_and_envelope(self) -> None:
        raw_v2_2d_species = {
            "schema_version": 2,
            "source": {"dimension": 2},
            "materials": {"mix": {"name": "m", "species": ["h2o", "n2"]}},
            "physics": {"energy": False},
            "solution": {"stages": [{"iterations": 10}]},
        }
        norm_v2_2d_species = {
            "schema_version": 2,
            "source": {"dimension": 2},
            "fluid": {"species": ["h2o", "n2"]},
            "physics": {"energy": False},
            "solution": {"stages": [{"iterations": 10}]},
        }
        self.assertEqual(compute_required_actions(raw_v2_2d_species), ["solve", "qualify"])
        self.assertEqual(compute_required_actions(norm_v2_2d_species), ["solve", "qualify"])
        # Envelope unwrapping
        self.assertEqual(
            compute_required_actions({"schema_version": "1.0.0", "spec": norm_v2_2d_species}),
            ["solve", "qualify"],
        )
        # v3 mesh-only & raw v3 with solution
        self.assertEqual(compute_required_actions({"schema_version": 3, "mesh": {}}), ["mesh", "qualify"])
        self.assertEqual(
            compute_required_actions({"schema_version": 3, "solution": {"stages": []}}),
            ["solve", "qualify"],
        )

    def test_multiregion_quality_allows_disjoint_zones_but_blocks_fragments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok_h5 = Path(tmp) / "cht_two_zones.cas.h5"
            _write_two_tet_zones_h5(ok_h5, split_second_zone=False)
            # Single-region mode still fails closed
            with self.assertRaisesRegex(ValueError, "disconnected_fluid_regions:2"):
                measured_mesh_quality(ok_h5, expected_components=1)
            # Multi-region mode accepts two internally-connected cell zones
            q = measured_mesh_quality(ok_h5, expected_components=None, expected_cell_zones=2)
            self.assertEqual(q["components"], 2)
            self.assertEqual(q["cell_count"], 2)

            frag_h5 = Path(tmp) / "cht_fragment.cas.h5"
            _write_two_tet_zones_h5(frag_h5, split_second_zone=True)
            with self.assertRaisesRegex(ValueError, "disconnected_region_fragments|disconnected_cells_in_zone"):
                measured_mesh_quality(frag_h5, expected_components=None, expected_cell_zones=2)

    def test_workflow_tasks_security_allowlist_and_path_confinement(self) -> None:
        validate_workflow_tasks(
            [{"task": "Import CAD and Part Management", "args": {"FMDFileName": "$SOURCE_PATH", "FileLoaded": "yes"}}],
            part_management={"copy_paths": ["/asm,1/part,1"], "one_zone_per": "part"},
        )
        # Disallowed export/write task
        with self.assertRaisesRegex(ValueError, "ALLOWED_WORKFLOW_TASKS"):
            MeshRecipe.model_validate({
                "method": "fluent-watertight-polyhexcore",
                "profile": "ftm-dirty-geometry",
                "workflow_type": "Fault-tolerant Meshing",
                "max_cells": 100000,
                "workflow_tasks": [{"task": "Export Fluent Case", "args": {"FileName": "C:/evil.cas.h5"}}],
            })
        # Arbitrary host path inside allowed task
        with self.assertRaisesRegex(ValueError, "external file path forbidden"):
            validate_workflow_tasks(
                [{"task": "Import Geometry", "args": {"FileName": "C:/Windows/win.ini"}}]
            )
        # Path traversal in non-path arg
        with self.assertRaisesRegex(ValueError, "unsafe path-like value"):
            validate_workflow_tasks(
                [{"task": "Update Boundaries", "args": {"BoundaryZoneList": ["../../etc/passwd"]}}]
            )
        # Forbidden write/export arg key
        with self.assertRaisesRegex(ValueError, "forbidden write/export"):
            validate_workflow_tasks(
                [{"task": "Generate the Volume Mesh", "args": {"WriteMeshFile": "yes"}}]
            )
        # Unsafe copy_path
        with self.assertRaisesRegex(ValueError, "invalid CAD tree copy_path"):
            validate_workflow_tasks([], part_management={"copy_paths": ["C:/evil"]})
        # Fluent colon zone IDs and PlaneDirection must remain allowed
        validate_workflow_tasks(
            [
                {"task": "Update Regions", "args": {"RegionNameList": ["fluid:substrate:1", "fluid:0"]}},
                {"task": "Add Local Sizing", "args": {"PlaneDirection": [1, 0, 0]}},
            ]
        )

    def test_import_geometry_requires_registered_source_before_launch(self) -> None:
        valid = {"FileName": "$SOURCE_PATH"}
        for bad in ({}, {"FileName": ""}, {"FileName": "yes"}, {"FileName": None},
                    {"FileName": ["$SOURCE_PATH"]}):
            for binding in ({"args": bad}, {"args": valid, "args_sequence": [valid, bad]}):
                with self.subTest(binding=binding), self.assertRaisesRegex(ValueError, r'FileName="\$SOURCE_PATH"'):
                    validate_workflow_tasks([{"task": "Import Geometry", **binding}])
        for binding in ({}, {"args": valid, "args_sequence": []}):
            with self.assertRaisesRegex(ValueError, "Import Geometry"):
                validate_workflow_tasks([{"task": "Import Geometry", **binding}])
        validate_workflow_tasks([{"task": "Import CAD and Part Management", "args": {"FMDFileName": ""}}])

    def test_import_geometry_renders_the_registered_path(self) -> None:
        from unittest.mock import MagicMock
        from pyfluent_mcp_compat.backends.meshing import declarative_workflow

        source = str(Path("CAD input") / "part.pmdb")
        args = {"FileName": "$SOURCE_PATH", "LengthUnit": "mm"}
        for binding in ({"args": args}, {"args_sequence": [args]}):
            session = MagicMock()
            recipe = {"workflow_type": "Watertight Geometry",
                      "workflow_tasks": [{"task": "Import Geometry", **binding}]}
            declarative_workflow(session, {"source_path": source, "recipe": recipe}, MagicMock(), MagicMock())
            task = session.workflow.TaskObject["Import Geometry"]
            task.Arguments.set_state.assert_called_once_with({"FileName": source, "LengthUnit": "mm"})
            task.Execute.assert_called_once_with()
            self.assertEqual(args["FileName"], "$SOURCE_PATH")

    def test_v3_build_mesh_saga_guard_and_audit_receipt(self) -> None:
        from omp_platform.meshing.binding import audit_mesh_receipt
        from omp_platform.store import RunStore, sha256_file
        from omp_platform.tx.case_spec_ir import compile_transaction_plan
        from omp_platform.tx.saga import SagaError, SagaExecutor

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            store = RunStore(run_dir)
            store.init_run(run_id="v3-mesh-test", decision="test v3 mesh guard")
            store.set_session_layer("s1", "mesh")
            cad = Path(tmp) / "part.dsco"
            cad.write_bytes(b"dsco-bytes")
            cad_hash = sha256_file(cad)
            v3_spec = {
                "schema_version": 3,
                "execution": "regional_setup",
                "source": {"kind": "cad", "rel_path": "inputs/geometry/part.dsco", "sha256": cad_hash, "dimension": 3, "coord_unit": "m"},
                "mesh_profile": "ftm-dirty-geometry",
                "mesh": {
                    "method": "fluent-watertight-polyhexcore",
                    "profile": "ftm-dirty-geometry",
                    "workflow_type": "Watertight Geometry",
                    "max_cells": 500000,
                    "workflow_tasks": [{"task": "Import Geometry", "args": {"FileName": "$SOURCE_PATH"}}],
                },
                "physics": {"time_mode": "steady", "solver": "pressure-based", "energy": False, "turbulence": "k-epsilon-realizable", "operating_pressure_pa": 101325.0},
                "materials": {"n2": {"kind": "fluid", "name": "nitrogen", "density_kg_m3": 1.0, "viscosity_pa_s": 1.8e-5}},
                "regions": {"f1": {"kind": "fluid", "material": "n2"}, "s1": {"kind": "fluid", "material": "n2"}},
                "region_bindings": {"f1": "fluid:0", "s1": "fluid:substrate:1"},
                "interfaces": {},
                "interface_bindings": {},
                "boundaries": {"inlet": {"kind": "velocity-inlet", "region": "f1", "velocity_m_s": 5.0, "hydraulic_diameter_m": 0.05}},
                "bindings": {"inlet": {"zone": "inlet", "zone_id": None}},
                "sources": {},
                "metrics": {},
                "tolerances": {"mass_balance_rel_tol": 0.002},
                "resource_limits": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 300, "min_free_disk_gb": 1.0},
            }
            plan = compile_transaction_plan(v3_spec, {"build_mesh": True}, registered_source=str(cad))
            # Missing qualify grant still blocks
            p1 = store.propose_grant(scope="write-approved", allow_actions=["mesh"])
            store.approve_grant_oob(nonce=p1["challenge_nonce"], grantor="tester", approval_method="oob-tty")
            class _DummyBackend:
                backend_name = "pyfluent-24.2.0"
                backend_status = "available"
                connected = False
            executor = SagaExecutor(store, _DummyBackend())
            preview = executor.dry_run(layer="mesh", plan=plan)
            with self.assertRaises(SagaError) as ctx:
                executor.execute(
                    idempotency_key="k-no-qualify",
                    layer="mesh",
                    plan=plan,
                    preview_sha256=preview["preview_sha256"],
                )
            self.assertIn("mesh and qualify", str(ctx.exception))

            # With mesh + qualify grant, Saga must NOT falsely reject v3 build_mesh with regional_setup error;
            # instead it proceeds into execute_mesh (where dummy backend has no build_mesh method -> rolled_back).
            p2 = store.propose_grant(scope="write-approved", allow_actions=["mesh", "qualify"])
            store.approve_grant_oob(nonce=p2["challenge_nonce"], grantor="tester", approval_method="oob-tty")
            res = executor.execute(
                idempotency_key="k-with-qualify",
                layer="mesh",
                plan=plan,
                preview_sha256=preview["preview_sha256"],
            )
            self.assertEqual(res["status"], "rolled_back")
            self.assertNotIn("Regional setup is direct", res["error"]["detail"])

            # audit_mesh_receipt supports v3 declarative multi-region mesh receipts (subset zones + region_bindings)
            tx_dir = run_dir / "setup" / "mesh" / "fluent-watertight-polyhexcore" / "tx-v3ok"
            tx_dir.mkdir(parents=True, exist_ok=True)
            vol = tx_dir / "volume.cas.h5"
            vol.write_bytes(b"h5")
            nq = tx_dir / "native-quality.trn"
            nq.write_text("Minimum Orthogonal Quality = 0.25\n", encoding="utf-8")
            rg = tx_dir / "ranges.json"
            rg.write_text('{"orthogonal-quality":[0.25,0.99]}', encoding="utf-8")
            nc = tx_dir / "native-check.trn"
            nc.write_text(
                " Domain Extents:\n"
                "   x-coordinate: min (m) = 0.0, max (m) = 1.0\n"
                " Volume statistics:\n"
                "   minimum volume (m3): 1.0e-06\n"
                "   maximum volume (m3): 1.0e-04\n"
                "     total volume (m3): 1.0e-02\n"
                " Face area statistics:\n"
                "   minimum face area (m2): 1.0e-05\n"
                "   maximum face area (m2): 1.0e-03\n"
                " Checking mesh...\nDone.\n",
                encoding="utf-8",
            )
            from omp_platform.meshing.quality import native_mesh_check
            ncheck = native_mesh_check(nc)
            receipt = {
                "tx_id": "tx-v3ok",
                "method": "fluent-watertight-polyhexcore",
                "input_sha256": cad_hash,
                "mesh_rel_path": vol.relative_to(run_dir).as_posix(),
                "mesh_sha256": sha256_file(vol),
                "cell_count": 1000,
                "boundary_areas": {"inlet": 0.01, "wall_extra": 0.5},
                "topology": {
                    "cell_zones": ["fluid:0", "fluid:substrate:1", "extra-solid"],
                    "boundary_zones": {"inlet": "velocity-inlet", "wall_extra": "wall"},
                },
                "native_check": ncheck,
                "quality": {
                    "cell_types": [7],
                    "metrics": {"min_orthogonal_quality": 0.25, "max_skewness": 0.0, "min_cell_volume": 1e-6},
                    "native_report_sha256": sha256_file(nq),
                    "native_ranges_sha256": sha256_file(rg),
                    "native_check_sha256": sha256_file(nc),
                },
            }
            tx_row, _ = store.begin_transaction(idempotency_key="k-ok2", layer="mesh", preview_sha256="p2", request={})
            receipt["tx_id"] = tx_row["tx_id"]
            real_dir = run_dir / "setup" / "mesh" / "fluent-watertight-polyhexcore" / tx_row["tx_id"]
            tx_dir.rename(real_dir)
            receipt["mesh_rel_path"] = (real_dir / "volume.cas.h5").relative_to(run_dir).as_posix()
            store.finalize_transaction(
                tx_id=tx_row["tx_id"],
                status="committed",
                boundary_areas=receipt["boundary_areas"],
                readback=receipt,
            )
            audit = audit_mesh_receipt(store, v3_spec)
            self.assertEqual(audit["verdict"], "EVIDENCE-COMPLETE")
            self.assertEqual(audit["tx_id"], tx_row["tx_id"])

    def test_suggested_observables_reacting_temperature_tolerance(self) -> None:
        bcs = {
            "inlet": Boundary(kind="velocity-inlet", zone="in", velocity_m_s=1.0),
            "outlet": Boundary(kind="pressure-outlet", zone="out"),
        }
        non_react = suggested_observables(bcs, True, [], reacting=False)
        self.assertEqual(non_react["temperature:outlet"]["absolute_tol"], 0.01)
        self.assertEqual(non_react["temperature:outlet"]["relative_tol"], 0.0)
        react = suggested_observables(bcs, True, ["ch4", "o2", "n2"], reacting=True)
        self.assertEqual(react["temperature:outlet"]["absolute_tol"], 0.5)
        self.assertEqual(react["temperature:outlet"]["relative_tol"], 0.0005)


if __name__ == "__main__":
    unittest.main()
