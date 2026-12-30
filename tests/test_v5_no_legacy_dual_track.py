"""Exercise the standalone guard with a miniature repository on disk."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class NoLegacyDualTrack(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.write("scripts/check_architecture.py", "")
        shutil.copyfile(Path(__file__).parents[1] / "scripts" / self.script.name, self.script)

    def write(self, name, content):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def check(self, expected):
        run = subprocess.run([sys.executable, str(self.script)], cwd=self.root,
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, int(bool(expected)), run.stderr or run.stdout)
        report = json.loads(run.stdout)
        self.assertEqual(report["status"], "FAIL" if expected else "PASS")
        self.assertCountEqual([row["file"] for row in report["violations"]], expected)
        for row in report["violations"]:
            self.assertEqual(row["rule"], "G5_no_legacy_dual_track")
            self.assertTrue(row["detail"])

    def test_graph_and_unrelated_modules_allowed(self):
        self.write("src/omp_platform/meshing/task.py", """from .regional import prepare_regional_mesh
from omp_platform.ir import CaseGraphSpec
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform import udf
label = "from omp_platform.tx import regional_setup"
""")
        self.check([])

    def test_restored_files_even_when_never_imported(self):
        paths = [
            "src/omp_platform/tx/simulation_spec.py",
            "src/omp_platform/tx/single_fluid.py",
            "src/omp_platform/tx/regional_spec.py",
            "src/omp_platform/tx/regional_setup.py",
            "src/omp_platform/tx/spec_upgrade.py",
            "src/omp_platform/tx/udf.py",
            "src/omp_platform/post/regional_balance.py",
            "src/omp_platform/post/regional_reference.py",
            "src/pyfluent_mcp_compat/backends/steady.py",
            "src/pyfluent_mcp_compat/backends/regional.py",
            "src/pyfluent_mcp_compat/operation_qualification.py",
            "src/pyfluent_mcp_compat/regional_qualification.py",
            "demo/a/b/c/legacy_spec.json",
        ]
        for path in paths:
            self.write(path, "")
        self.check(paths)

    def test_absolute_relative_alias_and_nested_imports(self):
        cases = {
            "src/omp_platform/tx/test.py": "from . import udf as u",
            "src/pyfluent_mcp_compat/backends/test.py": "from .steady import report_values",
            "src/pyfluent_mcp_compat/test.py": "from .backends import regional",
            "scripts/test.py": "import os, omp_platform.tx.simulation_spec as spec",
            "demo/group/test.py": "def run():\n    from omp_platform.post import regional_balance",
            "demo/extra.py": "from pyfluent_mcp_compat.operation_qualification import *",
        }
        for path, code in cases.items():
            self.write(path, code)
        self.check(list(cases))

class SchemaDiscovery(unittest.TestCase):
    def test_all_registered_capabilities_use_graph_version(self):
        from omp_platform.tx.capabilities import CAPABILITY_REGISTRY
        self.assertTrue(CAPABILITY_REGISTRY)
        for capability in CAPABILITY_REGISTRY:
            self.assertEqual(capability.schema_versions, (4,), capability.capability_id)


    def test_public_schema_and_retired_paths(self):
        from pyfluent_mcp_compat.server import OmpMcpServer
        server = OmpMcpServer(backend_mode="fake")
        self.assertEqual(len(server.list_tools()), 31)
        catalog = server.call_tool("api_discover", {})
        self.assertEqual(catalog["count"], 31)
        self.assertEqual(catalog["suggested_path"], "case_graph_spec")
        for name in ("case_graph_spec", "case_graph_v4"):
            result = server.call_tool("api_discover", {"path": name})
            self.assertEqual(result["schema"]["properties"]["schema_version"]["const"], 4)
        for name in ("simulation_spec", "simulation_spec.v3"):
            result = server.call_tool("api_discover", {"path": name})
            self.assertEqual(result["error_code"], "unsupported_schema")
            self.assertEqual(result["suggested_path"], "case_graph_spec")
            self.assertNotIn("schema", result)


class WorkerAndMesh(unittest.TestCase):
    def test_claim_is_required_for_worker_execution(self):
        from tests.test_v5_adapter_and_conservation import Transactions, graph
        from pyfluent_mcp_compat.server import OmpMcpServer

        fixture = Transactions()
        self.addCleanup(fixture.doCleanups)
        fixture.prepare(graph())
        store = fixture.store
        server = OmpMcpServer(backend=fixture.backend, allowed_roots=[store.run_dir])
        store.set_session_layer(server.session_id, "solve")
        server.worker_id = "worker-a"
        args = dict(run_dir=str(store.run_dir), patch={"solve_spec": True})
        preview = server.call_tool("cfd_transaction", dict(args, dry_run=True))
        self.assertEqual(preview["status"], "preview", preview)
        digest = preview["preview_sha256"]
        store.transition_solve_job("J", "submit", grant_id=store.get_active_grant()["grant_id"],
                                   preview_sha256=digest)
        store.transition_solve_job("J", "claim", worker="worker-b")
        args.update(preview_sha256=digest, idempotency_key="J")
        denied = server.call_tool("cfd_transaction", args)
        self.assertEqual(denied["status"], "error", denied)
        self.assertEqual(store.list_transactions(), [])
        server.worker_id = "worker-b"
        result = server.call_tool("cfd_transaction", args)
        self.assertEqual(result["status"], "committed", result)

    def test_mesh_preview_and_registered_area_are_bound_to_the_graph(self):
        from tests.test_task_admission import TaskProject
        from pyfluent_mcp_compat.server import OmpMcpServer

        class Project(TaskProject, unittest.TestCase):
            pass

        fixture = Project()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        store = fixture.freeze(fixture.mesh_project())
        server = OmpMcpServer(backend=fixture.backend, allowed_roots=[fixture.root])
        store.set_session_layer(server.session_id, "mesh")
        args = dict(run_dir=str(store.run_dir), dry_run=True)
        preview = server.call_tool("cfd_transaction", dict(args, patch={"build_mesh": True}))
        self.assertEqual(preview["status"], "preview", preview)
        self.assertEqual(preview["context"]["required_actions"], ["mesh", "qualify"])
        self.assertEqual(preview["compiled_ops"][0]["params"]["recipe"]["method"], "external-mesh-import")
        args["patch"] = {"register_boundary_areas": True}
        zone = store.verify_spec_snapshot_integrity()["spec"]["expanded_boundaries"]["outlet"]["zone"]
        for areas in ({"absent": 1.}, {zone: 0.}):
            denied = server.call_tool("cfd_transaction", dict(args, boundary_areas=areas))
            self.assertEqual(denied["status"], "error", denied)
            self.assertNotIn("preview_sha256", denied)
        args["boundary_areas"] = {zone: 1.25}
        preview = server.call_tool("cfd_transaction", args)
        self.assertEqual(preview["status"], "preview", preview)
        self.assertEqual(store.list_transactions(), [])
        request = dict(args, dry_run=False, idempotency_key="areas", preview_sha256=preview["preview_sha256"])
        changed = server.call_tool("cfd_transaction", dict(request, boundary_areas={zone: 1.5}))
        self.assertEqual(changed["status"], "error", changed)
        self.assertEqual(store.list_transactions(), [])
        receipt = server.call_tool("cfd_transaction", request)
        self.assertEqual(receipt["status"], "committed", receipt)
        self.assertEqual(store.get_boundary_areas(), args["boundary_areas"])
