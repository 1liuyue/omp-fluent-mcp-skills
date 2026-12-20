"""P3 tests for progressive MemoryStore (L0/L1/L2, overlays, overrides) and Pitfall Replay Flywheel."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.memory import MemoryError, MemoryStore, distill_candidate, promote_candidate

ROOT = Path(__file__).resolve().parents[1]
REPO_MEMORY = ROOT / "memory"


class TestP3MemoryAndFlywheel(unittest.TestCase):
    def test_canonical_repo_memory_loads_all_pitfalls_and_concepts(self) -> None:
        store = MemoryStore(REPO_MEMORY)
        l0 = store.build_l0_index()
        pitfalls = [item for item in l0 if item["kind"] == "pitfall"]
        self.assertGreaterEqual(len(pitfalls), 34)
        self.assertGreaterEqual(len(l0), 54)

        # L1 recall by stage + query
        yplus_hits = store.recall_l1(stage="L2", query="y+", top_k=3)
        self.assertTrue(any(h["id"] == "omp-public/concepts/yplus-wall-treatment" for h in yplus_hits))

        # New atomic concept recall (OWICS / Gauss-Jacobi ultrasonic quadrature)
        owics_hits = store.recall_l1(stage="L4", query="OWICS Gauss-Jacobi", top_k=3)
        self.assertTrue(any(h["id"] == "omp-public/concepts/ultrasonic-quadrature-weights" for h in owics_hits))

        # L2 read
        card = store.read_l2("omp-public/concepts/yplus-wall-treatment")
        self.assertIn("resolved_le_1", card["body"])

        # Precision pitfall recall by Scheme symptom and code pattern
        pf_hits = store.recall_pitfalls(
            error_text="Error: unbound variable pm/boundaries in flux report",
            top_k=2,
        )
        self.assertEqual(len(pf_hits), 1)
        self.assertEqual(pf_hits[0]["id"], "omp-public/pitfalls/PF-FLUX-PM-BOUNDARIES")

        pf_fd = store.recall_pitfalls(
            error_text="AttributeError: 'LiveFieldData' object has no attribute 'get_surface_data'",
            top_k=2,
        )
        self.assertEqual(pf_fd[0]["id"], "omp-public/pitfalls/PF-PYFLUENT-043-FIELD-DATA")

        pf_rake = store.recall_pitfalls(
            error_text="Value is not in range / Error Object: (2 1000)",
            top_k=2,
        )
        self.assertEqual(pf_rake[0]["id"], "omp-public/pitfalls/PF-RAKE-POINTS-LIMIT-1000")

        pf_code = store.recall_pitfalls(
            code_snippet="task.arguments.set_state({'FileName': 'a.step'})",
            top_k=2,
        )
        self.assertEqual(pf_code[0]["id"], "omp-public/pitfalls/PF-MESH-ARGUMENTS-CACHE")

        # Natural-language keyword fallback recall when exact regex does not match
        pf_nl = store.recall_pitfalls(
            error_text="backflow species mass fraction SV_Y 2D VTK CFF",
            top_k=5,
        )
        nl_ids = {item["id"] for item in pf_nl}
        self.assertIn("omp-public/pitfalls/PF-OUTLET-BACKFLOW-SPECIES", nl_ids)
        self.assertIn("omp-public/pitfalls/PF-VTK-CFF-2D-SVY", nl_ids)
        self.assertTrue(all(any(r.startswith("keyword_fallback:") for r in item["match_reasons"]) for item in pf_nl))

        # Newly verified Fluent 24.2 SP0 / CFF / .msh pitfalls
        self.assertEqual(
            store.recall_pitfalls(error_text="Skipping zone inlet (not referenced by grid).", top_k=1)[0]["id"],
            "omp-public/pitfalls/PF-MSH-SECTION45-DEC-HEX",
        )
        self.assertEqual(
            store.recall_pitfalls(error_text="WARNING: left-handed faces detected on zone 17", top_k=1)[0]["id"],
            "omp-public/pitfalls/PF-MSH-3D-FACE-ORIENTATION",
        )
        self.assertEqual(
            store.recall_pitfalls(
                error_text="IndexError: boolean index did not match indexed array along axis 0",
                top_k=1,
            )[0]["id"],
            "omp-public/pitfalls/PF-CFF-FACES-C0-C1-LENGTH",
        )
        self.assertEqual(
            store.recall_pitfalls(error_text="Error Object: (constant is_not_in (incompressible-ideal-gas", top_k=1)[0]["id"],
            "omp-public/pitfalls/PF-SPECIES-MIXTURE-DENSITY",
        )

    def test_overlay_explicit_overrides_and_fail_closed_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_dir = root / "user_mem"
            proj_dir = root / "proj_mem"
            user_dir.mkdir()
            proj_dir.mkdir()

            # Valid user override of canonical y+ concept
            (user_dir / "custom-yplus.md").write_text(
                "---\n"
                "id: user/concepts/yplus-strict\n"
                "overrides: omp-public/concepts/yplus-wall-treatment\n"
                "kind: concept\n"
                "title: User strict y+ policy\n"
                "stage: [L2, L3]\n"
                "tags: [yplus]\n"
                "summary: User override requiring y+ <= 0.8.\n"
                "applies_to: [all]\n"
                "---\n\nStrict user y+ body.\n",
                encoding="utf-8",
            )
            store = MemoryStore(REPO_MEMORY, user_overlay=user_dir)
            resolved = store.read_l2("omp-public/concepts/yplus-wall-treatment")
            self.assertEqual(resolved["id"], "user/concepts/yplus-strict")
            self.assertEqual(resolved["layer"], "user")
            self.assertIn("Strict user y+ body.", resolved["body"])

            # Chained project -> user -> omp-public override resolves transparently
            (proj_dir / "proj-yplus.md").write_text(
                "---\n"
                "id: project/demo/yplus-ultra\n"
                "overrides: user/concepts/yplus-strict\n"
                "kind: concept\n"
                "title: Project ultra y+ policy\n"
                "stage: [L2]\n"
                "tags: [yplus]\n"
                "summary: Project override requiring y+ <= 0.5.\n"
                "applies_to: [all]\n"
                "---\n\nUltra project y+ body.\n",
                encoding="utf-8",
            )
            chained = MemoryStore(REPO_MEMORY, user_overlay=user_dir, project_overlay=proj_dir, project_slug="demo")
            res_chain = chained.read_l2("omp-public/concepts/yplus-wall-treatment")
            self.assertEqual(res_chain["id"], "project/demo/yplus-ultra")
            self.assertEqual(res_chain["layer"], "project")
            (proj_dir / "proj-yplus.md").unlink()

            # Invalid stage enum rejected
            (proj_dir / "bad-stage.md").write_text(
                "---\n"
                "id: project/demo/bad-stage\n"
                "kind: concept\n"
                "title: Bad stage\n"
                "stage: [L9]\n"
                "tags: [test]\n"
                "summary: Invalid stage.\n"
                "applies_to: [all]\n"
                "---\n\nBody.\n",
                encoding="utf-8",
            )
            with self.assertRaises(MemoryError) as st_ctx:
                MemoryStore(REPO_MEMORY, project_overlay=proj_dir, project_slug="demo")
            self.assertEqual(st_ctx.exception.code, "invalid_stage")
            (proj_dir / "bad-stage.md").unlink()

            # Dangling override must fail closed
            (proj_dir / "bad-override.md").write_text(
                "---\n"
                "id: project/demo/bad\n"
                "overrides: omp-public/does-not-exist\n"
                "kind: concept\n"
                "title: Bad override\n"
                "stage: [L2]\n"
                "tags: [test]\n"
                "summary: Points to missing upstream.\n"
                "applies_to: [all]\n"
                "---\n\nBody.\n",
                encoding="utf-8",
            )
            with self.assertRaises(MemoryError) as ctx:
                MemoryStore(REPO_MEMORY, project_overlay=proj_dir, project_slug="demo")
            self.assertEqual(ctx.exception.code, "dangling_override")

            # Wrong namespace in overlay must fail closed
            (proj_dir / "bad-override.md").write_text(
                "---\n"
                "id: omp-public/hijack\n"
                "kind: concept\n"
                "title: Hijack\n"
                "stage: [L2]\n"
                "tags: [test]\n"
                "summary: Wrong namespace.\n"
                "applies_to: [all]\n"
                "---\n\nBody.\n",
                encoding="utf-8",
            )
            with self.assertRaises(MemoryError) as ns_ctx:
                MemoryStore(REPO_MEMORY, project_overlay=proj_dir, project_slug="demo")
            self.assertEqual(ns_ctx.exception.code, "invalid_namespace")

    def test_pitfall_flywheel_distill_quarantine_and_promote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem_root = root / "memory"
            cand_dir = mem_root / "candidates"
            pit_dir = mem_root / "pitfalls"
            pit_dir.mkdir(parents=True)

            # Unsanitized sensitive string (license endpoint) must be rejected
            with self.assertRaises(MemoryError) as san_ctx:
                distill_candidate(
                    candidates_dir=cand_dir,
                    title="Bad leak",
                    solver_type="pressure-based",
                    turbulence="sst-k-omega",
                    error_code="ERR_TEST",
                    symptom_pattern="1055@lic.example.com",
                    minimal_fix="none",
                    verified_result="none",
                    evidence_ref="tx-001",
                )
            self.assertEqual(san_ctx.exception.code, "unsanitized_content")

            # Valid sanitized distillation goes to quarantine candidates/ (excluded from normal recall!)
            distilled = distill_candidate(
                candidates_dir=cand_dir,
                title="Coupled pseudo-transient oscillation",
                solver_type="pressure-based",
                turbulence="sst-k-omega",
                error_code="CONTINUITY_OSC",
                symptom_pattern="continuity.*oscillat",
                minimal_fix="Reduce pseudo-time-step factor from 1.0 to 0.25.",
                verified_result="Continuity dropped below 1e-4 within 120 iterations.",
                evidence_ref="run-001/tx-004",
            )
            self.assertEqual(distilled["status"], "quarantined")
            # Second distillation with same title/error_code does not overwrite first candidate
            distilled2 = distill_candidate(
                candidates_dir=cand_dir,
                title="Coupled pseudo-transient oscillation",
                solver_type="pressure-based",
                turbulence="sst-k-omega",
                error_code="CONTINUITY_OSC",
                symptom_pattern="continuity.*oscillat",
                minimal_fix="Second fix.",
                verified_result="Second verified.",
                evidence_ref="run-002/tx-001",
            )
            self.assertNotEqual(distilled["candidate_path"], distilled2["candidate_path"])
            store_before = MemoryStore(mem_root)
            self.assertEqual(store_before.recall_pitfalls(error_code="CONTINUITY_OSC"), [])

            # Promote after human review -> immediately recallable by tuple & symptom!
            promoted = promote_candidate(
                candidate_path=distilled["candidate_path"],
                target_pitfalls_dir=pit_dir,
                pitfall_id="PF-SOLVER-PSEUDO-DT",
                reviewer="engineer-b",
            )
            self.assertEqual(promoted["status"], "promoted")
            self.assertFalse(Path(distilled["candidate_path"]).exists())

            store_after = MemoryStore(mem_root)
            hits = store_after.recall_pitfalls(
                solver_type="pressure-based",
                turbulence="sst-k-omega",
                error_code="CONTINUITY_OSC",
                top_k=2,
            )
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["id"], "omp-public/pitfalls/PF-SOLVER-PSEUDO-DT")

    def test_cli_memory_commands(self) -> None:
        self.assertEqual(cli_main(["memory", "index", "--memory-root", str(REPO_MEMORY)]), 0)
        self.assertEqual(
            cli_main(["memory", "recall", "--memory-root", str(REPO_MEMORY), "--stage", "L2", "--query", "mesh"]),
            0,
        )
        self.assertEqual(
            cli_main(["memory", "pitfalls", "--memory-root", str(REPO_MEMORY), "--error-text", "pm/boundaries"]),
            0,
        )


if __name__ == "__main__":
    unittest.main()
