"""Regression tests for P3 capabilities: universal L2 declarative CAD/FTM meshing and 2D axisymmetric combustion."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from omp_platform.meshing import MESH_PROFILES, evaluate_mesh_quality
from omp_platform.post.solve_evidence import conservation_metrics
from omp_platform.project import check_project, init_project, register_input_file
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.meshing import declarative_workflow
from pyfluent_mcp_compat.backends.steady import _mixture_species_names, configure_flow


class _FakeVal:
    def __init__(self, v, allowed=None):
        self._v = v
        self._allowed = list(allowed) if allowed is not None else None

    def get_state(self):
        return self._v

    def set_state(self, v):
        self._v = v

    def allowed_values(self):
        return self._allowed if self._allowed is not None else [self._v]


class TestP3MeshingAndCombustion(unittest.TestCase):
    def test_ftm_dirty_geometry_mesh_profile_and_v2_cad_declarative_recipe(self) -> None:
        self.assertIn("ftm-dirty-geometry", MESH_PROFILES)
        audit = evaluate_mesh_quality(
            {"min_cell_volume": 5e-11, "min_orthogonal_quality": 0.079, "max_skewness": 0.91},
            profile="ftm-dirty-geometry",
        )
        self.assertEqual(audit["overall_verdict"], "EVIDENCE-COMPLETE")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = Path(init_project(root, "p3-ftm-test")["project_dir"])
            fmd = root / "manifold.fmd"
            fmd.write_bytes(b"synthetic-fmd-cad")
            reg = register_input_file(proj, fmd, category="geometry")
            spec = {
                "schema_version": 2,
                "project_slug": "p3-ftm-test",
                "source": {
                    "kind": "cad",
                    "rel_path": reg["rel_path"],
                    "sha256": reg["sha256"],
                    "dimension": 3,
                    "coord_unit": "mm",
                },
                "mesh": {
                    "method": "fluent-watertight-polyhexcore",
                    "profile": "ftm-dirty-geometry",
                    "workflow_type": "Fault-tolerant Meshing",
                    "max_cells": 500000,
                    "scale_to_m": 0.001,
                    "drop_zone_prefixes": ["origin-"],
                    "part_management": {"copy_paths": ["/part/main,1"], "one_zone_per": "part"},
                    "workflow_tasks": [
                        {"task": "Import CAD and Part Management", "args": {"FMDFileName": "$SOURCE_PATH"}},
                        {"task": "Generate the Volume Mesh", "args": {"EnableParallel": True}},
                    ],
                },
                "physics": {
                    "time_mode": "steady",
                    "solver": "pressure-based",
                    "turbulence": "sst-k-omega",
                    "energy": False,
                    "operating_pressure_pa": 101325.0,
                },
                "materials": {"air": {"name": "air", "density_kg_m3": 1.225, "viscosity_pa_s": 1.7894e-5}},
                "regions": {"fluid-region-1": "air"},
                "boundaries": {
                    "inlet_1": {"kind": "velocity-inlet", "zone": "inlet-1", "velocity_m_s": 1.0, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
                    "outlet_1": {"kind": "pressure-outlet", "zone": "outlet-1", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True}, "turbulence_intensity": 0.05, "viscosity_ratio": 10.0},
                    "wall_main": {"kind": "wall", "zone": "main.1"},
                },
                "characteristic_length": {"value": 0.05, "unit": "m", "origin": "test", "confirmed": True},
                "solution": {"initialization": "hybrid", "coupling": "SIMPLE", "stages": [{"iterations": 50}]},
                "acceptance": {"mass_balance_rel_tol": 0.001},
                "resources": {"max_cores": 2, "max_ram_gb": 3.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
                "confirmed": True,
                "origin": "unit test",
            }
            (proj / "project.json").write_text(json.dumps(spec), encoding="utf-8")
            chk = check_project(proj)
            self.assertEqual(chk["route"], "mesh_then_solve")
            self.assertEqual(chk["required_actions"], ["mesh", "qualify", "solve"])
            norm, _ = normalize_project(spec)
            plan = compile_transaction_plan(norm, {"build_mesh": True}, registered_source=str(fmd))
            self.assertEqual(plan.ops[0].op_type, "build_mesh")
            self.assertEqual(plan.ops[0].params["recipe"]["workflow_type"], "Fault-tolerant Meshing")

    def test_declarative_workflow_runner_executes_tasks_and_substitutes_source_path(self) -> None:
        executed = []

        class _Task:
            def __init__(self, name):
                self.name = name
                self.state = {}
                self.Arguments = SimpleNamespace(
                    set_state=lambda v: self.state.update(v) if isinstance(v, dict) else None,
                    update_dict=lambda v: self.state.update(v),
                    get_state=lambda: dict(self.state),
                )

            def UpdateChildTasks(self, SetupTypeChanged=False):
                executed.append(("update_children", self.name, SetupTypeChanged))

            def AddChildToTask(self):
                executed.append(("add_child", self.name))

            def InsertCompoundChildTask(self):
                executed.append(("insert_compound", self.name))

            def Execute(self):
                executed.append(("execute", self.name, dict(self.state)))
                return True

        tasks = {
            n: _Task(n)
            for n in (
                "Import CAD and Part Management",
                "Enclose Fluid Regions (Capping)",
                "inlet-1",
                "Generate the Volume Mesh",
            )
        }
        pm_log = []
        session = SimpleNamespace(
            workflow=SimpleNamespace(
                InitializeWorkflow=lambda WorkflowType: executed.append(("init", WorkflowType)),
                TaskObject=tasks,
            ),
            PartManagement=SimpleNamespace(
                InputFileChanged=lambda **kw: pm_log.append(("input", kw)),
                Node={"Meshing Model": SimpleNamespace(Copy=lambda Paths: pm_log.append(("copy", Paths)))},
                ObjectSetting={"DefaultObjectSetting": SimpleNamespace(OneZonePer=_FakeVal("part"))},
            ),
            PMFileManagement=SimpleNamespace(FileManager=SimpleNamespace(LoadFiles=lambda: pm_log.append(("load",)))),
        )
        params = {
            "source_path": "/tmp/sample.fmd",
            "recipe": {
                "workflow_type": "Fault-tolerant Meshing",
                "part_management": {"copy_paths": ["/a/b"], "one_zone_per": "part"},
                "workflow_tasks": [
                    {"task": "Import CAD and Part Management", "args": {"FMDFileName": "$SOURCE_PATH"}},
                    {"task": "Enclose Fluid Regions (Capping)", "args": {"PatchName": "inlet-1"}, "add_child": True, "child_name": "inlet-1", "clear_parent_args": True},
                    {"task": "Generate the Volume Mesh", "args": {"EnableParallel": True}},
                ],
            },
        }
        logs = []
        declarative_workflow(session, params, lambda: None, lambda k, v: logs.append((k, v)))
        expected_path = str(Path("/tmp/sample.fmd"))
        self.assertEqual(executed[0], ("init", "Fault-tolerant Meshing"))
        self.assertEqual(pm_log[0][1]["FilePath"], expected_path)
        self.assertIn(("execute", "Import CAD and Part Management", {"FMDFileName": expected_path}), executed)
        self.assertIn(("execute", "inlet-1", {}), executed)

    def test_v3_regional_cad_mesh_compilation(self) -> None:
        from tests._demo_fixtures import load_synthetic_spec as load_case_spec

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = Path(init_project(root, "p3-v3-cad")["project_dir"])
            cad = root / "cht.scdoc"
            cad.write_bytes(b"synthetic-scdoc")
            reg = register_input_file(proj, cad, category="geometry")
            spec = load_case_spec("02-conjugate-heat-transfer")
            spec["project_slug"] = "p3-v3-cad"
            spec["source"].update(kind="cad", rel_path=reg["rel_path"], sha256=reg["sha256"], coord_unit="mm")
            spec["mesh"] = {
                "method": "fluent-watertight-polyhexcore",
                "profile": "cht-solid-fluid",
                "workflow_type": "Watertight Geometry",
                "max_cells": 200000,
                "workflow_tasks": [{"task": "Import Geometry", "args": {"FileName": "$SOURCE_PATH"}}],
            }
            (proj / "project.json").write_text(json.dumps(spec), encoding="utf-8")
            chk = check_project(proj)
            self.assertEqual(chk["route"], "regional_solve")
            self.assertIn("mesh", chk["required_actions"])
            norm, _ = normalize_project(spec)
            plan = compile_transaction_plan(norm, {"build_mesh": True}, registered_source=str(cad))
            self.assertEqual(plan.ops[0].op_type, "build_mesh")
            self.assertEqual(sorted(plan.ops[0].params["regions"]), ["fluid-fin", "solid-fin", "solid-tube-1"])

            # With both actions and a real frozen binding, the interrupted mesher must roll back,
            # not fail a regional-solver policy or publish the mesh.
            from unittest.mock import patch
            from omp_platform.project import init_project_run
            from omp_platform.store import RunStore
            from omp_platform.tx import SagaExecutor
            from omp_platform.tx.binding import prepare_execution
            from pyfluent_mcp_compat.backends import PyFluentBackend
            from tests._host_receipts import host_matrix

            from tests.workstation import isolated_workstation
            self.enterContext(isolated_workstation(root))
            store = RunStore(init_project_run(proj, decision='mesh only')['run_dir'])
            backend = PyFluentBackend(launcher=self.fail)
            binding = prepare_execution(store, layer='mesh', patch={'build_mesh': True}, backend=backend,
                                        probe=host_matrix, session=dict)
            executor = SagaExecutor(store, backend, binding=binding)
            preview = executor.dry_run(layer='mesh', plan=binding.plan)
            from types import SimpleNamespace
            with (patch.object(backend, 'build_mesh', side_effect=ValueError('injected_mesher_failure')),
                  patch('psutil.virtual_memory', return_value=SimpleNamespace(available=40 * 10**9))):
                result = executor.execute(idempotency_key='k-with-qualify', layer='mesh', plan=binding.plan,
                                          preview_sha256=preview['preview_sha256'])
            self.assertEqual(result['status'], 'rolled_back', result)
            self.assertIn('injected_mesher_failure', str(result))
            self.assertNotIn('Regional setup is direct', str(result))
            self.assertEqual(store.list_artifacts(), [])

    def test_2d_axisymmetric_volumetric_combustion_compiler_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = Path(init_project(root, "p3-gascomb")["project_dir"])
            msh = root / "gascomb.msh.gz"
            msh.write_bytes(b"synthetic-gz")
            reg = register_input_file(proj, msh, category="geometry")
            spec = {
                "schema_version": 2,
                "project_slug": "p3-gascomb",
                "source": {
                    "kind": "mesh",
                    "rel_path": reg["rel_path"],
                    "sha256": reg["sha256"],
                    "dimension": 2,
                    "coord_unit": "mm",
                    "scale_factor": 0.001,
                },
                "physics": {
                    "time_mode": "steady",
                    "solver": "pressure-based",
                    "two_dim_space": "axisymmetric",
                    "turbulence": "k-epsilon-realizable",
                    "energy": True,
                    "reactions": "eddy-dissipation",
                    "operating_pressure_pa": 101325.0,
                },
                "materials": {
                    "methane_air": {
                        "name": "methane-air",
                        "fluent_database_mixture": "methane-air",
                        "species": ["ch4", "o2", "co2", "h2o", "n2"],
                        "density_law": "incompressible-ideal-gas",
                    }
                },
                "regions": {"fluid-1": "methane_air"},
                "boundaries": {
                    "air_inlet": {
                        "kind": "velocity-inlet",
                        "zone": "velocity-inlet-8",
                        "velocity_m_s": 0.5,
                        "temperature_k": 300.0,
                        "turbulence_intensity": 0.1,
                        "hydraulic_diameter_m": 0.44,
                        "mass_fractions": {"ch4": 0.0, "o2": 0.23, "co2": 0.0, "h2o": 0.0, "n2": 0.77},
                    },
                    "fuel_inlet": {
                        "kind": "velocity-inlet",
                        "zone": "velocity-inlet-6",
                        "velocity_m_s": 80.0,
                        "temperature_k": 300.0,
                        "turbulence_intensity": 0.1,
                        "hydraulic_diameter_m": 0.01,
                        "mass_fractions": {"ch4": 1.0, "o2": 0.0, "co2": 0.0, "h2o": 0.0, "n2": 0.0},
                    },
                    "outlet": {
                        "kind": "pressure-outlet",
                        "zone": "pressure-outlet-9",
                        "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "official", "confirmed": True},
                        "temperature_k": 300.0,
                        "turbulence_intensity": 0.1,
                        "hydraulic_diameter_m": 0.45,
                        "mass_fractions": {"ch4": 0.0, "o2": 0.23, "co2": 0.0, "h2o": 0.0, "n2": 0.77},
                    },
                    "outer_wall": {"kind": "wall", "zone": "wall-7", "temperature_k": 300.0},
                    "nozzle": {"kind": "wall", "zone": "wall-2", "heat_flux_w_m2": 0.0},
                    "centerline": {"kind": "axis", "zone": "symmetry-5", "convert_from_kind": "symmetry"},
                },
                "characteristic_length": {"value": 0.44, "unit": "m", "origin": "air inlet D_h", "confirmed": True},
                "solution": {"initialization": "hybrid", "coupling": "Coupled", "stages": [{"iterations": 200}]},
                "acceptance": {"mass_balance_rel_tol": 0.001},
                "resources": {"max_cores": 2, "max_ram_gb": 3.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
                "confirmed": True,
                "origin": "unit test",
            }
            (proj / "project.json").write_text(json.dumps(spec), encoding="utf-8")
            chk = check_project(proj)
            self.assertEqual(chk["route"], "solve")
            norm, _ = normalize_project(spec)
            self.assertTrue(norm["regime"]["reacting"])
            self.assertTrue(norm["regime"]["axisymmetric"])
            # Auto second-order k/epsilon still applied
            self.assertEqual(
                norm["solution"]["stages"][-1]["discretization"],
                {"k": "second-order-upwind", "epsilon": "second-order-upwind"},
            )
            plan = compile_transaction_plan(norm, {"solve_spec": True}, registered_source=str(msh))
            # Final readback expects post-conversion 'axis', while load_mesh records pre_convert_zones='symmetry'
            self.assertEqual(plan.expected_readback["boundary_zones"]["symmetry-5"], "axis")
            self.assertEqual(plan.ops[0].params["pre_convert_zones"]["symmetry-5"], "symmetry")
            self.assertEqual(plan.ops[1].params["scale_factor"], 0.001)

            # Reacting flow conservation_metrics audits total mass balance without failing consumed fuel/O2
            fluxes = {
                "velocity-inlet-8": {"mass_flow_kg_s": 0.1, "heat_rate_w": 0.0, "fractions": {"ch4": 0.0, "o2": 0.23, "co2": 0.0, "h2o": 0.0, "n2": 0.77}},
                "velocity-inlet-6": {"mass_flow_kg_s": 0.005, "heat_rate_w": 0.0, "fractions": {"ch4": 1.0, "o2": 0.0, "co2": 0.0, "h2o": 0.0, "n2": 0.0}},
                "pressure-outlet-9": {"mass_flow_kg_s": -0.105, "heat_rate_w": -200000.0, "fractions": {"ch4": 0.0, "o2": 0.04, "co2": 0.13, "h2o": 0.10, "n2": 0.73}},
                "wall-7": {"heat_rate_w": -10000.0},
                "wall-2": {"heat_rate_w": 0.0},
            }
            metrics = conservation_metrics(norm, fluxes)
            self.assertAlmostEqual(metrics["mass_balance_rel_err"], 0.0, places=12)
            self.assertNotIn("species:ch4", metrics)
            self.assertNotIn("energy_balance_rel_err", metrics)

    def test_live_sp0_regressions_fmd_autofill_axis_rename_and_dead_cad_zones(self) -> None:
        from types import SimpleNamespace
        import h5py
        import numpy as np
        from omp_platform.post.connectivity import face_topology
        from pyfluent_mcp_compat.backends.meshing import declarative_workflow
        from pyfluent_mcp_compat.backends.steady import _flow_boundaries
        from tests.test_b5_stages import RecordingControl

        # 1. Empty FMDFileName in Import CAD and Part Management auto-fills source_path
        recorded = []

        class _Args:
            def __init__(self) -> None:
                self.state = {}
            def set_state(self, val):
                self.state = dict(val)
            def get_state(self):
                return dict(self.state)

        class _Task:
            def __init__(self) -> None:
                self.Arguments = _Args()
            def Execute(self):
                recorded.append(self.Arguments.get_state())
                return True

        session = SimpleNamespace(
            workflow=SimpleNamespace(
                InitializeWorkflow=lambda WorkflowType: None,
                TaskObject={"Import CAD and Part Management": _Task()},
            )
        )
        declarative_workflow(
            session,
            {
                "source_path": "/tmp/dirty.fmd",
                "recipe": {
                    "workflow_type": "Fault-tolerant Meshing",
                    "workflow_tasks": [
                        {"task": "Import CAD and Part Management", "args": {"FMDFileName": "", "FileLoaded": "yes"}}
                    ],
                },
            },
            lambda: None,
            lambda k, v: None,
        )
        self.assertEqual(recorded[0]["FMDFileName"], str(Path("/tmp/dirty.fmd")))

        # 2. symmetry -> axis auto-rename (symmetry-5 -> axis-5) restores original zone name
        sym_zones = {"symmetry-5"}
        axis_zones = {}

        class _ZoneObj:
            def __init__(self, name: str) -> None:
                self.name = name
            def rename(self, new_name: str) -> None:
                axis_zones.pop(self.name)
                self.name = new_name
                axis_zones[new_name] = self

        class _Group:
            def __init__(self, backing) -> None:
                self._b = backing
            def get_object_names(self):
                return list(self._b.keys() if isinstance(self._b, dict) else self._b)
            def __getitem__(self, key):
                return self._b[key]

        def _set_zone_type(zone_list, new_type):
            for z in zone_list:
                sym_zones.remove(z)
                renamed = z.replace("symmetry", new_type)
                axis_zones[renamed] = _ZoneObj(renamed)

        setup = SimpleNamespace(
            boundary_conditions=SimpleNamespace(
                symmetry=_Group(sym_zones),
                axis=_Group(axis_zones),
                set_zone_type=_set_zone_type,
            )
        )
        _flow_boundaries(
            setup,
            {"turbulence": "laminar", "energy": False},
            {"symmetry-5": {"kind": "axis", "convert_from_kind": "symmetry"}},
            [],
            lambda *a, **kw: None,
            {},
            guard=RecordingControl(),
        )
        self.assertIn("symmetry-5", axis_zones)
        self.assertNotIn("axis-5", axis_zones)

        # 3. Dead CAD face zone (zoneType=40, c0=0, c1=0) accepted, while active zone with c0=0 fails closed
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dead_zone.cas.h5"
            with h5py.File(p, "w") as h5:
                m = h5.create_group("meshes/1")
                m.attrs["dimension"] = np.int32(3)
                m.attrs["nodeCount"] = np.uint64(4)
                m.attrs["faceCount"] = np.uint64(5)
                m.attrs["cellCount"] = np.uint64(1)
                c = m.create_dataset("nodes/coords/1", data=np.array([[0,0,0],[1,0,0],[0,1,0],[0,0,1]], dtype=float))
                c.attrs["minId"], c.attrs["maxId"] = np.uint64(1), np.uint64(4)
                ft = m.create_group("faces/zoneTopology")
                ft.create_dataset("name", data=np.array(["origin-dead;wall-a"], dtype="S32"))
                ft.create_dataset("id", data=np.array([10, 11], dtype=np.int32))
                ft.create_dataset("zoneType", data=np.array([40, 3], dtype=np.int32))
                ft.create_dataset("minId", data=np.array([1, 2], dtype=np.uint64))
                ft.create_dataset("maxId", data=np.array([1, 5], dtype=np.uint64))
                ft.create_dataset("c0", data=np.array([0, 1], dtype=np.int32))
                ft.create_dataset("c1", data=np.array([0, 0], dtype=np.int32))
                c0 = m.create_dataset("faces/c0/1", data=np.array([1, 1, 1, 1], dtype=np.int32))
                c0.attrs["minId"], c0.attrs["maxId"] = np.uint64(2), np.uint64(5)
                fn = m.create_group("faces/nodes/1")
                fn.attrs["minId"], fn.attrs["maxId"] = np.uint64(1), np.uint64(5)
                fn.create_dataset("nnodes", data=np.array([3, 3, 3, 3, 3], dtype=np.int32))
                fn.create_dataset("nodes", data=np.array([1,2,3, 1,3,2, 1,2,4, 2,3,4, 3,1,4], dtype=np.int32))
                pts, faces, zones, owners, others = face_topology(m)
                self.assertEqual(owners[0], -1)
                self.assertTrue((owners[1:] == 0).all())
                # Corrupting zoneType from 40 -> 3 with c0=0 must fail closed
                ft["zoneType"][:] = np.array([3, 3], dtype=np.int32)
                with self.assertRaisesRegex(ValueError, "Missing or extraneous adjacency"):
                    face_topology(m)


if __name__ == "__main__":
    unittest.main()
