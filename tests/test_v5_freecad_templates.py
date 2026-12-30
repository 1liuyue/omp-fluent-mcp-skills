"""Phase C4 behaviour at the file, process, promotion and IR boundaries."""
from copy import deepcopy
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4
import xml.etree.ElementTree as ET

import psutil
from pydantic import ValidationError

from omp_platform.geometry.dimension_audit import (
    audit_draft_dimensions, handoff_promoted_geometry_to_mesh_intent,
)
from omp_platform.geometry.parametric_templates import (
    CircularPipe, ConcentricCHT, EnclosureWithObstacle, RectangularDuct, StepChannel,
    compile_domain_plan, generate_geometry_draft, probe_freecad_capability,
)
from omp_platform.geometry.step_audit import audit_step_file
from omp_platform.ir.mesh_intent import MeshIntentSpec
from omp_platform.ir.schema import SourceSpec
from omp_platform.project.manager import ProjectError, init_project, promote_geometry
from omp_platform.security import build_minimal_env
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


class Templates(unittest.TestCase):
    def test_si_identity_and_immutable_plan(self):
        plan = RectangularDuct(unit="mm", length=2000, height=500, depth=250).compile()
        other = compile_domain_plan("rectangular_duct", depth=.25, height=.5, length=2.)
        self.assertEqual(plan.expected_extents_m, (2., .5, .25))
        self.assertEqual(plan.expected_volume_m3, .25)
        self.assertEqual(plan.expected_ports[0].area_m2, .125)
        self.assertEqual(plan.coord_unit, "m")
        self.assertEqual(plan.plan_digest, other.plan_digest)
        self.assertRegex(plan.plan_digest, "^[0-9a-f]{64}$")
        self.assertNotEqual(plan.plan_digest, RectangularDuct(length=1, height=.5, depth=.25).compile().plan_digest)
        payload = plan.worker_payload
        self.assertEqual(json.loads(json.dumps(payload, allow_nan=False)), payload)
        payload["parameters_m"]["length"] = 100
        self.assertEqual(plan.parameters_m["length"], 2.)
        with self.assertRaises(ValidationError):
            plan.expected_ports[0].area_m2 = 10.
        pipe = CircularPipe(unit="in", diameter=2, length=3).compile()
        self.assertAlmostEqual(pipe.expected_volume_m3, math.pi * .0254**2 * .0762)
        self.assertEqual(pipe.expected_extents_m[1:], (.0508, .0508))

    def test_step_expansion_contraction_and_obstacle(self):
        for a, b in [(2., 4.), (4., 2.)]:
            plan = StepChannel(dimension=2, upstream_length=1, downstream_length=3,
                               inlet_height=a, outlet_height=b).compile()
            self.assertEqual(plan.expected_area_m2, a + 3*b)
            self.assertEqual(plan.expected_extents_m, (4., 4., 0.))
            self.assertEqual([p.area_m2 for p in plan.expected_ports], [a, b])
            self.assertEqual(StepChannel(depth=2, **plan.parameters_m).compile().expected_volume_m3, 2*(a+3*b))
        base = dict(length=4, height=4, center_x=2, center_y=2, size=2)
        circle = EnclosureWithObstacle(dimension=2, shape="circle", **base).compile()
        self.assertAlmostEqual(circle.expected_area_m2, 16 - math.pi)
        solid = dict(**base, shape="square", depth=4, center_z=2, obstacle_depth=2)
        self.assertEqual(EnclosureWithObstacle(**solid).compile().expected_volume_m3, 56.)
        for key in ("center_x", "center_y", "center_z"):
            for value in (.5, 1, 3, 3.5):
                with self.subTest(key=key, value=value), self.assertRaises(ValidationError):
                    EnclosureWithObstacle(**{**solid, key: value})

    def test_cht_and_invalid_dimensions(self):
        plan = ConcentricCHT(length=2, inner_diameter=2, outer_diameter=4).compile()
        self.assertEqual([r.role for r in plan.expected_regions], ["fluid", "solid"])
        self.assertAlmostEqual(plan.expected_regions[0].volume_m3, 2*math.pi)
        self.assertAlmostEqual(plan.expected_regions[1].volume_m3, 6*math.pi)
        interface = plan.expected_ports[-1]
        self.assertEqual(interface.role, "shared_interface")
        self.assertAlmostEqual(interface.area_m2, 4*math.pi)
        for diameter in (2, 3):
            with self.assertRaises(ValidationError):
                ConcentricCHT(length=2, inner_diameter=diameter, outer_diameter=2)
        for value in (0, -1, math.nan, math.inf, -math.inf, True):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                CircularPipe(length=value, diameter=1)
        for kw in (dict(unit="cm"), dict(extra=1), dict(depth=2), dict(dimension=3)):
            with self.assertRaises(ValidationError):
                compile_domain_plan("rectangular_duct", **{**dict(dimension=2, height=1, length=1), **kw})
        with self.assertRaises(ValidationError):
            StepChannel(upstream_length=1, downstream_length=2, inlet_height=1, outlet_height=1, depth=1)


# The substitute is only ever selected explicitly. Reimport the STEP before
# measuring it, without consuming any expected quantities from the plan.
_OCC_WORKER = """
import json, os, sys
from pathlib import Path
import gmsh

assert "OMP_PRIVATE_TEST" not in os.environ and "PYTHONPATH" not in os.environ
job = json.loads(Path(sys.argv[-1]).read_bytes())
assert job["coord_unit"] == "m"
cht = job["template_id"] == "concentric_cht"
p = {k:v*1000 for k,v in job["parameters_m"].items()}
dim = job["dimension"]
gmsh.initialize()
occ = gmsh.model.occ
if cht:
    fluid = occ.addCylinder(0,0,0,p["length"],0,0,p["inner_diameter"]/2)
    outer = occ.addCylinder(0,0,0,p["length"],0,0,p["outer_diameter"]/2)
    occ.cut([(3,outer)],[(3,fluid)],removeTool=False)
elif dim == 3:
    occ.addBox(0,0,0,p["length"],p["height"],p["depth"])
else:
    occ.addRectangle(0,0,0,p["length"],p["height"])
occ.synchronize()
gmsh.write(job["output_step"])
gmsh.clear()
occ.importShapes(job["output_step"])
occ.synchronize()
bodies = gmsh.model.getEntities(dim)
bounds = gmsh.model.getBoundingBox(-1,-1)
extent = [(bounds[i+3]-bounds[i])/1000 for i in range(3)]
ports, features = {}, {}
surfaces = gmsh.model.getEntities(dim-1)
if cht:
    # Identify the pipe by its smaller number of faces, independent of STEP order.
    fluid, solid = sorted(bodies,key=lambda b:len(gmsh.model.getBoundary([b])))
    surfaces = gmsh.model.getBoundary([fluid],oriented=False)
    features["region_volumes_m3"] = dict(fluid=occ.getMass(*fluid)*1e-9,solid=occ.getMass(*solid)*1e-9)
for d,t in surfaces:
    if cht and gmsh.model.getType(d,t) == "Cylinder":
        ports["fluid_solid"] = dict(area_m2=occ.getMass(d,t)*1e-6, normal="radial")
        box = occ.getBoundingBox(d,t)
        features["dimensions_m"] = dict(inner_diameter=(box[4]-box[1])/1000)
        continue
    x = occ.getCenterOfMass(d,t)[0]
    if abs(x-bounds[0]) < 1e-5 or abs(x-bounds[3]) < 1e-5:
        inlet = abs(x-bounds[0]) < 1e-5
        normal = gmsh.model.getNormal(t,[0.,0.]).tolist() if dim==3 else [-1 if inlet else 1,0,0]
        ports["inlet" if inlet else "outlet"] = dict(area_m2=occ.getMass(d,t)*(.001**d), normal=normal)
features.update(extent_m=extent, region_count=len(bodies), ports=ports)
features["volume_m3" if dim==3 else "area_m2"] = sum(occ.getMass(*b) for b in bodies)*(.001**dim)
Path(sys.argv[1]).write_text(json.dumps(features))
gmsh.finalize()
"""


class _Project(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(init_project(temp.name, uuid4().hex)["project_dir"])
        self.work = self.root / "work/geometry"
        self.plan = RectangularDuct(length=2, height=.5, depth=.25).compile()


class Workspace(_Project):
    def test_reject_link_into_inputs(self):
        link = self.work
        link.rmdir()  # Empty directory from this test's init_project.
        target = self.root / "inputs/geometry"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            generate_geometry_draft(self.plan, self.root, executable=sys.executable, worker_args=[])
        self.assertEqual(list(target.iterdir()), [])

    def test_unavailable(self):
        with patch.dict(os.environ, {"PATH": ""}):
            probe = probe_freecad_capability()
            self.assertFalse(probe.available)
            self.assertEqual(probe.status, "unavailable")
            self.assertIs(probe.verdict, Verdict.UNKNOWN)
            self.assertEqual(probe.reason, "freecadcmd_not_found")
            with self.assertRaises(ValidationError):
                probe.available = True
        result = generate_geometry_draft(self.plan, self.root, executable=self.work / "missing")
        self.assertEqual(result.status, "unavailable")
        self.assertIs(result.verdict, Verdict.UNKNOWN)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_timeout_reaps_descendants_and_draft(self):
        script = self.work / "slow.py"
        script.write_text("""
from pathlib import Path
import sys, time, subprocess, json
args = Path(sys.argv[1])
if len(sys.argv) > 2:
    job = json.loads(Path(sys.argv[-1]).read_bytes())
    Path(job["output_step"]).write_bytes(b"partial")
    child = subprocess.Popen([sys.executable,__file__,str(args)],env=json.loads(args.read_bytes()))
    args.write_text(str(child.pid))
time.sleep(30)
""")
        marker = self.work / "child"
        marker.write_text(json.dumps(build_minimal_env()))
        result = generate_geometry_draft(self.plan, self.root, executable=sys.executable,
                                         worker_args=[script, marker], timeout_s=2.)
        self.assertEqual(result.reason, "freecad_timeout")
        self.assertIs(result.verdict, Verdict.FAIL)
        pid = int(marker.read_text())
        try:
            psutil.Process(pid).wait(timeout=3)
        except psutil.NoSuchProcess:
            pass
        self.assertEqual(set(self.work.iterdir()), {script, marker})

    def test_path_guard_and_invalid_step(self):
        script = self.work / "invalid.py"
        script.write_text("""
from pathlib import Path
import json, sys
Path(json.loads(Path(sys.argv[-1]).read_bytes())["output_step"]).write_bytes(b"not STEP")
""")
        options = dict(executable=sys.executable, worker_args=[script])
        result = generate_geometry_draft(self.plan, self.root, **options)
        self.assertEqual(result.reason, "invalid_geometry_draft")
        self.assertEqual(list(self.work.iterdir()), [script])
        with self.assertRaises(ValueError):
            generate_geometry_draft(self.plan, self.root / "inputs", **options)
        with self.assertRaises(ValueError):
            generate_geometry_draft(self.plan, self.root / "work/..", **options)


@unittest.skipUnless(importlib.util.find_spec("gmsh"), "requires optional Gmsh OCC")
class Promotion(_Project):
    def generate(self, planar=False):
        if planar:
            self.plan = RectangularDuct(dimension=2, length=2, height=.5).compile()
        worker = self.work / "occ.py"
        worker.write_text(_OCC_WORKER)
        features = self.work / "measured.json"
        self.options = dict(executable=sys.executable, worker_args=[worker, features])
        with patch.dict(os.environ, {"OMP_PRIVATE_TEST": "must-not-inherit"}):
            result = generate_geometry_draft(self.plan, self.root, **self.options)
        self.assertEqual(result.status, "generated", result)
        self.draft = result.draft_path
        self.assertEqual(self.draft.parent, self.work)
        self.assertEqual(result.draft_sha256, hashlib.sha256(self.draft.read_bytes()).hexdigest())
        self.assertEqual(audit_step_file(self.draft)["length_unit"], "mm")
        self.assertEqual(list((self.root / "inputs/geometry").iterdir()), [])
        self.features = json.loads(features.read_bytes())
        self.check = self.work / "dimension-check.json"
        self.sheet = self.work / "dimensions.svg"

    def audit(self):
        return audit_draft_dimensions(self.plan, self.draft, self.features,
                                      output_check_path=self.check, svg_sheet_path=self.sheet)

    def promote(self):
        return promote_geometry(self.root, self.draft, dimension_check_path=self.check, operator="operator")

    def sign_and_promote(self):
        record = json.loads(self.check.read_bytes())
        record["human_signoff"] = dict(approved=True, reviewer="reviewer")
        self.check.write_text(json.dumps(record))
        return self.promote()

    def test_double_signoff_and_mesh_binding(self):
        self.generate()
        with self.assertRaises(FileExistsError):
            generate_geometry_draft(self.plan, self.root, **self.options)
        record = self.audit()
        self.assertIs(record["verdict"], MECHANICAL_MAX_VERDICT)
        self.assertEqual(record["human_signoff"], dict(approved=False, reviewer=""))
        self.assertEqual(record["ai_check"]["status"], "verified")
        svg = self.sheet.read_bytes()
        labels = list(ET.fromstring(svg).itertext())
        for label in ("Expected", "Measured", "Delta", "Tolerance", "PASS", "depth_m"):
            self.assertIn(label, labels)
        self.assertIn(record["draft_sha256"], svg.decode())
        self.audit()
        self.assertEqual(svg, self.sheet.read_bytes())
        with self.assertRaises(ProjectError) as exc:
            self.promote()
        self.assertEqual(exc.exception.code, "signoff_incomplete")
        promotion = self.sign_and_promote()
        with self.assertRaises(ProjectError) as exc:
            self.promote()
        self.assertEqual(exc.exception.code, "immutable_input_exists")
        handoff = handoff_promoted_geometry_to_mesh_intent(
            self.root, promotion, self.plan, sizing=dict(min_size_m=.001, max_size_m=.01),
            boundary_layers=[dict(walls=["wall"], first_height_m=.001, layers=3, growth_rate=1.2)],
            native_meshing_ops=[dict(stage="surface", path="quality", value=1)],
        )
        self.assertIsInstance(handoff.source, SourceSpec)
        self.assertEqual(handoff.source.kind, "cad")
        self.assertEqual(handoff.source.dimension, 3)
        self.assertEqual(handoff.source.coord_unit, "mm")
        self.assertEqual(handoff.source.sha256, record["draft_sha256"])
        self.assertEqual(handoff.source.rel_path, "inputs/geometry/" + self.draft.name)
        self.assertEqual(handoff.plan_digest, self.plan.plan_digest)
        intent = handoff.mesh_intent
        self.assertIsInstance(intent, MeshIntentSpec)
        self.assertEqual(intent.domain_extraction, "direct_fluid")
        self.assertEqual(intent.region_rules[0].action, "fluid")
        self.assertEqual(intent.sizing.min_size_m, .001)
        self.assertEqual(intent.boundary_layers[0].layers, 3)
        self.assertEqual(intent.native_meshing_ops[0].stage, "surface")
        intent.region_rules.clear()
        self.assertEqual(len(handoff.mesh_intent.region_rules), 1)

    def test_planar_readback_and_rejected_work_path(self):
        self.generate(planar=True)
        self.assertEqual(self.audit()["ai_check"]["status"], "verified")
        entry = self.sign_and_promote()["entry"]
        source = handoff_promoted_geometry_to_mesh_intent(self.root, entry, self.plan).source
        self.assertEqual(source.two_dim_space, "planar")
        self.assertEqual(source.integral_scale, 1.)
        for path in (entry["draft_rel_path"], "inputs/geometry/../../" + entry["draft_rel_path"]):
            with self.assertRaises(ValueError):
                handoff_promoted_geometry_to_mesh_intent(self.root, dict(entry, rel_path=path), self.plan)

    def test_recheck_signed_record_even_with_matching_hashes(self):
        self.generate()
        self.audit()
        entry = self.sign_and_promote()["entry"]
        manifest = self.root / "inputs/input_manifest.json"
        signed = json.loads(self.check.read_bytes())
        for bad in (dict(human_signoff=dict(approved=1, reviewer="reviewer")),
                    dict(human_signoff=dict(approved=True, reviewer=" ")),
                    dict(ai_check=dict(status="failed"))):
            self.check.write_text(json.dumps({**signed, **bad}))
            entry["dimension_check_sha256"] = hashlib.sha256(self.check.read_bytes()).hexdigest()
            manifest.write_text(json.dumps(dict(entries=[entry])))
            with self.assertRaisesRegex(ValueError, "signoff_incomplete"):
                handoff_promoted_geometry_to_mesh_intent(self.root, entry, self.plan)

    def test_shared_interface_and_two_region_handoff(self):
        self.plan = ConcentricCHT(length=2, inner_diameter=.5, outer_diameter=.75).compile()
        self.generate()
        for key in ("region_volumes_m3", "dimensions_m"):
            bad = dict(self.features, **{key: {}})
            self.assertIs(audit_draft_dimensions(self.plan, self.draft, bad)["verdict"], Verdict.FAIL)
        bad = deepcopy(self.features)
        bad["ports"]["fluid_solid"]["normal"] = [1, 0, 0]
        self.assertIs(audit_draft_dimensions(self.plan, self.draft, bad)["verdict"], Verdict.FAIL)
        self.assertEqual(self.audit()["ai_check"]["status"], "verified", self.features)
        handoff = handoff_promoted_geometry_to_mesh_intent(self.root, self.sign_and_promote(), self.plan)
        self.assertEqual(handoff.mesh_intent.domain_extraction, "multi_region_assembly")
        self.assertEqual([r.action for r in handoff.mesh_intent.region_rules], ["fluid", "solid"])

    def test_missing_invalid_and_unknown_units(self):
        self.generate()
        absent = audit_draft_dimensions(self.plan, self.draft, None)
        self.assertIs(absent["verdict"], Verdict.UNKNOWN)
        self.assertEqual(absent["ai_check"]["status"], "incomplete")
        for update in (dict(extent_m=[2., .5]), dict(extent_m=[2., .5, .24]), dict(volume_m3=math.nan),
                       dict(volume_m3=math.inf), dict(region_count=2), dict(ports={}), dict(coord_unit="unknown"),
                       dict(draft_sha256="0"*64), dict(volume_m3=None)):
            with self.subTest(update=update):
                record = audit_draft_dimensions(self.plan, self.draft, {**self.features, **update})
                self.assertIs(record["verdict"], Verdict.FAIL)
                self.assertEqual(record["ai_check"]["status"], "failed")
        original = deepcopy(self.features)
        self.features["ports"]["outlet"]["normal"] = [-1, 0, 0]
        self.assertIs(self.audit()["verdict"], Verdict.FAIL)
        self.assertIn("FAIL", self.sheet.read_text())
        with self.assertRaises(ProjectError) as exc:
            self.sign_and_promote()
        self.assertEqual(exc.exception.code, "signoff_incomplete")
        self.features = original
        self.draft.write_bytes(self.draft.read_bytes().replace(b".METRE.", b".UNSPECIFIED."))
        self.assertEqual(audit_step_file(self.draft)["length_unit"], "unknown")
        self.assertIs(self.audit()["verdict"], Verdict.FAIL)
        with self.assertRaises(ValueError):
            audit_draft_dimensions(self.plan, self.draft, original,
                                   output_check_path=self.root / "inputs/geometry/invalid.json")

    def test_tampering_each_link(self):
        self.generate()
        self.audit()
        entry = self.sign_and_promote()["entry"]
        wrong = RectangularDuct(length=1, height=.5, depth=.25).compile()

        def reject(plan):
            with self.assertRaisesRegex(ValueError, "PROMOTED_GEOMETRY_HASH_MISMATCH"):
                handoff_promoted_geometry_to_mesh_intent(self.root, entry, plan)

        reject(wrong)
        for path in (self.check, self.root / entry["rel_path"]):
            original = path.read_bytes()
            path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            reject(self.plan)
            path.write_bytes(original)
        manifest = self.root / "inputs/input_manifest.json"
        original = manifest.read_bytes()
        changed = original.replace(entry["dimension_check_sha256"].encode(), b"0"*64)
        manifest.write_bytes(changed)
        reject(self.plan)
        manifest.write_bytes(original)
        (self.root / "inputs/inputs_manifest.json").write_bytes(changed)
        reject(self.plan)
