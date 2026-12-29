"""P2 tests for project lifecycle, immutable inputs, promote-geometry, Run DAG, cleanup-run, and ArtifactView."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.project import (
    ArtifactView,
    CleanupError,
    ProjectError,
    cleanup_run,
    init_project,
    init_project_run,
    promote_geometry,
    register_input_file,
    verify_inputs_integrity,
)
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import Verdict


class TestP2ProjectLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.projects_root = Path(self._tmp.name) / "projects"
        self.projects_root.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_init_project_and_slug_validation(self) -> None:
        with self.assertRaises(ProjectError) as ctx:
            init_project(self.projects_root, "_template")
        self.assertEqual(ctx.exception.code, "invalid_slug")

        with self.assertRaises(ProjectError):
            init_project(self.projects_root, "../escape")

        res = init_project(self.projects_root, "duct-flow-01", title="Duct Flow Benchmark")
        proj = Path(res["project_dir"])
        self.assertTrue((proj / "project.json").is_file())
        self.assertTrue((proj / "inputs" / "input_manifest.json").is_file())
        self.assertTrue((proj / "work" / "geometry").is_dir())
        self.assertTrue((proj / "runs" / "INDEX.md").is_file())

        # Duplicate init must fail
        with self.assertRaises(ProjectError) as dup_ctx:
            init_project(self.projects_root, "duct-flow-01")
        self.assertEqual(dup_ctx.exception.code, "project_exists")

    def test_immutable_inputs_and_promote_geometry_double_signoff(self) -> None:
        proj = Path(init_project(self.projects_root, "pipe-case")["project_dir"])

        # Direct input import refuses overwrite
        ext_prompt = Path(self._tmp.name) / "prompt.md"
        ext_prompt.write_text("Run steady pipe flow.", encoding="utf-8")
        reg = register_input_file(proj, ext_prompt, category="prompts")
        self.assertEqual(reg["rel_path"], "inputs/prompts/prompt.md")
        with self.assertRaises(ProjectError) as ow_ctx:
            register_input_file(proj, ext_prompt, category="prompts")
        self.assertEqual(ow_ctx.exception.code, "immutable_input_exists")

        # Prepare draft in work/geometry/
        draft = proj / "work" / "geometry" / "fluid_v1.step"
        draft.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
        dim_check = proj / "work" / "geometry" / "dimension-check.json"

        # Missing human approval -> rejected
        dim_check.write_text(
            json.dumps(
                {
                    "draft_sha256": sha256_file(draft),
                    "ai_check": {"status": "verified"},
                    "human_signoff": {"approved": False, "reviewer": ""},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ProjectError) as so_ctx:
            promote_geometry(proj, draft, dimension_check_path=dim_check, operator="op-1")
        self.assertEqual(so_ctx.exception.code, "signoff_incomplete")

        # Missing draft_sha256 -> rejected (hash binding is mandatory)
        dim_check.write_text(
            json.dumps(
                {
                    "ai_check": {"status": "verified"},
                    "human_signoff": {"approved": True, "reviewer": "engineer-a"},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ProjectError) as mh_ctx:
            promote_geometry(proj, draft, dimension_check_path=dim_check, operator="op-1")
        self.assertEqual(mh_ctx.exception.code, "missing_draft_sha256")

        # Stale hash -> rejected
        dim_check.write_text(
            json.dumps(
                {
                    "draft_sha256": "0" * 64,
                    "ai_check": {"status": "verified"},
                    "human_signoff": {"approved": True, "reviewer": "engineer-a"},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ProjectError) as hm_ctx:
            promote_geometry(proj, draft, dimension_check_path=dim_check, operator="op-1")
        self.assertEqual(hm_ctx.exception.code, "draft_hash_mismatch")

        # Valid double sign-off -> promoted to inputs/geometry/
        dim_check.write_text(
            json.dumps(
                {
                    "draft_sha256": sha256_file(draft),
                    "ai_check": {"status": "verified"},
                    "human_signoff": {"approved": True, "reviewer": "engineer-a"},
                }
            ),
            encoding="utf-8",
        )
        promoted = promote_geometry(proj, draft, dimension_check_path=dim_check, operator="op-1")
        self.assertEqual(promoted["status"], "promoted")
        self.assertEqual(promoted["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        self.assertTrue((proj / "inputs" / "geometry" / "fluid_v1.step").is_file())

        # Re-promoting with same filename refused (immutable inputs)
        with self.assertRaises(ProjectError) as rep_ctx:
            promote_geometry(proj, draft, dimension_check_path=dim_check, operator="op-1")
        self.assertEqual(rep_ctx.exception.code, "immutable_input_exists")

        # Integrity check passes, then fails if input tampered
        int_ok = verify_inputs_integrity(proj)
        self.assertEqual(int_ok["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        (proj / "inputs" / "geometry" / "fluid_v1.step").write_text("TAMPERED", encoding="utf-8")
        int_bad = verify_inputs_integrity(proj)
        self.assertEqual(int_bad["verdict"], Verdict.FAIL.value)
        self.assertEqual(len(int_bad["mismatches"]), 1)

    def test_run_dag_lineage_cleanup_and_artifact_view(self) -> None:
        proj = Path(init_project(self.projects_root, "branch-study")["project_dir"])

        # Parent run
        p_res = init_project_run(proj, run_id="run-base", decision="baseline steady")
        parent_dir = Path(p_res["run_dir"])
        self.assertTrue((parent_dir / "input" / "spec-snapshot.json").is_file())

        # Register final case/data and create intermediate checkpoints
        final_cas = parent_dir / "solve" / "final" / "final.cas.h5"
        final_dat = parent_dir / "solve" / "final" / "final.dat.h5"
        final_cas.write_bytes(b"FINAL-CASE-BYTES")
        final_dat.write_bytes(b"FINAL-DATA-BYTES")
        store = RunStore(parent_dir)
        store.register_artifact(path=final_cas, role="final_case", producer="test")
        store.register_artifact(path=final_dat, role="final_data", producer="test")

        ckpt1 = parent_dir / "solve" / "checkpoints" / "iter_100.dat.h5"
        ckpt2 = parent_dir / "solve" / "checkpoints" / "iter_200.dat.h5"
        ckpt1.write_bytes(b"OLD-CKPT")
        ckpt2.write_bytes(b"NEW-CKPT")

        # Child run forked from parent
        c_res = init_project_run(
            proj,
            run_id="run-fine",
            decision="refined mesh branch",
            from_parent="run-base",
            parent_checkpoint_rel="solve/final/final.dat.h5",
        )
        child_dir = Path(c_res["run_dir"])
        self.assertEqual(c_res["run_meta"]["parent_run_id"], "run-base")
        self.assertEqual(c_res["run_meta"]["parent_checkpoint_sha256"], sha256_file(final_dat))
        self.assertIsNone(RunStore(child_dir).task_identity())
        self.assertEqual(RunStore(child_dir).task_usage()["state"], "legacy_unattributed")
        index_md = (proj / "runs" / "INDEX.md").read_text(encoding="utf-8")
        self.assertIn("run-base", index_md)
        self.assertIn("run-fine", index_md)

        # ArtifactView lineage & hash verification
        view = ArtifactView(child_dir)
        lineage = view.get_lineage()
        self.assertEqual([n["run_id"] for n in lineage], ["run-fine", "run-base"])

        parent_view = ArtifactView(parent_dir)
        self.assertEqual(parent_view.verify_final_integrity()["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        stages = parent_view.get_stage_summary()
        self.assertEqual(stages["solve/final"]["file_count"], 2)
        self.assertEqual(stages["solve/checkpoints"]["file_count"], 2)

        # Cleanup dry-run preserves checkpoints
        preview = cleanup_run(parent_dir, dry_run=True, keep_latest_checkpoints=1)
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(preview["planned_delete"], [])
        self.assertTrue(ckpt1.is_file())
        self.assertTrue(ckpt2.is_file())

        # Legacy loose data files are not attributable to a committed segment.
        applied = cleanup_run(parent_dir, dry_run=False, keep_latest_checkpoints=1)
        self.assertEqual(applied["status"], "cleaned")
        self.assertTrue(ckpt1.is_file())
        self.assertEqual(applied["deleted"], [])
        self.assertTrue(ckpt2.is_file())
        self.assertTrue(final_cas.is_file())
        self.assertTrue(final_dat.is_file())
        self.assertTrue((parent_dir / ".evidence" / "state.db").is_file())

        # If final artifact is tampered, cleanup MUST block
        final_cas.write_bytes(b"CORRUPTED")
        with self.assertRaises(CleanupError) as cln_ctx:
            cleanup_run(parent_dir, dry_run=False, keep_latest_checkpoints=0)
        self.assertEqual(cln_ctx.exception.code, "final_artifact_hash_mismatch")

    def test_cli_p2_subcommands(self) -> None:
        prompt_src = self.projects_root.parent / "20261221-1500-prompt.md"
        prompt_src.write_text("# Original Prompt\nSimulate steady internal flow.\n", encoding="utf-8")
        rc1 = cli_main(
            [
                "init-project",
                str(self.projects_root),
                "cli-proj",
                "--title",
                "CLI Proj",
                "--prompt-file",
                str(prompt_src),
            ]
        )
        self.assertEqual(rc1, 0)
        proj = self.projects_root / "cli-proj"
        self.assertTrue((proj / "inputs" / "prompts" / "20261221-1500-prompt.md").is_file())
        manifest = json.loads((proj / "inputs" / "input_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["entries"]), 1)
        self.assertEqual(manifest["entries"][0]["category"], "prompts")

        extra_prompt = self.projects_root.parent / "clarification.md"
        extra_prompt.write_text("Clarification note.\n", encoding="utf-8")
        rc_reg = cli_main(
            [
                "register-input",
                str(proj),
                "--file",
                str(extra_prompt),
                "--category",
                "prompts",
                "--name",
                "20261221-1505-prompt.md",
            ]
        )
        self.assertEqual(rc_reg, 0)
        self.assertTrue((proj / "inputs" / "prompts" / "20261221-1505-prompt.md").is_file())
        # Refuses overwrite on duplicate target name
        rc_dup = cli_main(
            [
                "register-input",
                str(proj),
                "--file",
                str(extra_prompt),
                "--category",
                "prompts",
                "--name",
                "20261221-1505-prompt.md",
            ]
        )
        self.assertNotEqual(rc_dup, 0)
        rc2 = cli_main(
            [
                "init-run",
                "--project-dir",
                str(proj),
                "--run-id",
                "run-001",
                "--decision",
                "cli run test",
            ]
        )
        self.assertEqual(rc2, 0)
        rc3 = cli_main(["inspect-artifacts", str(proj / "runs" / "run-001"), "--verify-hashes"])
        self.assertEqual(rc3, 0)

        # Invalid run_id rejected
        with self.assertRaises(ProjectError) as rid_ctx:
            init_project_run(proj, run_id="bad:id*", decision="bad id")
        self.assertEqual(rid_ctx.exception.code, "invalid_run_id")

        # project.json operating_point.target_mass_flow_kg_s works seamlessly with SpecCompiler
        from omp_platform.tx import precheck_transaction

        spec_data = json.loads((proj / "project.json").read_text(encoding="utf-8"))
        spec_data["operating_point"]["target_mass_flow_kg_s"] = 0.602
        spec_data["operating_point"]["inlet_boundary"] = "inlet"
        pre = precheck_transaction(
            spec_data,
            {"boundary": "inlet", "velocity_m_s": 10.0},
            boundary_areas={"inlet": 0.1},
        )
        self.assertEqual(pre["overall_verdict"], Verdict.BLOCKED.value)
        self.assertAlmostEqual(pre["repairs"][0]["suggested_value"], 5.0, places=5)


if __name__ == "__main__":
    unittest.main()
