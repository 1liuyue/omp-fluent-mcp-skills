"""P5 tests validating Skill MCP tool call examples against live 28-tool catalog and 3 meshing methods."""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from PIL import Image

from omp_platform.meshing import MESHING_METHODS, select_meshing_method, evaluate_mesh_quality
from omp_platform.store import sha256_file
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.arguments import validate_arguments
from pyfluent_mcp_compat.catalog import CATALOG_BY_NAME
from pyfluent_mcp_compat.server import OmpMcpServer

ROOT = Path(__file__).resolve().parents[1]
_EXAMPLE_BLOCK_RE = re.compile(r"```mcp-tool-example\r?\n([\s\S]*?)```")


class TestSkillToolExamplesAndMeshing(unittest.TestCase):
    def test_all_skill_mcp_tool_examples_match_catalog_and_execute_readonly(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        srv = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
        run = root / "example-run"
        created = srv.call_tool("create_run", {"run_dir": str(run), "decision": "offline examples"})
        self.assertEqual(created["status"], "ok", created)

        # Bind documented placeholders before validation and exercise both audits
        # on real files. Missing paths can otherwise return status=ok, verdict=UNKNOWN.
        image = root / "sections-v2.png"
        Image.linear_gradient("L").convert("RGB").save(image)
        manifest = root / "figure_manifest.json"
        figure = {"figure_id": image.stem, "image_rel_path": image.name, "image_sha256": sha256_file(image)}
        manifest.write_text(json.dumps({"figures": [figure]}), encoding="utf-8")
        paths = {"<run_dir>": str(run), "<manifest_path>": str(manifest), "<image_path>": str(image)}
        skill_files = sorted((ROOT / "skills").rglob("*.md")) + sorted((ROOT / ".omp" / "skills").rglob("*.md"))
        total_calls = 0

        for md in skill_files:
            text = md.read_text(encoding="utf-8")
            for block in _EXAMPLE_BLOCK_RE.findall(text):
                tree = ast.parse(block, filename=str(md))
                for stmt in tree.body:
                    self.assertIsInstance(stmt, ast.Expr, msg=f"Non-call example in {md}")
                    assert isinstance(stmt, ast.Expr)
                    self.assertIsInstance(stmt.value, ast.Call, msg=f"Expected tool call in {md}")
                    assert isinstance(stmt.value, ast.Call)
                    self.assertIsInstance(stmt.value.func, ast.Name)
                    assert isinstance(stmt.value.func, ast.Name)

                    tool_name = stmt.value.func.id
                    self.assertIn(tool_name, CATALOG_BY_NAME, msg=f"Unknown tool {tool_name!r} in {md}")
                    self.assertFalse(stmt.value.args, msg=f"Use named MCP arguments for {tool_name} in {md}")
                    kwargs: dict[str, Any] = {}
                    for kw in stmt.value.keywords:
                        if kw.arg is None:
                            self.fail(f"**kwargs not allowed in example in {md}")
                        self.assertNotIn(kw.arg, kwargs, msg=f"Duplicate parameter {kw.arg} for {tool_name} in {md}")
                        value = ast.literal_eval(kw.value)
                        kwargs[kw.arg] = paths.get(value, value) if isinstance(value, str) else value

                    error = validate_arguments(tool_name, kwargs)
                    self.assertIsNone(error, msg=f"Invalid {tool_name} example in {md}: {error}")
                    if CATALOG_BY_NAME[tool_name].read_only_hint:
                        res = srv.call_tool(tool_name, kwargs)
                        self.assertEqual(res.get("status"), "ok", msg=f"Read-only example failed: {tool_name} -> {res}")
                        if tool_name == "figure_audit":
                            self.assertEqual(res["verdict"], Verdict.EVIDENCE_COMPLETE.value, res)
                    total_calls += 1

        self.assertGreaterEqual(total_calls, 7)

    def test_three_orthogonal_meshing_methods_and_scripts_dry_run(self) -> None:
        self.assertEqual(
            set(MESHING_METHODS.keys()),
            {"fluent-watertight-polyhexcore", "gmsh-hxt-bl-poly", "external-mesh-import"},
        )
        self.assertIn("AGPLv3", MESHING_METHODS["gmsh-hxt-bl-poly"].license_note)

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "mesh-run"
            mesh_dir = run_dir / "setup" / "mesh" / "external-mesh-import"
            mesh_dir.mkdir(parents=True)
            mesh_file = mesh_dir / "imported.cgns"
            mesh_file.write_bytes(b"CGNS-PLACEHOLDER")

            # Negative cell volume rejected
            rej = select_meshing_method(
                run_dir,
                method_id="external-mesh-import",
                mesh_file=mesh_file,
                quality_metrics={"min_cell_volume": -1e-9, "min_orthogonal_quality": 0.3, "max_skewness": 0.6},
            )
            self.assertEqual(rej["status"], "rejected")
            self.assertEqual(rej["verdict"], Verdict.BLOCKED.value)

            # Claimed metrics alone must not qualify a placeholder mesh.
            options = dict(
                method_id="external-mesh-import",
                mesh_file=mesh_file,
                quality_metrics={"min_cell_volume": 1e-8, "min_orthogonal_quality": 0.35, "max_skewness": 0.65},
                producer_tool="ICEM",
                mesh_topology="structured-hex",
                coord_unit="m",
            )
            selected = run_dir / "setup" / "mesh" / "selected.json"
            self.assertEqual(select_meshing_method(run_dir, **options)["verdict"], Verdict.UNKNOWN.value)
            self.assertFalse(selected.exists())
            # Synthetic native receipt to exercise the offline file binding only.
            metrics = options["quality_metrics"]
            receipt = mesh_dir / "native.json"
            check = dict(status="ok", mesh_sha256=sha256_file(mesh_file), profile="internal-steady-rans",
                         metrics=metrics, dimension=3, gate=evaluate_mesh_quality(metrics),
                         native_check=dict(minimum_volume=metrics["min_cell_volume"], minimum_face_area=1.e-6),
                         overall_verdict=Verdict.EVIDENCE_COMPLETE.value)
            options.update(native_receipt=receipt)
            for edit in (dict(dimension=2), dict(mesh_sha256="a"*64), dict(status="error"),
                         dict(gate={}), dict(native_check=dict(minimum_volume=1.e-8)),
                         dict(native_check=dict(minimum_volume=1.e-8,minimum_face_area=0.))):
                receipt.write_text(json.dumps(dict(check, **edit)))
                with self.assertRaisesRegex(ValueError,"unqualified_native_grid"):
                    select_meshing_method(run_dir, native_sha256=sha256_file(receipt), **options)
                self.assertFalse(selected.exists())
            receipt.write_text(json.dumps(check))
            with self.assertRaisesRegex(ValueError,"native_receipt_hash_mismatch"):
                select_meshing_method(run_dir, native_sha256="c"*64, **options)
            with self.assertRaisesRegex(ValueError,"native_metrics_mismatch"):
                select_meshing_method(run_dir, native_sha256=sha256_file(receipt),
                                      **dict(options, quality_metrics=dict(metrics, max_skewness=.4)))
            sel = select_meshing_method(run_dir, native_sha256=sha256_file(receipt), **options)
            self.assertEqual(sel["selection"]["native_sha256"], sha256_file(receipt))
            self.assertEqual(sel["status"], "selected")
            self.assertEqual(sel["verdict"], Verdict.EVIDENCE_COMPLETE.value)
            self.assertTrue((run_dir / "setup" / "mesh" / "selected.json").is_file())

            # Dry-run both universal meshing scripts
            p_gmsh = subprocess.run(
                [sys.executable, "scripts/gmsh_step_mesh.py", "--step", "a.step", "--out", "a.msh", "--dry-run"],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=True,
            )
            gmsh_out = json.loads(p_gmsh.stdout)
            self.assertEqual(gmsh_out["status"], "dry_run")
            self.assertIn("AGPLv3", gmsh_out["plan"]["license_notice"])

            p_ing = subprocess.run(
                [sys.executable, "scripts/fluent_poly_ingest.py", "--mesh", "a.msh", "--out-cas", "a.cas.h5", "--dry-run"],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=True,
            )
            ing_out = json.loads(p_ing.stdout)
            self.assertEqual(ing_out["status"], "dry_run")
            self.assertEqual(ing_out["plan"]["method_id"], "gmsh-hxt-bl-poly")

            # Mesh outside setup/mesh/ rejected
            outside_mesh = run_dir / "input" / "stray.cgns"
            outside_mesh.parent.mkdir(parents=True, exist_ok=True)
            outside_mesh.write_bytes(b"STRAY")
            with self.assertRaises(ValueError):
                select_meshing_method(
                    run_dir,
                    method_id="external-mesh-import",
                    mesh_file=outside_mesh,
                    quality_metrics={"min_cell_volume": 1e-8, "min_orthogonal_quality": 0.35, "max_skewness": 0.65},
                )

            # Invalid parameters rejected by scripts
            bad_gmsh = subprocess.run(
                [sys.executable, "scripts/gmsh_step_mesh.py", "--step", "a.step", "--out", "a.msh", "--growth", "0.9", "--dry-run"],
                cwd=ROOT,
                text=True,
                capture_output=True,
            )
            self.assertEqual(bad_gmsh.returncode, 2)

            bad_ing = subprocess.run(
                [sys.executable, "scripts/fluent_poly_ingest.py", "--mesh", "a.msh", "--out-cas", "a.cas.h5", "--cores", "0", "--dry-run"],
                cwd=ROOT,
                text=True,
                capture_output=True,
            )
            self.assertEqual(bad_ing.returncode, 2)


if __name__ == "__main__":
    unittest.main()
