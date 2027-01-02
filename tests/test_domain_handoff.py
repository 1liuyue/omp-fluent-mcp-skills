"""Public CLI and frozen handoff contracts without either CAD or Fluent."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from omp_fluent_mcp.cli import main
from omp_platform.meshing.domain_handoff import MESH, check_spec
from omp_platform.project import init_project, register_input_file
from omp_platform.store import sha256_file


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.project = Path(tmp)/"fixture"
        init_project(tmp, "fixture")
        self.folder = self.project/"work/mesh-precheck/run"
        self.folder.mkdir(parents=True)
        self.directory = self.folder.relative_to(self.project)
        self.spec = dict(schema_version=4, source=dict(kind="mesh", rel_path=MESH, dimension=3,
                         coord_unit="m", cell_count=3, sha256="a"*64),
                         mesh_intent=dict(recipe=dict(method="external-mesh-import", topology="tet",
                             profile="internal-steady-rans", producer_tool="gmsh-occ-tet", max_cells=4)),
                         expanded_boundaries=dict(w=dict(zone="wall", kind="wall")),
                         topology=dict(regions=dict(f=dict(kind="fluid", zone="water"))))
        self.mesh = dict(cell_count=3, sha256="a"*64, zones=dict(
            water=dict(type="fluid"), interior=dict(type="interior"), wall=dict(type="wall")))

    def blocked(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(list(map(str, args)))
        self.assertEqual(code, 2)
        result = json.loads(output.getvalue())
        self.assertIs(result["mesh_qualified"], False)
        self.assertIs(result["solver_ready"], False)
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        self.assertFalse((self.project/MESH).exists())
        return result["reason"]

    def test_no_signed_chain(self):
        source = self.project/"unsigned.step"
        source.write_bytes(b"unsigned")
        geometry = register_input_file(self.project, source)["rel_path"]
        hashes = {}
        for name in ("geometry-binding.json", "request.json", "route.json", "quality.json", "readback.json", "volume.msh"):
            path = self.folder/name
            path.write_text(json.dumps(dict(geometry=geometry)))
            hashes[name] = sha256_file(path)
        (self.folder/"manifest.json").write_text(json.dumps(dict(directory=self.directory.as_posix(), sha256=hashes)))
        args = ("domain-mesh-handoff", self.project, "--verify", self.directory)
        self.assertEqual(self.blocked(*args), "changed_geometry_input")
        (self.folder/"volume.msh").write_bytes(b"changed")
        self.assertEqual(self.blocked(*args), "changed_precheck")

    def test_escaping_directory(self):
        self.blocked("domain-mesh-handoff", self.project, "--verify", "../outside")

    def test_no_run_no_license(self):
        self.blocked("domain-mesh-qualify", self.project/"runs/missing", "--verify-only")

    def test_mutable_source(self):
        check_spec(self.spec, self.mesh)
        self.spec["source"]["rel_path"] = "work/mesh-precheck/run/volume.msh"
        with self.assertRaises(ValueError):
            check_spec(self.spec, self.mesh)

    def test_double_conversion(self):
        self.spec["mesh_intent"]["recipe"]["scale_to_m"] = .001
        with self.assertRaises(ValueError):
            check_spec(self.spec, self.mesh)

    def test_wrong_signed_mapping(self):
        self.mesh["zones"]["wall"]["type"] = "pressure-outlet"
        with self.assertRaises(ValueError):
            check_spec(self.spec, self.mesh)

    def test_no_relaxed_profile(self):
        self.spec["mesh_intent"]["recipe"]["profile"] = "ftm-dirty-geometry"
        with self.assertRaises(ValueError):
            check_spec(self.spec, self.mesh)

    def test_wrong_source_hash(self):
        self.mesh["sha256"] = "b"*64
        with self.assertRaises(ValueError):
            check_spec(self.spec, self.mesh)
