"""Route choice must retain explicit sizing constraints and never grant mesh access."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omp_platform.meshing.routing import FLUENT, GMSH, _select, route_step
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore
from omp_platform.ir import compile_case_graph
from omp_platform.tx.spec_compiler import prepare_spec_snapshot


def source_case(source):
    equations = ["continuity", "x-velocity", "y-velocity", "z-velocity", "k", "omega"]
    schemes = dict.fromkeys(["mom", "k", "omega"], "second-order-upwind")
    schemes["pressure"] = "second-order"
    recipe = dict(method=FLUENT, profile="internal-steady-rans", max_cells=100000,
                  min_size_m=.001, max_size_m=.02, layers=4, remaining_wall="wall",
                  tolerance=.02, first_height_m=.0001, growth=1.2,
                  selectors=dict(inflow=[dict(normal=[-1.,0.,0.])], outflow=[dict(normal=[1.,0.,0.])]))
    return dict(
        schema_version=4, project_slug="duct", title="Internal flow",
        source=dict(source, kind="cad", dimension=3, coord_unit="mm"),
        confirmed=True, origin="Registered constant-property internal flow",
        physics=dict(flow=dict(time_mode="steady", solver="pressure-based", compressible=False,
                               operating_pressure_pa=101325.), turbulence="sst-k-omega", thermal=dict(enabled=False)),
        materials=dict(medium=dict(kind="fluid", properties={
            "density_kg_m3": dict(kind="constant", value=1.), "viscosity_pa_s": dict(kind="constant", value=1e-5)})),
        topology=dict(regions={"passage": dict(zone="passage", material="medium", kind="fluid")}),
        boundaries=dict(
            wall=dict(kind="wall", zone="walls", region="passage"),
            inflow=dict(kind="velocity-inlet", zone="inflow", region="passage", direction="normal-scalar",
                        values=dict(velocity_m_s=1., turbulence_intensity=.05, viscosity_ratio=10.)),
            outflow=dict(kind="pressure-outlet", zone="outflow", region="passage",
                         values=dict(gauge_pressure_pa=0., turbulence_intensity=.05, viscosity_ratio=10.))),
        characteristic_length=dict(value=.2, unit="m"),
        execution=dict(initialization="hybrid", coupling="Coupled", pseudo_time_method="off", discretization=schemes,
                       stages=[dict(iterations=100, residual_targets=dict.fromkeys(equations, 1e-4),
                                    monitor=dict(batch_iterations=10, min_span_iterations=50,
                                                 consecutive=3, window=2, relative_tol=.001))]),
        mesh_intent=dict(backend="fluent-watertight", domain_extraction="direct_fluid", recipe=recipe),
        observations=dict(flow=dict(target=dict(kind="boundary", role="outflow"),
                                    field=dict(kind="standard", name="mass-flow-rate"), reduction="flux")),
        acceptance=dict(relative_tolerances={"mass":.001}),
        resources=dict(cores=4, memory_gb=3., wall_time_s=600, min_free_disk_gb=1.),
    )


def geometry():
    def face(x):
        return dict(planar=True,loops=1,area_m2=.04,centroid_m=[x,0.,0.],
                    bbox_m=[[x,-.1,-.1],[x,.1,.1]])
    return dict(volume_m3=.04, roles=dict(inflow=[face(0.)],outflow=[face(1.)],
                wall=[dict(face(.5),area_m2=.8,bbox_m=[[0.,-.1,-.1],[1.,.1,.1]])]))


class StepRoute(TestCase):
    def setUp(self):
        self.spec = compile_case_graph(source_case(dict(rel_path="inputs/geometry/duct.step",sha256="b"*64)))["spec"]
        self.ball = dict(center_m=[.5,0.,0.],radius_m=.05,size_m=.005)

    def test_route_cli_config_optional_and_pair_arguments(self):
        from omp_fluent_mcp.cli_parser import build_parser
        args = build_parser().parse_args(["mesh-route", "existing"])
        self.assertIsNone(args.config_path)
        self.assertIsNone(args.new_run)

    def test_retain_compatible_frozen_method_and_never_drop_ball_controls(self):
        original = deepcopy(self.spec)
        self.assertEqual(_select(geometry(),self.spec,[],gmsh_installed=True)["recommended"],FLUENT)
        local = _select(geometry(),self.spec,[self.ball],gmsh_installed=True)
        self.assertEqual(local["recommended"],GMSH)
        self.assertEqual(local["recipe"]["refinements"],[self.ball])
        self.assertEqual(self.spec,original)
        blocked = _select(geometry(),self.spec,[self.ball],gmsh_installed=False)
        self.assertEqual(blocked["status"],"blocked")
        self.assertIsNone(blocked["recommended"])
        self.assertNotIn("recipe",blocked)
        self.spec["mesh_intent"]["recipe"]["method"] = GMSH
        self.assertEqual(_select(geometry(),self.spec,[],gmsh_installed=False)["recommended"],FLUENT)

    def test_nonplanar_or_ambiguous_cap_and_invalid_sizes(self):
        cad = geometry()
        for prop in (dict(loops=2),dict(planar=False)):
            cad["roles"]["inflow"][0].update(prop)
            self.assertEqual(_select(cad,self.spec,[self.ball],gmsh_installed=True)["status"],"blocked")
        cad = geometry()
        cad["roles"]["outflow"] = deepcopy(cad["roles"]["inflow"])
        self.assertEqual(_select(cad,self.spec,[],gmsh_installed=True)["status"],"blocked")
        self.spec["source"]["coord_unit"] = "m"
        self.assertEqual(_select(geometry(),self.spec,[],gmsh_installed=True)["recommended"],GMSH)
        for change in (dict(center_m=[2.,0.,0.]),dict(size_m=.0002),dict(size_m=.02),
                       dict(radius_m=-1.),dict(center_m=[True,0.,0.]),dict(radius_m=float("nan"))):
            with self.assertRaises(ValueError):
                _select(geometry(),self.spec,[dict(self.ball,**change)],gmsh_installed=True)

    def test_preview_and_separate_run_recompile_against_unchanged_source(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            step = root/"duct.step"
            step.write_bytes(b"placeholder, mock CAD reader only")
            project = Path(init_project(root,"trial")["project_dir"])
            item = register_input_file(project,step,category="geometry")
            raw = source_case({k:item[k] for k in ("rel_path","sha256")})
            project_file = project/"project.json"
            project_file.write_text(json.dumps(raw))
            path = Path(init_project_run(project,run_id="first",decision="test")["run_dir"])
            balls = root/"local.json"
            balls.write_text(json.dumps([self.ball]))
            store = RunStore(path)
            old = store.verify_spec_snapshot_integrity()
            with patch("omp_platform.meshing.routing.cad_binding", return_value=geometry()), \
                    patch("omp_platform.meshing.routing.find_spec",return_value=object()):
                estimate = route_step(path,step,refinements=balls)
                self.assertEqual(estimate["recommended"],GMSH)
                self.assertNotIn("prepared",estimate)
                fresh = route_step(path,step,refinements=balls,new_run="refined")
                self.assertFalse(fresh["mesh_qualified"])
                child = RunStore(Path(fresh["prepared"]["run_dir"]))
                self.assertFalse(child.has_activated_grant())
                self.assertEqual(child.list_transactions(),[])
                new = child.verify_spec_snapshot_integrity()
                expected = deepcopy(old["spec"])
                expected["mesh_intent"].update(recipe=fresh["recipe"], backend="gmsh")
                self.assertEqual(new["spec"], expected)
                self.assertEqual(store.verify_spec_snapshot_integrity(),old)
                balls.write_text('[{"size_m":0.2,"size_m":0.1}]')
                with self.assertRaises(ValueError):
                    route_step(path,step,refinements=balls,new_run="invalid")
                self.assertFalse((project/"runs/invalid").exists())
                project_file.write_text(json.dumps(raw, indent=2))
                with self.assertRaisesRegex(ValueError,"route_source_changed"):
                    prepare_spec_snapshot(project_file,input_manifest_sha256=old["input_manifest_sha256"],
                                          mesh_derivation=dict(mesh=fresh["recipe"],route_source=fresh["origin"]))
