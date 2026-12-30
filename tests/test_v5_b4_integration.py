"""B4 public CLI contracts and offline geometry-to-figure lineage."""
from contextlib import redirect_stdout
from dataclasses import asdict
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import h5py
import numpy as np
from PIL import Image

from omp_fluent_mcp.cli import main
from omp_platform.geometry import (RectangularDuct, audit_draft_dimensions, generate_geometry_draft,
                                   handoff_promoted_geometry_to_mesh_intent)
from omp_platform.ir import compile_case_graph
from omp_platform.project.manager import init_project, promote_geometry, register_input_file
from omp_platform.store import RunStore, sha256_file
from omp_platform.studies import StudyDAG, StudyNode
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from omp_platform.viz import figure_audit, compile_viz, VizSpec
from scripts.smoke_v5_fluent242 import channel_spec
from tests.test_v5_freecad_templates import _OCC_WORKER
from tests.test_v5_postop_dag import fixture, node, shard, zones
from tests.test_v5_udf_sandbox import SOURCE
from tests.workstation import isolated_workstation


def spec(entry):
    raw = channel_spec(entry, [])
    del raw["boundary_defaults"]
    raw["boundaries"]["sides"] = dict(kind="wall", zone="walls")
    return raw


class Integration(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(isolated_workstation(self.root))

    def call(self, *args, code=0):
        out = io.StringIO()
        with redirect_stdout(out):
            actual = main(list(map(str, args)))
        self.assertEqual(actual, code, out.getvalue()[:1200])
        result = json.loads(out.getvalue())
        self.assertIsInstance(result, dict)
        if code:
            self.assertNotEqual(result.get("verdict"), MECHANICAL_MAX_VERDICT)
        return result

    def save(self, name, doc):
        path = self.root/name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_intake_and_freeze(self):
        source = self.root/"part.fmd"
        source.write_bytes(b"opaque")
        found = self.call("discover", source)
        self.assertEqual(found["sha256"], sha256_file(source))
        self.assertIn("cad_native_kernel_required", found["missing_facts"])
        self.call("discover", self.root/"missing.step", code=1)
        project = self.root/"case"
        mesh_path = self.root/"domain.msh"
        from scripts.smoke_v5_fluent242 import make_mesh
        make_mesh(mesh_path)
        raw = spec(register_input_file(project, mesh_path))
        run = project/"runs"/"draft"
        store = RunStore(run)
        store.init_run(run_id="draft", decision="offline")
        self.save("case/project.json", raw)
        first = self.call("compose", run, "--patch", self.save("part.json", dict(title=raw["title"])))
        self.assertFalse(first["ready_to_compile"])
        self.assertIn("confirmed", first["missing_facts"])
        self.call("compose", run, "--patch", self.save("empty.json", {}), "--freeze", code=1)
        self.assertFalse((run/"input/spec-snapshot.json").exists())
        result = self.call("compose", run, "--patch",
                           self.save("rest.json", {k: v for k, v in raw.items() if k != "title"}), "--freeze")
        self.assertEqual(result["draft"], raw)
        self.assertTrue(store.verify_spec_snapshot_integrity()["anchored"])
        self.assertEqual(result["snapshot_file_sha256"], sha256_file(run/"input/spec-snapshot.json"))

    def test_udf_barriers(self):
        path = self.root/"work/udf/heat.c"
        path.parent.mkdir(parents=True)
        path.write_bytes(SOURCE.encode())
        audited = self.call("udf-check", path, "--preprocess")
        self.assertEqual(audited["verdict"], MECHANICAL_MAX_VERDICT)
        self.call("promote-udf", self.root, path, "--hook", "bad:DEFINE_SOURCE:gas", code=1)
        promoted = self.call("promote-udf", self.root, path, "--hook", "heat:DEFINE_SOURCE:gas")
        self.assertEqual(promoted["expanded_sha256"], audited["expanded_sha256"])
        binary = Path(promoted["binary_path"])
        self.assertTrue(binary.is_relative_to(self.root/"inputs/udf"))
        self.assertEqual(sha256_file(binary), promoted["binary_sha256"])
        self.assertEqual(self.call("udf-check", binary, code=1)["verdict"], Verdict.FAIL)

    def test_offline_micro(self):
        raw = spec(dict(rel_path="inputs/geometry/grid.msh", sha256="a"*64))
        cache = self.root/"cache.sqlite"
        result = self.call("micro-qualify", self.save("graph.json", raw), "--cache", cache)
        self.assertEqual(result["template"], "single_fluid_3d")
        self.assertFalse(result["cache_hit"])
        self.assertIsNone(result["receipt"])
        self.assertFalse(cache.exists())
        self.call("micro-qualify", self.save("bad.json", {}), "--cache", cache, code=1)

    def test_online_mismatch(self):
        case = self.root/"final.cas.h5"
        fixture(case, self.root/"final.dat.h5")
        ops = self.save("ops.json", dict(p=node(target=dict(kind="region", role="volume"))))
        for value, expected, code in [(10., MECHANICAL_MAX_VERDICT, 0), (11., Verdict.FAIL, 1)]:
            result = self.call("post", case, "--ops", ops, "--online", self.save("online.json", dict(p=value)),
                               code=code)
            self.assertEqual(result["cross_check"]["overall_verdict"], expected)

    def test_geometry_to_figure(self):
        project = Path(init_project(self.root, "smoke")["project_dir"])
        work = project/"work/geometry"
        plan = RectangularDuct(length=2., height=.5, depth=.25).compile()
        worker = work/"occ.py"
        worker.write_text(_OCC_WORKER)
        features, check = work/"features.json", work/"check.json"
        draft = generate_geometry_draft(plan, project, executable=sys.executable, worker_args=[worker, features])
        measurements = json.loads(features.read_bytes())
        audit_draft_dimensions(plan, draft.draft_path, measurements,
                               output_check_path=check, svg_sheet_path=work/"sheet.svg")
        signed = json.loads(check.read_bytes())
        self.assertEqual(signed["ai_check"]["status"], "verified")
        signed["human_signoff"] = dict(approved=True, reviewer="test fixture")
        check.write_text(json.dumps(signed))
        promotion = promote_geometry(project, draft.draft_path, dimension_check_path=check, operator="fixture")
        handoff = handoff_promoted_geometry_to_mesh_intent(
            project, promotion, plan, backend="gmsh", sizing=dict(min_size_m=.01, max_size_m=.18))
        doc = dict(source=handoff.source.model_dump(exclude_none=True),
                   mesh_intent=handoff.mesh_intent.model_dump(exclude_none=True),
                   topology=dict(regions=dict(core=dict(zone="volume", kind="fluid"))))
        mesh = self.call("mesh", self.save("smoke/domain.json", doc), "--out", work)
        self.assertAlmostEqual(mesh["measures"]["volume"], .25, places=5)
        self.assertGreater(mesh["cells"], 20)
        doc["mesh_intent"]["native_meshing_ops"] = [dict(stage="surface", path="quality", value=0)]
        self.call("mesh", self.save("unsafe.json", doc), code=1)
        entry = register_input_file(project, mesh["mesh_path"])
        raw = spec(entry)
        grid = json.loads(Path(mesh["mesh_path"]).read_bytes())
        raw["boundaries"] = {}
        for zone, triangles in grid["boundaries"].items():
            x = np.array([grid["nodes"][str(i)][0] for triangle in triangles for i in triangle])
            if np.allclose(x, 0.):
                raw["boundaries"]["supply"] = dict(kind="velocity-inlet", direction="normal-scalar",
                                                   zone=zone, values=dict(velocity=1.))
            elif np.allclose(x, plan.expected_extents_m[0]):
                raw["boundaries"]["exit"] = dict(kind="pressure-outlet", zone=zone, values=dict(pressure=0.))
            else:
                raw["boundaries"][zone] = dict(kind="wall", zone=zone)
        inventory = {v["zone"]: v["kind"] for v in raw["boundaries"].values()}
        self.assertEqual(set(inventory), set(grid["boundaries"]))
        base = compile_case_graph(raw, discovered_zones=inventory)
        patch = [dict(op="replace", path="/boundaries/supply/values/velocity", value=2.)]
        dag = StudyDAG("study", raw, [StudyNode("DP0"), StudyNode("DP1", patch, "DP0")])
        path = self.save("dag.json", asdict(dag))
        db = project/"studies/study/.evidence/state.db"
        result = self.call("study-dag", "plan", path, "--store", db)
        self.assertEqual(result["order"], ["DP0", "DP1"])
        self.assertEqual(result["warmstart"]["DP1"]["mode"], "direct_case_data")
        self.assertNotEqual(result["warmstart"]["DP1"]["physical_sha256"], base["physical_sha256"])
        pending = self.call("study-dag", "evaluate", path, "--store", db, code=1)
        self.assertEqual(pending["pending_nodes"], 2)
        complete = [dict(node_id=name, status="completed") for name in result["order"]]
        summary = self.call("study-dag", "evaluate", self.save("results.json", dict(asdict(dag), results=complete)))
        self.assertEqual(summary["verdict"], MECHANICAL_MAX_VERDICT)
        self.call("study-dag", "plan", self.save("empty.json", dict(asdict(dag), nodes=[])), code=1)
        self.assertEqual(len(dag.read_nodes(project)), 2)
        self.assertFalse(list(db.parent.parent.rglob("mesh.json")))
        centers = np.array([[grid["nodes"][str(n)] for n in cell] for cell in grid["cells"]["volume"]]).mean(axis=1)
        fields = {}
        # Analytic offline CFF fixture sampled at the newly generated tetrahedron centers.
        for name, item in dag.preflight().items():
            frozen = item["snapshot"]["spec"]
            self.assertEqual(frozen["source"]["sha256"], mesh["sha256"])
            speed = frozen["expanded_boundaries"]["supply"]["values"]["velocity"]
            with h5py.File(work/f"{name}.cas.h5", "w") as file:
                group = file.create_group("meshes/1")
                group.attrs.update(dimension=3, cellCount=len(centers))
                zones(group, "cells", ["volume"], [len(centers)])
            with h5py.File(work/f"{name}.dat.h5", "w") as file:
                shard(file, "results/1/phase-1/cells/SV_P/1", speed**2 * centers[:, 0])
            obs = dict(p=node(op="sample"), peak=node(op="max", depends_on=["p"]))
            ops = self.save("ops.json", dict(spec=frozen, observations=obs))
            samples = self.call("post", work/f"{name}.dat.h5", "--ops", ops)["observations"]
            self.assertAlmostEqual(samples["peak"], max(samples["p"]))
            fields[name] = dict(p=dict(pressure=dict(unit="Pa", values=samples["p"], points_m=centers.tolist())))
        self.assertAlmostEqual(max(fields["DP1"]["p"]["pressure"]["values"]),
                               4*max(fields["DP0"]["p"]["pressure"]["values"]))
        self.render_pair(fields)

    def render_pair(self, fields):
        refs = [dict(run_id=name, observation_id="p", field_id="pressure", unit="Pa") for name in fields]
        panels = [dict(panel_id=f"p{i}", renderer_id="histogram", sources=[ref], slot=dict(row=0, col=i))
                  for i, ref in enumerate(refs)]
        doc = dict(layout=dict(cols=2, width_pt=576, height_pt=240, dpi=600), panels=panels)
        path = self.save("viz.json", dict(doc, fields=fields))
        result = self.call("render", path, "--out", self.root)
        with Image.open(result["image_path"]) as image:
            self.assertEqual(image.size, (4800, 2000))
        plan = compile_viz(VizSpec.model_validate(doc), lambda ref: fields[ref.run_id]["p"]["pressure"])
        qc = figure_audit(plan, result["manifest_path"], result["manifest_sha256"])
        self.assertEqual(qc["verdict"], MECHANICAL_MAX_VERDICT)
        self.assertEqual(len(qc["content"]), 2)
        doc["layout"]["font_pt"] = 2
        bad = self.save("unsafe.json", dict(doc, fields=fields))
        self.call("render", bad, "--out", self.root/"bad", code=1)
        self.assertFalse((self.root/"bad/figure").exists())

    def spatial_spec(self):
        ref = dict(run_id="r", field_id="p", observation_id="cut", unit="Pa")
        field = dict(unit="Pa", values=[1., 2., 3.], points_m=[[0., 0.], [1., 0.], [0., 1.]], faces=[[0, 1, 2]])
        doc = dict(layout=dict(width_pt=240, height_pt=180, dpi=144),
                   panels=[dict(panel_id="map", slot=dict(row=0, col=0), renderer_id="contour_2d", sources=[ref])],
                   fields=dict(r=dict(cut=dict(p=field))))
        return self.save("spatial.json", doc)

    def test_spatial_render_and_protected_paths(self):
        from omp_platform.viz.execute import pyvista_offscreen_available

        path = self.spatial_spec()
        result = self.call("render", path, "--out", self.root)
        self.assertEqual(result["qc"]["verdict"], MECHANICAL_MAX_VERDICT)
        rejected = self.call("render", path, "--out", self.root/"inputs", code=1)
        self.assertEqual(rejected["error_code"], "protected_output")
        self.assertFalse((self.root/"inputs").exists())
        args = ("render", path, "--out", self.root/"vtk", "--backend", "pyvista")
        if pyvista_offscreen_available():
            self.assertEqual(self.call(*args)["qc"]["verdict"], MECHANICAL_MAX_VERDICT)
        else:
            self.assertEqual(self.call(*args, code=1)["error_code"], "PYVISTA_OPENGL_UNAVAILABLE")

    def test_spatial_render_without_opengl(self):
        path = self.spatial_spec()
        with patch("omp_platform.viz.execute.pyvista_offscreen_available", return_value=False):
            failed = self.call("render", path, "--out", self.root, "--backend", "pyvista", code=1)
            self.assertEqual(failed["error_code"], "PYVISTA_OPENGL_UNAVAILABLE")
            self.assertFalse((self.root/"figure").exists())
            result = self.call("render", path, "--out", self.root)
            self.assertEqual(result["qc"]["verdict"], MECHANICAL_MAX_VERDICT)

    def test_execution_isolation(self):
        checker = Path(__file__).resolve().parents[1]/"scripts/check_architecture.py"
        (self.root/"scripts").mkdir()
        script = shutil.copy(checker, self.root/"scripts")
        folder = self.root/"src/omp_platform/execution"
        folder.mkdir(parents=True)
        (folder/"ports.py").write_text("from . import local_executor as impl\n"
                                       "from omp_platform.execution.remote_contract import Remote\n")
        (folder.parent/"other.py").write_text("import os, ansys.fluent.core as sdk\n"
                                               "from pyfluent_mcp_compat import server\n")
        (folder/"local_executor.py").write_text("from .ports import Executor\n")
        proc = subprocess.run([sys.executable, script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        violations = json.loads(proc.stdout)["violations"]
        self.assertEqual([v["rule"] for v in violations], ["G6_execution_isolation"]*4)
        self.assertFalse(any(v["file"].endswith("local_executor.py") for v in violations))
