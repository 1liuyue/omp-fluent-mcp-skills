"""P1-4 frames stay off drag, separation and heat-load, and still hit the plausibility gate."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_P14_SCRIPTS = ROOT / "projects" / "p1-4-benchmark" / "scripts"
if not _P14_SCRIPTS.is_dir():
    raise unittest.SkipTest("local p1-4-benchmark scripts are excluded from portable repo")
sys.path.insert(0, str(_P14_SCRIPTS))
sys.path.insert(0, str(ROOT / "packages" / "omp-fluent-mcp" / "src"))

from p14_benchmark import (  # noqa: E402
    case_frame,
    prepare_run,
    refuse_excluded_claims,
    write_channel_mesh,
)
from p14_step import step_topology  # noqa: E402


class P14BenchmarkTests(unittest.TestCase):
    def test_frames_do_not_claim_drag_separation_or_heat(self) -> None:
        for case_id in ("poiseuille", "backward-facing-step"):
            for repeat in (1, 2, 3):
                frame = case_frame(case_id, repeat)
                self.assertEqual(frame["quantitative_claims"], [])
                self.assertEqual(frame["excluded_claims"], ["drag", "separation", "heat_load"])
                self.assertFalse(frame["premises"]["discretization_claim"])
                self.assertFalse(frame["solver_started"])
                refuse_excluded_claims(frame)

    def test_excluded_claim_is_refused(self) -> None:
        frame = case_frame("poiseuille", 1)
        frame["quantitative_claims"] = [{"kind": "drag", "name": "cd"}]
        with self.assertRaises(RuntimeError):
            refuse_excluded_claims(frame)

    def test_prepare_run_requires_the_plausibility_file(self) -> None:
        frame = case_frame("poiseuille", 1)
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            prepare_run(run, frame)
            stored = json.loads((run / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["quantitative_claims"], [])
            (run / "derived" / "setup_plausibility.json").unlink()
            from omp_platform.checks.evidence_checks.setup_plausibility import assert_setup_allows_iteration

            with self.assertRaises(RuntimeError):
                assert_setup_allows_iteration(run)

    def test_channel_mesh_counts_match_the_grid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            mesh = write_channel_mesh(Path(directory) / "channel.msh", nx=4, ny=2)
            text = mesh.read_text(encoding="utf-8")
            # 5*3 nodes = 15 = 0xf; 4*2 cells = 8.
            self.assertIn("(10 (0 1 f 0 2))", text)
            self.assertIn("(12 (0 1 8 0))", text)
            self.assertGreater(mesh.stat().st_size, 100)

    def test_step_mesh_face_count_matches_the_cells(self) -> None:
        nodes, cells, faces = step_topology(nx_up=4, nx_down=6, ny=3)
        interior = sum(face[3] != 0 for face in faces)
        boundary = len(faces) - interior
        self.assertEqual(4 * len(cells), 2 * interior + boundary)
        names = {face[4] for face in faces}
        self.assertEqual(names, {"interior", "wall-bottom", "wall-top", "wall-step", "inlet", "outlet"})
        self.assertGreater(len(nodes), 0)
