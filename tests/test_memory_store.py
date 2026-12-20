"""Offline tests for the project-independent progressive-disclosure memory store."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.memory_store import (
    DEFAULT_MAX_TOKENS,
    get_card,
    list_index,
    promote_candidate,
    propose_candidate,
    resolve_pack,
    validate_store,
)


class MemoryStoreTests(unittest.TestCase):
    def test_builtin_store_validates_and_projects_pitfalls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = validate_store(user_dir=Path(td))
            self.assertEqual(rep["status"], "PASS", rep["problems"])
            idx = list_index(user_dir=Path(td))
            self.assertEqual(idx["layer"], "core")
            self.assertLess(idx["estimated_tokens"], 900)
            self.assertEqual(idx["count"], 14)
            self.assertGreater(idx["projections"]["pitfall"], 0)
            self.assertGreater(idx["projections"]["glossary"], 0)
            self.assertGreater(idx["projections"]["contract"], 0)
            self.assertTrue(all(set(e.keys()) == {"id", "kind", "status", "gist", "tags"} for e in idx["entries"]))
            full_idx = list_index(include_projections=True, user_dir=Path(td))
            self.assertTrue(any(e["id"].startswith("pitfall:") for e in full_idx["entries"]))

    def test_l1_resolve_respects_budget_and_omits_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pack = resolve_pack({"stage": "solve", "time_model": "steady"}, max_tokens=160, user_dir=Path(td))
            self.assertEqual(pack["level"], "L1")
            self.assertLessEqual(pack["max_tokens"], 160)
            self.assertTrue(pack["refs"])
            self.assertTrue(pack["omitted_ids"])
            self.assertFalse(pack["physical_signoff"])

    def test_propose_rejects_project_paths_and_requires_promote(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            u_dir = Path(td)
            bad = propose_candidate(
                {
                    "id": "preset.bad.path",
                    "kind": "preset",
                    "gist": "Leaky path",
                    "tags": ["bad"],
                    "source": {"type": "test"},
                    "note": r"from E:\case\omp\projects\stack-legacy\runs\20261208T023000Z",
                },
                user_dir=u_dir,
            )
            self.assertEqual(bad["status"], "error")
            self.assertIn("windows_abs_path", str(bad["problems"]))
            self.assertIn("project_slug_ref", str(bad["problems"]))
            self.assertIn("run_timestamp", str(bad["problems"]))

            good_card = {
                "id": "preset.fluid.water_20c",
                "kind": "preset",
                "gist": "Liquid water 20C incompressible defaults",
                "tags": ["fluid", "water"],
                "applies_when": {"fluid": "water", "stage": ["frame"]},
                "value": {"rho": 998.2, "mu": 1.002e-3},
                "units": {"rho": "kg/m^3", "mu": "Pa*s"},
                "source": {"type": "handbook", "ref": "standard-water-20c"},
                "supersedes": None,
            }
            prop = propose_candidate(good_card, user_dir=u_dir)
            self.assertEqual(prop["status"], "ok")
            # Candidate must NOT auto-populate L1 defaults before promote.
            before = resolve_pack({"fluid": "water", "stage": "frame"}, user_dir=u_dir)
            self.assertNotIn("rho", before["defaults"])

            prom = promote_candidate("preset.fluid.water_20c", reviewer="alice", user_dir=u_dir)
            self.assertEqual(prom["status"], "ok")
            after = resolve_pack({"fluid": "water", "stage": "frame"}, user_dir=u_dir)
            self.assertEqual(after["defaults"]["rho"], 998.2)
            self.assertTrue(any(r["id"] == "preset.fluid.water_20c" and r["layer"] == "user" for r in after["refs"]))

            # L2 fetch returns full card with sha256.
            full = get_card("preset.fluid.water_20c", user_dir=u_dir)
            self.assertIsNotNone(full)
            self.assertEqual(len(full["sha256"]), 64)

    def test_conflicting_active_keys_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            u_dir = Path(td)
            card = {
                "id": "preset.convergence.override_test",
                "kind": "preset",
                "gist": "Conflicting continuity target",
                "tags": ["convergence"],
                "applies_when": {"time_model": "steady", "stage": ["solve"]},
                "value": {"continuity_target": 1e-6},
                "units": {"continuity_target": "1"},
                "source": {"type": "test"},
                "supersedes": None,
            }
            self.assertEqual(propose_candidate(card, user_dir=u_dir)["status"], "ok")
            self.assertEqual(promote_candidate(card["id"], reviewer="alice", user_dir=u_dir)["status"], "ok")
            res = resolve_pack({"time_model": "steady", "stage": "solve"}, max_tokens=DEFAULT_MAX_TOKENS, user_dir=u_dir)
            self.assertEqual(res["status"], "conflict")
            self.assertTrue(res["conflicts"])
            self.assertNotIn("continuity_target", res["defaults"])
            card2 = {**card, "id": "preset.convergence.override_test_2", "value": {"continuity_target": 1e-5}}
            self.assertEqual(propose_candidate(card2, user_dir=u_dir)["status"], "ok")
            self.assertEqual(promote_candidate(card2["id"], reviewer="bob", user_dir=u_dir)["status"], "ok")
            res2 = resolve_pack({"time_model": "steady", "stage": "solve"}, max_tokens=DEFAULT_MAX_TOKENS, user_dir=u_dir)
            self.assertEqual(res2["status"], "conflict")
            self.assertNotIn("continuity_target", res2["defaults"])

    def test_promote_rejects_invalid_card_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = promote_candidate("../evil", reviewer="alice", user_dir=Path(td))
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error_code"], "invalid_memory_entry")

    def test_candidate_does_not_shadow_active_card_and_validate_catches_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            u_dir = Path(td)
            colliding = {
                "id": "preset.convergence.steady_defaults",
                "kind": "preset",
                "gist": "Unpromoted candidate with same ID",
                "tags": ["convergence"],
                "applies_when": {"time_model": "steady", "stage": ["solve"]},
                "value": {"continuity_target": 1e-9},
                "units": {"continuity_target": "1"},
                "source": {"type": "test"},
                "supersedes": None,
            }
            self.assertEqual(propose_candidate(colliding, user_dir=u_dir)["status"], "ok")
            # Active built-in card must remain in force until explicit promotion.
            pack = resolve_pack({"time_model": "steady", "stage": "solve"}, user_dir=u_dir)
            self.assertEqual(pack["status"], "ok")
            self.assertEqual(pack["defaults"]["continuity_target"], 1e-4)
            card = get_card("preset.convergence.steady_defaults", user_dir=u_dir)
            self.assertEqual(card["layer"], "builtin")
            rep = validate_store(user_dir=u_dir)
            self.assertEqual(rep["status"], "FAIL")
            self.assertTrue(any("without supersedes" in p["error"] for p in rep["problems"]))

            # Same-ID update with explicit supersedes is allowed in candidates/.
            colliding_sup = {**colliding, "supersedes": colliding["id"]}
            self.assertEqual(propose_candidate(colliding_sup, user_dir=u_dir)["status"], "ok")
            self.assertEqual(validate_store(user_dir=u_dir)["status"], "PASS")

            # Duplicate IDs inside the same user bucket must be detected by validate_store().
            active_dir = u_dir / "active"
            active_dir.mkdir(parents=True, exist_ok=True)
            dup_card = {
                "id": "concept.user.dup_test",
                "kind": "concept",
                "gist": "Duplicate test card",
                "tags": ["dup"],
                "status": "active",
                "physical_signoff": False,
                "source": {"type": "test"},
            }
            (active_dir / "a.json").write_text(json.dumps({"entries": [dup_card]}), encoding="utf-8")
            (active_dir / "b.json").write_text(json.dumps({"entries": [dup_card]}), encoding="utf-8")
            rep_dup = validate_store(user_dir=u_dir)
            self.assertEqual(rep_dup["status"], "FAIL")
            self.assertTrue(any("duplicate id in user/active" in p["error"] for p in rep_dup["problems"]))

    def test_mcp_memory_card_resource_handles_pitfall_colon_id(self) -> None:
        import asyncio
        from pyfluent_mcp_compat.server import CompatSolveMCP

        pid = next(e["id"] for e in list_index(layer="pitfall")["entries"] if e["id"].startswith("pitfall:"))
        srv = CompatSolveMCP()
        res = asyncio.run(srv.read_resource(f"omp://memory/card/{pid}"))
        self.assertIn(pid, str(res))
        gloss = asyncio.run(srv.read_resource("omp://memory/index/glossary"))
        self.assertIn("glossary:", str(gloss))

    def test_projections_include_glossary_and_contracts_without_bloating_l1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            idx = list_index(layer="all", user_dir=Path(td))
            ids = [e["id"] for e in idx["entries"]]
            self.assertTrue(any(i.startswith("glossary:") for i in ids))
            self.assertTrue(any(i.startswith("contract:") for i in ids))
            g_id = next(i for i in ids if i.startswith("glossary:"))
            card = get_card(g_id, user_dir=Path(td))
            self.assertEqual(card["layer"], "glossary")
            c_id = next(i for i in ids if i.startswith("contract:"))
            c_card = get_card(c_id, user_dir=Path(td))
            self.assertTrue(str(c_card.get("resource_uri", "")).startswith("omp://docs/"))
            # L1 pack stays structured and lean (<800 tokens, no glossary/contract dump).
            pack = resolve_pack({"stage": "frame", "time_model": "steady"}, user_dir=Path(td))
            self.assertEqual(pack["status"], "ok")
            self.assertLessEqual(pack["estimated_tokens"], DEFAULT_MAX_TOKENS)
            self.assertFalse(any(r["id"].startswith(("glossary:", "contract:")) for r in pack["refs"]))

    def test_init_run_records_memory_refs_without_overwriting_config(self) -> None:
        from omp_platform.checks.init_run import init_run

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "case-mem-1220-1130"
            init_run(run_dir, mode="resume", decision="verify memory refs", time_model="steady", with_reviews=False)
            rec = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))
            self.assertIn("memory", rec)
            self.assertEqual(rec["memory"]["status"], "ok")
            self.assertTrue(rec["memory"]["refs"])
            # Explicit limits stay unauthorized/zero (memory never overrides run config).
            self.assertEqual(rec["limits"]["max_iterations"], 0)

    def test_cli_memory_validate_and_resolve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rc = cli_main(["memory", "--user-dir", td, "validate"])
            self.assertEqual(rc, 0)
            rc2 = cli_main(["memory", "--user-dir", td, "resolve", "--stage", "frame", "--max-tokens", "800"])
            self.assertEqual(rc2, 0)


if __name__ == "__main__":
    unittest.main()
