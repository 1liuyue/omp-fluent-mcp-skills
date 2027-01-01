"""Public offline contracts without requiring either CAD engine."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from omp_fluent_mcp.cli import main
from omp_platform.project import init_project, register_input_file


class OfflineContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.project = root/"sample"
        init_project(root, "sample")
        material = root/"stock.step"
        material.write_bytes(b"not a promoted domain")
        self.entry = register_input_file(self.project, material)
        self.material = self.entry["rel_path"]

    def blocked(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main([str(a) for a in args]), 2)
        reply = json.loads(out.getvalue())
        self.assertEqual(reply["status"], "blocked")
        self.assertFalse(reply["mesh_qualified"])
        self.assertFalse(reply["solver_ready"])
        self.assertFalse(list((self.project/"work/geometry").iterdir()))
        self.assertFalse((self.project/"work/mesh-precheck").exists())
        self.assertEqual((self.project/self.material).read_bytes(), b"not a promoted domain")
        return reply["reason"]

    def test_raw_input_cannot_enter_mesh_route(self):
        (self.project/"recipe.json").write_text('{"mode":"auto"}')
        self.blocked("domain-mesh-precheck", self.project, "--geometry", self.material,
                     "--recipe", "recipe.json")
        self.blocked("domain-mesh-precheck", self.project, "--verify", "work/geometry")

    def test_reject_ambiguous_or_external_inputs(self):
        for selection in ('{"ports":{},"ports":{}}', '{"area":1e999}', '{"kind":"source_body"}'):
            with self.subTest(selection=selection):
                path = self.project/"selection.json"
                path.write_text(selection)
                self.blocked("domain-draft", self.material, "--project", self.project, "--selection", path)
        self.blocked("domain-draft", self.material, "--project", self.project,
                     "--selection", self.project.parent/"stock.step")
        self.blocked("domain-mesh-precheck", self.project, "--verify", "../sample/work/mesh-precheck/id")
