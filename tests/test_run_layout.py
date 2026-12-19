"""WP2 contracts for the human view, evidence store and result versions."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore, RunLayout, resolve_result_output_dir  # noqa: E402
from omp_platform.l4a_artifacts import build_l4a_receipt, commit_l4a_receipt  # noqa: E402
from omp_platform.render.figure_acceptance import build_review_subject, evaluate as evaluate_figures  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RunLayoutTest(unittest.TestCase):
    def test_new_run_has_only_the_human_view_at_root(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            source = base / "initial.cas.h5"
            source.write_bytes(b"initial-case")
            run_dir = base / "case80-solve-1213-0520"
            init_run(run_dir, mode="fresh-solve", decision="layout contract", inputs=[f"case={source}"])

            self.assertTrue((run_dir / "README.md").is_file())
            self.assertTrue((run_dir / "inputs" / "initial.cas.h5").is_file())
            self.assertTrue((run_dir / "case").is_dir())
            self.assertTrue((run_dir / "results" / "v1").is_dir())
            self.assertTrue((run_dir / ".evidence" / "run.json").is_file())
            self.assertFalse((run_dir / "derived").exists())
            self.assertFalse((run_dir / "raw").exists())
            self.assertFalse((run_dir / "qa").exists())
            self.assertFalse((run_dir / "run.json").exists())

            run = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["inputs"][0]["source_path"], str(source.resolve()))
            self.assertEqual(Path(run["inputs"][0]["path"]), run_dir / "inputs" / "initial.cas.h5")

    def test_derived_writes_use_current_evidence_version(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory).resolve() / "run"
            init_run(run_dir, mode="audit", decision="layout contract")
            store = RunArtifactStore(run_dir)
            first = store.write_derived("audit.json", {"round": 1})
            self.assertEqual(first, run_dir / ".evidence" / "v1" / "evidence" / "audit.json")

            second_version = store.layout.next_version()
            self.assertEqual(second_version, "v2")
            store.layout.create_version(second_version)
            second = store.write_json(".evidence/v2/evidence/audit.json", {"round": 2})
            self.assertEqual(second, run_dir / ".evidence" / "v2" / "evidence" / "audit.json")
            store.layout.write_current(second_version)
            third = store.write_derived("audit.json", {"round": 3})
            self.assertEqual(third, run_dir / ".evidence" / "v2" / "evidence" / "audit.json")
            self.assertEqual(json.loads(first.read_text(encoding="utf-8")), {"round": 1})

    def test_manifest_and_promote_version_keep_case_and_history(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            run_dir = base / "run"
            init_run(run_dir, mode="fresh-solve", decision="layout contract")
            store = RunArtifactStore(run_dir)
            artifact = store.write_derived("convergence_check.json", {"solve_outcome": "converged"})
            entry = store.register_artifact(
                "convergence_check",
                "derived/convergence_check.json",
                kind="report",
                step="audit_convergence_conservation",
                producer="test",
            )
            self.assertEqual(entry["path"], ".evidence/v1/evidence/convergence_check.json")
            self.assertEqual(entry["sha256"], _sha(artifact))

            case = base / "result.cas.h5"
            data = base / "result.dat.h5"
            case.write_bytes(b"case")
            data.write_bytes(b"data")
            promoted = store.promote_version("v1", case, data)
            self.assertEqual(promoted["case_path"], "case/result.cas.h5")
            self.assertEqual(promoted["dat_path"], "case/result.dat.h5")
            current = json.loads((run_dir / ".evidence" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(current["result_version"], "v1")
            self.assertEqual(current["signoff_status"], "pending-signoff")
            manifest = json.loads((run_dir / ".evidence" / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("convergence_check", manifest["artifacts"])
            self.assertIn("case", manifest["artifacts"])

    def test_rerender_allocates_next_result_version_and_preserves_history(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory).resolve() / "run"
            init_run(run_dir, mode="post-only", decision="auto version")
            figures = run_dir / "results" / "v1" / "figures"
            (figures / "old.png").write_bytes(b"old")
            target, version = resolve_result_output_dir(figures)
            self.assertEqual(version, "v2")
            self.assertEqual(target, run_dir / "results" / "v2" / "figures")
            self.assertEqual((figures / "old.png").read_bytes(), b"old")
            current = json.loads((run_dir / ".evidence" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(current["result_version"], "v2")
            self.assertEqual(current["signoff_status"], "pending-signoff")

    def test_explicit_old_render_directory_never_rolls_current_back(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory).resolve() / "run"
            init_run(run_dir, mode="post-only", decision="monotonic version")
            store = RunArtifactStore(run_dir)
            store.layout.create_version("v2")
            store.layout.write_current("v2")
            old = run_dir / "results" / "v1" / "figures" / "old.png"
            old.write_bytes(b"old")
            target, version = resolve_result_output_dir(old.parent)
            self.assertEqual(version, "v3")
            self.assertEqual(target, run_dir / "results" / "v3" / "figures")
            self.assertEqual(old.read_bytes(), b"old")
            current = json.loads(store.path_for("current.json").read_text(encoding="utf-8"))
            self.assertEqual(current["result_version"], "v3")
            with self.assertRaises(ValueError):
                store.layout.write_current("v1")

    def test_repeated_l4a_audit_allocates_new_result_version(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory).resolve() / "run"
            init_run(run_dir, mode="post-only", decision="L4a auto version")

            def audit(round_number: int) -> dict:
                return commit_l4a_receipt(
                    build_l4a_receipt(
                        {"status": "EVIDENCE-COMPLETE", "round": round_number},
                        kind="l4a-field-validation",
                        producer="test",
                    ),
                    run_dir,
                    "l4a_field_validation.json",
                )

            first = audit(1)
            second = audit(2)
            self.assertEqual(first["result_version"], "v1")
            self.assertEqual(second["result_version"], "v2")
            store = RunArtifactStore(run_dir)
            current = store.read_json("derived/l4a_field_validation.json")
            self.assertEqual(current.data["round"], 2)
            preserved = store.read_json(".evidence/v1/evidence/l4a_field_validation.json")
            self.assertEqual(preserved.data["round"], 1)
            manifest = json.loads((run_dir / ".evidence" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["artifacts"]["l4a_field_validation"]["result_version"], "v2")
            current_doc = json.loads((run_dir / ".evidence" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(current_doc["result_version"], "v2")

    def test_figure_acceptance_reads_result_version_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory).resolve() / "run"
            init_run(run_dir, mode="post-only", decision="figure layout")
            figs = run_dir / "results" / "v1" / "figures"
            qa = run_dir / ".evidence" / "v1" / "qa"
            figs.mkdir(parents=True, exist_ok=True)
            qa.mkdir(parents=True, exist_ok=True)
            recipe = {"fig_id": "demo", "archetype": "validation_xy", "panels": [{}],
                      "output": "demo.png"}
            recipe_path = figs / "recipe_demo.json"
            recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
            (figs / "demo.png").write_bytes(b"demo-artifact")
            (qa / "acceptance.json").write_text(
                json.dumps(
                    {
                        "figures": {
                            "demo": {
                                "archetype": "validation_xy",
                                "inspection_method": "operator-visual",
                                "panels_reviewed": 1,
                                "items": {
                                    "panel_completeness": True,
                                    "units_and_legend": True,
                                    "no_blank_or_clipped": True,
                                    "uncertainty_definition_visible": True,
                                    "axes_and_ticks_inward": True,
                                },
                                "review_subject": build_review_subject(recipe, recipe_path, run_revision="v1"),
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            result = evaluate_figures(run_dir)
            self.assertTrue(result["submission_ready"], result)


if __name__ == "__main__":
    unittest.main()
