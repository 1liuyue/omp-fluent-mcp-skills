"""Verify immutable mesh reuse and study isolation around the native grid preflight."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omp_platform.meshing.internal_flow import register_flow
from omp_platform.meshing.network_rerun import prepare_network_rerun
from omp_platform.project.manager import verify_live_project
from omp_platform.store import RunStore, sha256_file


class MatchedRerun(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "extended"
        self.plan = self.root / "plan.md"
        self.plan.write_text("Increase iteration cap only")
        step = self.root / "pipe.step"
        step.write_text("CAD fixture")
        task = self.root / "task.md"
        task.write_text("Original prompt")
        files = [(p, kind, sha256_file(p)) for p, kind in ((task, "prompts"), (step, "geometry"))]
        recipe = dict(density_kg_m3=997., viscosity_pa_s=.001, intensity=.05, viscosity_ratio=10.,
                      diameter_m=.04, residual_limit=.001, iterations=80, inlets={"feed": 1.},
                      outlets={"exit": 0.})
        limits = dict(max_cores=2, max_ram_gb=4., min_free_disk_gb=3., max_wall_seconds=900)
        self.runs = []
        levels = []
        for i in range(3):
            mesh = self.root / f"grid-{i}.msh"
            mesh.write_text(f"Mesh fixture {i}")
            new = register_flow(self.root / f"base-{i}", mesh, recipe, dict(cell_count=100*3**i), limits, files)
            run = Path(new["run_dir"])
            self.runs.append(run)
            levels.append(dict(snapshot_sha256=sha256_file(run / "input/spec-snapshot.json"),
                               mesh_sha256=sha256_file(mesh), native_sha256=str(i)*64))
        self.preflight = dict(levels=levels, step_sha256=sha256_file(step))

    def run_study(self, *, output=None, iterations=160, after=None):
        with patch("omp_platform.meshing.network_rerun.network_grid_study",
                   side_effect=[self.preflight, after or self.preflight]):
            return prepare_network_rerun(self.runs, [None]*3, output or self.out, iterations=iterations,
                                         prompt=self.plan)

    def test_new_projects_are_independent_and_parent_inputs_are_unchanged(self):
        def inputs():
            return {p: sha256_file(p) for r in self.runs for p in (r.parent.parent / "inputs").rglob("*")
                    if p.is_file()}
        initial = inputs()
        outcome = self.run_study()
        self.assertEqual(initial, inputs())
        for i, child in enumerate(map(Path, outcome["runs"])):
            store = RunStore(child)
            anchor = store.verify_spec_snapshot_integrity()
            verify_live_project(store, anchor)
            spec = anchor["spec"]
            self.assertEqual(spec["source"]["sha256"], self.preflight["levels"][i]["mesh_sha256"])
            self.assertEqual(spec["solution"]["stages"][0]["iterations"], 160)
            self.assertEqual(spec["solution"]["initialization"], "hybrid")
            self.assertFalse(store.get_active_grant())
            self.assertFalse(store.get_kv("solve_job"))
            root = child.parent.parent / "inputs"
            meta = json.loads((root / "reference/discretization.json").read_bytes())
            self.assertEqual(meta["recipe"]["budget_study"]["parent_iterations"], 80)
            self.assertEqual(sha256_file(root / "prompts/plan.md"), outcome["prompt_sha256"])
        with self.assertRaisesRegex(ValueError, "independent_new"):
            self.run_study()

    def test_no_partial_study_on_digest_change_or_invalid_limit(self):
        after = deepcopy(self.preflight)
        after["levels"][2]["native_sha256"] = "a"*64
        with self.assertRaisesRegex(ValueError, "grid_changed"):
            self.run_study(after=after)
        for n in (80, 40, True, 100.5):
            with self.assertRaisesRegex(ValueError, "higher_iteration"):
                self.run_study(iterations=n)
        for path in (self.runs[0] / "another", self.root / "inputs/another"):
            with self.assertRaisesRegex(ValueError, "independent_new"):
                self.run_study(output=path)
        self.preflight["levels"][0]["snapshot_sha256"] = "f"*64
        with self.assertRaisesRegex(ValueError, "commitment_mismatch"):
            self.run_study()
        self.assertFalse(self.out.exists())
