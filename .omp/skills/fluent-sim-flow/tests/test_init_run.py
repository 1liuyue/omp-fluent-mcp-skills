from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.init_run import init_run  # noqa: E402


class InitRunTest(unittest.TestCase):
    def test_post_only_skeleton_with_probe_passes_structural_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            src = base / "sample.cas.h5"
            src.write_bytes(b"case-bytes")
            probe = base / "probe.json"
            probe.write_text(json.dumps({"tool_names": ["dpf_probe_results", "render_case_figure"]}), encoding="utf-8")
            run_dir = base / "post-demo"
            summary = init_run(
                run_dir,
                mode="post-only",
                decision="extract outlet average pressure",
                with_reviews=True,
                inputs=[f"case={src}"],
                adapter_probe=probe,
                adapter_capability="offline-reader",
                adapter_inventory_kind="offline-reader",
            )
            self.assertEqual(summary["status"], "ok")
            self.assertTrue((run_dir / ".evidence" / "reviews").is_dir())
            self.assertEqual(summary["inputs_recorded"], 1)

            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "omp_platform" / "checks" / "validate_run.py"), str(run_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            # Exit 3 means structurally clean but handover not yet closed (expected for framed skeleton).
            payload = json.loads(proc.stdout)
            self.assertEqual(payload.get("structural_problems", []), [], payload)
            self.assertEqual(proc.returncode, 3, proc.stdout)

    def test_skeleton_without_probe_does_not_invent_fake_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "audit-demo"
            init_run(run_dir, mode="audit", decision="check baseline")
            run_data = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run_data["adapters"], [])

    def test_refuses_overwrite_of_existing_run(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "fresh-demo"
            init_run(run_dir, mode="fresh-solve", decision="first")
            limits = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))["limits"]
            self.assertEqual(limits["max_iterations"], 0)
            self.assertEqual(limits["checkpoint_every"], 0)
            self.assertEqual(limits["abort"], [])
            with self.assertRaises(FileExistsError):
                init_run(run_dir, mode="fresh-solve", decision="second")

    def test_delivered_fresh_solve_requires_cfd_runner_trail(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "solve-demo"
            init_run(run_dir, mode="fresh-solve", decision="steady")
            run_path = run_dir / ".evidence" / "run.json"
            data = json.loads(run_path.read_text(encoding="utf-8"))
            data["status"] = "delivered"
            run_path.write_text(json.dumps(data), encoding="utf-8")

            def codes() -> list[str]:
                proc = subprocess.run(
                    [sys.executable, str(SCRIPTS / "omp_platform" / "checks" / "validate_run.py"), str(run_dir)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                payload = json.loads(proc.stdout)
                return [item["code"] for item in payload["structural_problems"]]

            self.assertIn("review.trail-missing", codes())
            trail = run_dir / ".evidence" / "reviews" / "decision_audit_trail.md"
            trail.parent.mkdir()
            trail.write_text("agent `cfd-runner` wrote the Fluent session\n", encoding="utf-8")
            remaining = codes()
            self.assertNotIn("review.trail-missing", remaining)
            self.assertNotIn("review.trail-writer", remaining)

if __name__ == "__main__":
    unittest.main()
