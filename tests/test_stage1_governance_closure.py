"""Stage 1 regression tests: close delivery, lineage, usage, and path security gaps."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from omp_platform.post.delivery import assess_delivery
from omp_platform.post.facts import read_assessment_facts
from omp_platform.post.report import build_offline_report
from omp_platform.store import RunStore, RunStoreError, ingest_external_run
from omp_platform.store._usage import _totals
from omp_platform.store.projections import _index_members
from omp_platform.tx.binding import compute_preview_sha256
from omp_platform.tx.transient import run_transient
from tests._assessment_run import solve


class Stage1SignoffAndDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(self.root)))

    def test_missing_figure_with_stale_report_is_stale_not_partial(self):
        store = solve(self.root)
        build_offline_report(store.run_dir)
        # Tamper a gate/event so report becomes out-of-sync while hash matches registered artifact
        store.append_event(phase="deliver", action="note", target="x", mutating=False, status="ok", detail={})
        facts = read_assessment_facts(store, depth="full")
        with patch(
            "omp_platform.post.delivery.review_figures",
            return_value=([], "missing_figure_manifest"),
        ), patch(
            "omp_platform.post.report.check_report_sync",
            return_value={"status": "stale"},
        ):
            res = assess_delivery(facts, {"figures": ["convergence_dashboard"], "report": "required"}, None)
        self.assertEqual(res["state"], "stale")


class Stage1UsageLineageAndStandardsTests(unittest.TestCase):
    def test_siblings_does_not_let_point_member_hijack_root_lineage(self):
        from omp_platform.store._lineage import _siblings

        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "proj" / "runs"
            a_pt = runs_dir / "a-point"
            b_pt = runs_dir / "b-point"
            z_root = runs_dir / "z-root"
            target = runs_dir / "new-retry"
            for d in (a_pt, b_pt, z_root, target):
                (d / ".evidence").mkdir(parents=True, exist_ok=True)
                (d / ".evidence" / "state.db").write_bytes(b"")

            store = RunStore(target)
            b_root = {
                "task_id": "t1",
                "run_id": "z-root",
                "run_dir": str(z_root.resolve()),
                "root_dir": str(z_root.resolve()),
                "parent_run_id": None,
                "parent_dir": None,
                "parent_sha256": None,
                "relationship": None,
                "family": "fam-1",
                "independent_source": False,
                "member_id": "m0",
                "study_id": None,
                "point_id": None,
            }
            b_pt_a = {
                **b_root,
                "run_id": "a-point",
                "run_dir": str(a_pt.resolve()),
                "parent_run_id": "z-root",
                "parent_dir": str(z_root.resolve()),
                "member_id": "m1",
                "study_id": "s1",
                "point_id": "p1",
            }
            b_pt_b = {
                **b_pt_a,
                "run_id": "b-point",
                "run_dir": str(b_pt.resolve()),
                "member_id": "m2",
                "point_id": "p2",
            }
            # Case 1: unscoped root z-root beats alphabetically earlier point a-point.
            by_name = {"a-point": b_pt_a, "b-point": b_pt_b, "z-root": b_root}
            fake_root = MagicMock()
            fake_root.get_kv.return_value = None
            fake_root._connect.return_value.__enter__.return_value = MagicMock()

            def _fake_ledger(_store, path):
                p = Path(path)
                m = MagicMock()
                m.run_dir = p
                m.get_kv.return_value = None
                m._connect.return_value.__enter__.return_value = MagicMock()
                return m

            with patch("omp_platform.store._lineage._ledger", side_effect=_fake_ledger), \
                 patch("omp_platform.store._lineage._birth", side_effect=lambda s: by_name.get(s.run_dir.name)), \
                 patch("omp_platform.store._lineage._registry", return_value=({}, {})):
                matches, _ = _siblings(store, family="fam-1")
                self.assertEqual(matches["t1"]["run_id"], "z-root")

            # Case 2: two distinct points with no unscoped ancestor -> task_identity_ambiguous.
            by_name_pts = {"a-point": b_pt_a, "b-point": b_pt_b}
            with patch("omp_platform.store._lineage._ledger", side_effect=_fake_ledger), \
                 patch("omp_platform.store._lineage._birth", side_effect=lambda s: by_name_pts.get(s.run_dir.name)), \
                 patch("omp_platform.store._lineage._registry", return_value=({}, {})), \
                 self.assertRaisesRegex(RunStoreError, "task_identity_ambiguous"):
                _siblings(store, family="fam-1")

    def test_pid_reuse_does_not_refund_reserved_attempt(self):
        rows = [
            {
                "attempt_id": "a1",
                "state": "reserved",
                "pid": os.getpid(),
                "process_start": 1.0,  # mismatched create_time simulates PID reuse
                "cores": 2,
                "seconds": 60.0,
            }
        ]
        # Must fail closed with process_identity_unverified, NEVER silently cancel/refund.
        with self.assertRaisesRegex(RunStoreError, "process_identity_unverified"):
            _totals(rows, {})

    def test_index_members_excludes_unpublished_pending_run(self):
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            (proj / "project.json").parent.mkdir(parents=True, exist_ok=True)
            (proj / "project.json").write_text("{}", encoding="utf-8")
            root_run = RunStore(proj / "runs" / "root")
            root_run.init_run(run_id="root", decision="root")
            pending_run = RunStore(proj / "runs" / "pending-child")
            pending_run.init_run(run_id="pending-child", decision="child")
            with root_run._connect(write=True) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO run_kv (key, value_json, updated_utc) VALUES (?, ?, ?)",
                    ("task_pending:m1", json.dumps({"run_dir": str(pending_run.run_dir.resolve())}), "2026-12-29T00:00:00Z"),
                )
            members = _index_members(proj)
            names = {p.name for p in members}
            self.assertIn("root", names)
            self.assertNotIn("pending-child", names)

    def test_transient_stage_rejects_nonfinite_dt_and_binding_types_resolve(self):
        from typing import get_type_hints

        hints = get_type_hints(compute_preview_sha256)
        self.assertIn("payload", hints)
        for bad_dt in (float("nan"), float("inf"), -1.0):
            with self.subTest(bad_dt=bad_dt), self.assertRaisesRegex(ValueError, "finite positive"):
                run_transient(
                    MagicMock(),
                    {"time_step_s": bad_dt, "num_time_steps": 1, "max_iter_per_step": 1},
                    {},
                    0,
                    lambda: None,
                    {},
                    [],
                    run_dir=Path("."),
                    checkpoint=None,
                )

    def test_ingest_external_run_blocks_ads_path(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas = root / "ok.cas.h5"
            cas.write_bytes(b"cas")
            with self.assertRaises(Exception):
                ingest_external_run(root / "r1", cas_path=str(cas) + ":ads")


if __name__ == "__main__":
    unittest.main()
