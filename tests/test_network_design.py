"""Intent, grid refinement and preflight invariants for network workflow setup."""
from contextlib import nullcontext
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.store import RunStore, sha256_file
from omp_platform.studies.network_design import family, interpret, Refinement
from omp_platform.studies.workflow import canonical, digest
from omp_platform.studies.workflow_bundle import workflow

BRIEF = """请用 SST k-omega 计算三维等温不可压管网的压降和分流比。
STEP 为单一流体实体，长度单位为 mm。
密度为 998 kg/m³，动力黏度为 1e-3 Pa·s。
湍流强度为 5%，湍流黏度比为 10。
入口中心为(-0.01, -0.03, 0) m，法向流入速度为 1 m/s。
入口中心为(0.01,-0.03,0) m，法向流入速度为 2 m/s。
其余 2 个圆形端口均为出口，表压为 -12.5 Pa。"""


def settings():
    return dict(passage=dict(kind="network",tolerance_m=1e-6,layers=4,growth=1.2,
                            size_ratio=.26,rim_segments=28),
                residual_limit=.001,iterations=100,first_height_m=.00003,target_p95=.9,
                max_refinements=2,max_cells=300000,
                resources=dict(max_cores=2,max_ram_gb=5.,min_free_disk_gb=.01,max_wall_seconds=1000))


def levels():
    return [Refinement(ratio=1.4),Refinement(ratio=1.96,surface_factor=1.02)]


class DesignTests(unittest.TestCase):
    def test_explicit_si_conditions_and_pressure_sign(self):
        data = interpret(BRIEF,settings())
        self.assertEqual((data["intensity"],data["viscosity_pa_s"]),(.05,.001))
        ports = data["passage"]["ports"]
        self.assertEqual([x["speed_m_s"] for x in ports["inlets"]],[1.,2.])
        self.assertEqual(ports["outlets"]["gauge_pressure_Pa"],-12.5)
        self.assertEqual(data["passage"]["outlet_count"],2)

    def test_incomplete_or_conflicting_request_never_falls_back(self):
        for text in (BRIEF+"\n另一个出口为壁面", BRIEF.replace(" Pa·s"," cP"),
                     BRIEF.replace("三维","二维"),BRIEF.replace("5%","5"),
                     BRIEF.replace("998","NaN"), BRIEF.replace("-12.5","Inf"),
                     BRIEF.replace("-12.5","1e-500"),BRIEF.replace("-0.01","1e700"),
                     BRIEF+"\n"+BRIEF.splitlines()[-1],"\n".join(BRIEF.splitlines()[:-1])):
            with self.subTest(text=text), self.assertRaises(ValueError):
                interpret(text,settings())
        for override in (dict(intensity=.05), dict(passage={"ports":{}})):
            with self.assertRaisesRegex(ValueError,"one_source"):
                interpret(BRIEF,settings()|override)

    def test_consistent_depth_and_refinement_without_mutation(self):
        base = interpret(BRIEF,settings())
        original = deepcopy(base)
        rows = family(base,levels())
        self.assertEqual(base,original)
        self.assertEqual([r["passage"]["rim_segments"] for r in rows],[28,40,55])
        self.assertEqual(rows[-1]["passage"]["size_ratio"],.26/1.96*1.02)
        for row in rows:
            p = row["passage"]
            self.assertEqual(p["ports"],base["passage"]["ports"])
            depth = row["first_height_m"]*sum(p["growth"]**i for i in range(p["layers"]))
            self.assertAlmostEqual(depth,.00003*(1+1.2+1.44+1.728),places=15)
        for key in ("max_wall_seconds","min_free_disk_gb"):
            bad = deepcopy(base)
            del bad["resources"][key]
            with self.assertRaisesRegex(ValueError,"limits"):
                family(bad,levels())

    def test_grid_family_rejects_ambiguity_and_out_of_range_levels(self):
        base = interpret(BRIEF,settings())
        for row in (Refinement(ratio=1.01),Refinement(ratio=1.8,surface_factor=2.),Refinement(ratio=100.)):
            with self.assertRaises(ValueError):
                family(base,levels()[:1]+[row])
        for bad in ({"intensity":True},{"density_kg_m3":0.},{"viscosity_pa_s":float("nan")}):
            with self.assertRaises(ValueError):
                family(base|bad,levels())


class BuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.task = self.root/"task.md"
        self.task.write_text(BRIEF,encoding="utf8")
        self.step = self.root/"domain.step"
        self.step.write_text("requires native STEP audit",encoding="ascii")
        cfg = self.root/"mesh.json"
        cfg.write_bytes(canonical(settings()))
        def src(p):
            return dict(path=p.name,sha256=sha256_file(p))
        self.index = dict(version=1,role="development",interpretation="engineering_zh",
                          step=src(self.step),prompt=src(self.task),settings=src(cfg),
                          refinements=[r.model_dump() for r in levels()])
        self.dest = self.root/"sample"

    def call(self,action="design",**kwargs):
        req = self.root/"design.json"
        req.write_bytes(canonical(self.index))
        return workflow(action,req,root=self.root,request_sha256=sha256_file(req),**kwargs)

    def test_no_blind_no_unregistered_inputs_no_release(self):
        original = deepcopy(self.index)
        for changes in (dict(interpretation="archived_controls"),dict(role="blind"),dict(version=True),
                        dict(prompt=dict(original["prompt"],path="../task.md")),
                        dict(prompt=dict(original["prompt"],sha256="1"*64))):
            self.index = original|changes
            with self.assertRaises(ValueError):
                self.call()
        self.index = original
        with self.assertRaisesRegex(ValueError,"setup_arguments"):
            self.call(release=self.root/"forbidden")
        self.task.write_text("changed",encoding="utf8")
        with self.assertRaisesRegex(ValueError,"source_changed"):
            self.call()
        self.assertFalse(self.dest.exists())

    def test_no_build_without_matching_pin_and_new_destination(self):
        with patch("omp_platform.studies.network_design.recognize_ports",
                   return_value=dict(step_sha256=self.index["step"]["sha256"])):
            with self.assertRaisesRegex(ValueError,"design_changed"):
                self.call("build",output=self.dest,plan_sha256="0"*64)
            self.assertFalse(self.dest.exists())
            pin = self.call()["plan_sha256"]
            self.dest.mkdir()
            for path in (self.dest,self.root/"inputs",self.root.parent/"other"):
                with self.assertRaises(ValueError):
                    self.call("build",output=path,plan_sha256=pin)

    def test_partial_build_never_publishes_campaign(self):
        with patch("omp_platform.studies.network_design.recognize_ports",
                   return_value=dict(step_sha256=self.index["step"]["sha256"])), \
             patch("omp_platform.studies.network_build.workstation_slot",return_value=nullcontext()), \
             patch("omp_platform.studies.network_build.check_budget"), \
             patch("omp_platform.studies.network_build.prepare_project",side_effect=ValueError("bad_mesh")):
            pin = self.call()["plan_sha256"]
            with self.assertRaisesRegex(ValueError,"bad_mesh"):
                self.call("build",output=self.dest,plan_sha256=pin)
            self.assertTrue((self.dest/"design.json").is_file())
            self.assertFalse((self.dest/"campaign.json").exists())

    @unittest.skipUnless(importlib.util.find_spec("gmsh"),"Gmsh unavailable")
    def test_si_request_through_real_step_and_three_frozen_runs(self):
        import gmsh
        gmsh.initialize(readConfigFiles=False,interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal",0)
            model = gmsh.model
            model.add("test")
            occ = model.occ
            central = occ.addCylinder(0,0,0,60,0,0,22)
            pipes = [(3,occ.addCylinder(x,y,0,30,0,0,7)) for x in (-30,60) for y in (-10,10)]
            shape,_ = occ.fuse([(3,central)],pipes)
            import math
            occ.rotate(shape,0,0,0,0,0,1,math.pi/2)
            occ.synchronize()
            gmsh.write(str(self.step))
        finally:
            gmsh.finalize()
        self.index["step"]["sha256"] = sha256_file(self.step)
        d = self.call()
        self.assertEqual(digest(d["plan"]),d["plan_sha256"])
        with patch("omp_platform.studies.network_build.workstation_slot",return_value=nullcontext()), \
             patch("omp_platform.studies.network_build.check_budget"):
            result = self.call("build",output=self.dest,plan_sha256=d["plan_sha256"])
        self.assertEqual(result["physical_verdict"],"UNKNOWN")
        self.assertEqual(result["next_action"],"mesh-check")
        self.assertEqual(result["campaign_sha256"],sha256_file(self.dest/"campaign.json"))
        self.assertEqual(len(result["frozen"]),3)
        link = result["campaign"]["design"]
        self.assertEqual(sha256_file(self.root/link["path"]),d["plan_sha256"])
        self.assertEqual(link["sha256"],d["plan_sha256"])
        self.assertEqual(link["snapshots"],[r["snapshot_sha256"] for r in result["frozen"]])
        self.assertEqual(len({r["mesh_sha256"] for r in result["frozen"]}),3)
        for member,record in zip(result["campaign"]["grids"],result["frozen"],strict=True):
            run = RunStore(self.root/member["mesh"])
            self.assertFalse(run.get_active_grant())
            self.assertFalse(run.get_kv("solve_job"))
            self.assertFalse((self.root/member["native"]).exists())
            anchor = run.verify_spec_snapshot_integrity()
            self.assertEqual(record["snapshot_sha256"],anchor["snapshot_file_sha256"])
            self.assertEqual(anchor["spec"]["resource_limits"]["max_cores"],2)
            inputs = run.run_dir.parent.parent/"inputs"
            self.assertEqual(sha256_file(inputs/"prompts/task.md"),sha256_file(self.task))
            data = json.loads((inputs/"reference/discretization.json").read_bytes())
            self.assertEqual(data["recipe"]["outlets"],dict(exit0=-12.5,exit1=-12.5))
