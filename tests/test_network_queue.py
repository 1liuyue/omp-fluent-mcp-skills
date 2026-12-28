"""Scheduling contracts. These tests never grant permissions or launch Fluent."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from omp_fluent_mcp.network_queue import _advance, _blockers, _next, schedule
from omp_platform.studies.workflow import digest


def active():
    return dict(grant_id="one",approval_method="oob-cli",scope="write-approved",allow_actions=["solve"])


def queued():
    return dict(job_id="invocation",grant_id="one",state="queued")


class NetworkQueueTests(unittest.TestCase):
    def test_blockers_are_cumulative_and_queued_jobs_cannot_switch_grants(self):
        spec = dict(physics={},solution={})
        def reasons(grant,job=None,ok=True):
            return _blockers(spec,job,grant,dict(fits_frequent=ok),dict(would_pass_admission=ok))
        self.assertEqual(reasons(active(),queued()),[])
        for choice in (None,dict(active(),scope="read-only"),dict(active(),allow_actions=["mesh"]),
                       dict(active(),approval_method=None),dict(active(),grant_id="two")):
            self.assertEqual(reasons(choice,queued()),["independent_grant_required"])
        self.assertEqual(len(reasons(None,ok=False)),3)
        spec["figures"] = ["profile"]
        self.assertIn("independent_grant_required",reasons(active()))

    def test_interruption_or_halt_never_dispatches_later_levels(self):
        group = SimpleNamespace(steady=[Path("a"),Path("b")],clocks=[])
        with patch("omp_fluent_mcp.network_queue.RunStore") as cls:
            store = cls.return_value
            store.get_recovery_state.return_value = dict(halted=True)
            with self.assertRaisesRegex(ValueError,"halted"):
                _next(group)
            store.get_recovery_state.return_value = {}
            for state in ("failed","claimed","resumable","blocked","unknown-interrupted"):
                store.get_kv.return_value = dict(state=state)
                with self.assertRaisesRegex(ValueError,"supervision"):
                    _next(group)
            store.get_kv.return_value = None
            self.assertEqual(_next(group),(store,"steady",None))

    def test_completed_steady_solution_must_match_restart_before_first_transient(self):
        group = SimpleNamespace(steady=[Path("steady")],clocks=[Path("clock")],
                                plan=dict(restart=dict(cas_sha256="x",dat_sha256="y",cells=20)))
        steady, clock = MagicMock(),MagicMock()
        for store in (steady,clock):
            store.get_recovery_state.return_value = None
        steady.get_kv.return_value = dict(state="completed")
        clock.get_kv.return_value = None
        receipt = dict(cas_sha256="x",dat_sha256="old")
        anchor = dict(spec=dict(source=dict(cell_count=20)))
        with patch("omp_fluent_mcp.network_queue.RunStore",side_effect=[steady,steady,clock]), \
             patch("omp_fluent_mcp.network_queue._load",return_value=(None,None,anchor,receipt,None,None,None)):
            with self.assertRaisesRegex(ValueError,"ambiguous_steady_seed"):
                _next(group)
            receipt.update(dat_sha256="y")
            self.assertEqual(_next(group),(clock,"transient",None))

    def test_dispatch_uses_worker_and_never_resubmits_queued_jobs(self):
        for original in (None,queued()):
            with self.subTest(original=original):
                store = MagicMock(run_dir=Path("r"))
                store.get_kv.side_effect = [original,queued()]
                store.get_active_grant.return_value = active()
                done = dict(queued(),state="completed",detail="transaction")
                with patch("omp_fluent_mcp.network_queue.handle_solve_submit",
                           return_value=dict(status="ok",job=queued())) as submit, \
                     patch("omp_fluent_mcp.network_queue.handle_solve_run",return_value=done) as worker, \
                     patch("omp_fluent_mcp.network_queue._load",return_value=(done,"oob-cli")):
                    result = _advance(store,original,Path("ref"),active())
                    self.assertEqual(result["transaction_id"],"transaction")
                    self.assertEqual(submit.call_count,int(original is None))
                    worker.assert_called_once_with(Path("r"),disk_reference=Path("ref"))

    def test_pruning_requires_explicit_delivery_and_separate_receipt(self):
        self.assertEqual(_blockers(dict(physics={},solution={}),None,active(),dict(fits_frequent=True),
                                    dict(would_pass_admission=True),prune=True),["independent_grant_required"])
        store = MagicMock(run_dir=Path("r"))
        with self.assertRaisesRegex(ValueError,"requires_delivery"):
            _advance(store,None,Path("ref"),active(),prune=True)
        grant = dict(active(),allow_actions=["solve","deliver"])
        store.get_active_grant.return_value = grant
        store.get_kv.return_value = queued()
        done = dict(queued(),state="completed",detail="tx")
        valid = dict(status="cleaned",dry_run=False,verdict="EVIDENCE-COMPLETE",
                     deleted=["a","b","c"],deleted_file_bytes=705)
        for outcome,confirmed in ((dict(done,cleanup=valid),True),
                                  (dict(done,cleanup=dict(valid,dry_run=True)),False),
                                  (dict(done,cleanup=dict(valid,deleted_file_bytes=None)),False),
                                  (dict(done,cleanup_error="dependencies_changed"),False),(done,False)):
            with self.subTest(outcome=outcome), \
                 patch("omp_fluent_mcp.network_queue.handle_solve_submit") as submit, \
                 patch("omp_fluent_mcp.network_queue.handle_solve_run",return_value=outcome) as worker, \
                 patch("omp_fluent_mcp.network_queue._load",return_value=(done,"oob-cli")):
                result = _advance(store,queued(),Path("ref"),grant,prune=True)
                submit.assert_not_called()
                worker.assert_called_once_with(Path("r"),disk_reference=Path("ref"),prune_obsolete=True)
                self.assertEqual(result["state"],"completed")
                if confirmed:
                    self.assertEqual(result["retention"],dict(status="cleaned",removed_files=3,reclaimed_bytes=705))
                else:
                    self.assertEqual(result["retention"]["status"],"unconfirmed")

    def test_changed_job_or_grant_stops_before_worker(self):
        store = MagicMock(run_dir=Path("r"))
        store.get_kv.return_value = queued()
        store.get_active_grant.return_value = None
        with patch("omp_fluent_mcp.network_queue.handle_solve_run") as run:
            with self.assertRaisesRegex(ValueError,"grant_changed"):
                _advance(store,queued(),Path("ref"),active())
            store.get_active_grant.return_value = active()
            store.get_kv.side_effect = [queued(),dict(queued(),job_id="another")]
            with self.assertRaisesRegex(ValueError,"queue_changed"):
                _advance(store,queued(),Path("ref"),active())
            run.assert_not_called()

    def test_advance_requires_exact_next_id_before_disk_reference_access(self):
        group = SimpleNamespace(plan=dict(v=1))
        args = SimpleNamespace(action="advance",plan_sha256=digest(group.plan),root=Path.cwd(),
                               request="index",request_sha256="p",run_id="later",disk_reference="absent",
                               release=None,output=None,manifest_sha256=None,ledger=None,ledger_sha256=None)
        with patch("omp_fluent_mcp.network_queue.prepare",return_value=group), \
             patch("omp_fluent_mcp.network_queue._next",return_value=(SimpleNamespace(run_dir=Path("next")),
                                                                     "steady",None)), \
             patch("omp_fluent_mcp.network_queue._advance") as worker:
            with self.assertRaisesRegex(ValueError,"unexpected_next_run"):
                schedule(args)
            args.run_id = None
            with self.assertRaisesRegex(ValueError,"schedule_arguments"):
                schedule(args)
            args.action = "schedule"
            args.plan_sha256 = "0"*64
            with self.assertRaisesRegex(ValueError,"plan_changed"):
                schedule(args)
            worker.assert_not_called()
