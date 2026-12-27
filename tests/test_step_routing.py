"""Route choice must retain explicit sizing constraints and never grant mesh access."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omp_platform.meshing.internal_flow import sst_spec
from omp_platform.meshing.routing import FLUENT, GMSH, _select, route_step
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.spec_compiler import prepare_spec_snapshot


def source_case(source):
    raw = sst_spec(source, dict(inlets=dict(inflow=1.), outlets=dict(outflow=0.), density_kg_m3=1.,
                    viscosity_pa_s=1.e-5, intensity=.05, viscosity_ratio=10., diameter_m=.2,
                    iterations=100, residual_limit=1.e-4), {},
                   resources=dict(max_cores=4, max_ram_gb=3., max_wall_seconds=600, min_free_disk_gb=1.))
    raw["source"].update(kind="step",coord_unit="mm")
    raw["mesh"] = dict(method=FLUENT, profile="internal-steady-rans", max_cells=100000,
                       min_size_m=.001, max_size_m=.02, layers=4, remaining_wall="wall",
                       tolerance=.02, first_height_m=.0001, growth=1.2,
                       selectors=dict(inflow=[dict(normal=[-1.,0.,0.])], outflow=[dict(normal=[1.,0.,0.])]))
    return raw


def geometry():
    def face(x):
        return dict(planar=True,loops=1,area_m2=.04,centroid_m=[x,0.,0.],
                    bbox_m=[[x,-.1,-.1],[x,.1,.1]])
    return dict(volume_m3=.04, roles=dict(inflow=[face(0.)],outflow=[face(1.)],
                wall=[dict(face(.5),area_m2=.8,bbox_m=[[0.,-.1,-.1],[1.,.1,.1]])]))


class StepRoute(TestCase):
    def setUp(self):
        self.spec = normalize_project(source_case(dict(rel_path="inputs/geometry/duct.step",sha256="b"*64)))[0]
        self.ball = dict(center_m=[.5,0.,0.],radius_m=.05,size_m=.005)

    def test_route_cli_config_optional_and_pair_arguments(self):
        from omp_fluent_mcp.cli_parser import build_parser
        args = build_parser().parse_args(["mesh-route", "existing"])
        self.assertIsNone(args.config_path)
        self.assertIsNone(args.new_run)
        args = build_parser().parse_args(["mesh-local-check","--plan","study.json","--plan-sha256","f"*64,
                                            "--baseline","r1","p1","g1","--refined","r2","p2","g2"])
        self.assertEqual(args.refined,[Path("r2"),Path("p2"),Path("g2")])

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
        self.spec["mesh"]["method"] = GMSH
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
                self.assertIsNone(child.get_active_grant())
                self.assertEqual(child.list_transactions(),[])
                new = child.verify_spec_snapshot_integrity()
                self.assertEqual(new["spec"],dict(old["spec"],mesh=fresh["recipe"]))
                self.assertEqual(store.verify_spec_snapshot_integrity(),old)
                balls.write_text('[{"size_m":0.2,"size_m":0.1}]')
                with self.assertRaises(ValueError):
                    route_step(path,step,refinements=balls,new_run="invalid")
                self.assertFalse((project/"runs/invalid").exists())
                project_file.write_text(json.dumps(raw, indent=2))
                with self.assertRaisesRegex(ValueError,"route_source_changed"):
                    prepare_spec_snapshot(project_file,input_manifest_sha256=old["input_manifest_sha256"],
                                          mesh_derivation=dict(mesh=fresh["recipe"],route_source=fresh["origin"]))
