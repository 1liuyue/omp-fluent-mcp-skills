"""Checks for on-demand progress. Worker sample events and the history file may advance at different times."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from omp_platform.convergence.criteria import convergence_plan
from omp_platform.post.transient_progress import _progress, transient_summary
from omp_platform.store import RunStore, sha256_file


class Progress(TestCase):
    def setUp(self):
        self.stage = dict(time_mode="transient", time_step_s=.1, max_iter_per_step=10,
                          num_time_steps=13, batch_time_steps=2,
                          transient_monitor=dict(batch_time_steps=4, min_samples=4, min_window_s=.6,
                                                 burn_in_time_s=.4))
        self.spec = dict(solution=dict(stages=[self.stage]), bindings={"feed": {"zone": "inlet"}},
                         boundaries={"feed": {"kind": "velocity-inlet"}})
        self.rows = [
            dict(stage=0, batch=i, decision="continue" if i < 7 else "time_steps_completed",
                 step_count=n, steps_parsed=n, total_steps_completed=s, remaining_steps=13-s,
                 time_step_s=.1, flow_time_s=s/10, inner_iterations=n+1,
                 all_inner_converged=True, unconverged_steps=[], measurements={},
                 metrics=dict(net_mass_flow_kg_s=1.), fluxes={"inlet": dict(mass_flow_kg_s=1.)})
            for i, (s, n) in enumerate([(2,2),(4,2),(6,2),(8,2),(10,2),(12,2),(13,1)], 1)]

    def test_clock_before_burn_in_at_boundary_and_partial_last_batch(self):
        plan, = convergence_plan(self.spec)
        self.assertEqual((plan["max_inner_iterations"], plan["batch_steps"]), (130, 2))
        self.assertFalse(plan["statistical_early_stop"])
        for count, active, span in [(1, 0, None), (2, 1, 0.), (3, 2, .2), (5, 4, .6), (7, 6, .9)]:
            view = _progress(self.spec, self.rows[:count])
            self.assertEqual(view["active_samples"], active)
            self.assertEqual(view["missing_samples"], max(0, 4-active))
            self.assertEqual(view["actual_inner_iterations"], min(count*2, 13)+count)
            if span is None:
                self.assertIsNone(view["observed_span_s"])
            else:
                self.assertAlmostEqual(view["observed_span_s"], span)
            self.assertEqual(view["half_windows"] is None, count < 5)
            self.assertNotIn("verdict", view)
        self.assertEqual(view["remaining_steps"], 0)
        self.assertFalse(view["rms_convergence_assessed"])
        self.assertEqual(view["window_reason"], "half_window_mean_drift_within_tolerance")
        self.assertEqual(view["half_windows"]["net_mass_flow_kg_s"]["first_half_rms"], 0.)

    def test_invalid_or_missing_samples_never_count(self):
        for changes in [dict(total_steps_completed=True), dict(flow_time_s=.61), dict(time_step_s=True),
                        dict(batch=1), dict(steps_parsed=1), dict(inner_iterations=21), dict(step_count=0),
                        dict(metrics={}), dict(metrics={"net_mass_flow_kg_s": True}), dict(remaining_steps=-1),
                        dict(fluxes={"inlet": {"mass_flow_kg_s": float("nan")}}), dict(all_inner_converged=None)]:
            rows = deepcopy(self.rows)
            rows[2].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                _progress(self.spec, rows)
        rows = deepcopy(self.rows)
        rows[2].update(all_inner_converged=False, unconverged_steps=[6])
        self.assertEqual(_progress(self.spec, rows)["window_reason"], "unconverged_inner_time_steps")
        self.assertEqual(_progress(self.spec, rows)["unconverged_steps"], 1)

    def test_live_and_rolled_back_results_require_matching_published_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp))
            store.init_run(decision="monitor test")
            grant = store.propose_grant(scope="write-approved", allow_actions=["solve"])
            store.approve_grant_oob(nonce=grant["challenge_nonce"], grantor="test")
            store.transition_solve_job("J", "submit", grant_id=grant["grant_id"], preview_sha256="P")
            job = store.transition_solve_job("J", "claim", worker="W")
            tx, _ = store.begin_transaction(idempotency_key="J", layer="solve", preview_sha256="P",
                                            request={}, worker="W")
            path = store.run_dir / "solve/time_history.jsonl"
            path.parent.mkdir(exist_ok=True)
            for row in self.rows[:3]:
                row["transcript"] = "solve/record"
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row)+"\n")
                pending = transient_summary(store, job, [], self.spec)
                self.assertIsNone(pending["latest"])
                job = store.heartbeat("W", observation=dict(row, tx_id=tx["tx_id"]))
                out = transient_summary(store, job, [], self.spec)
                self.assertTrue(out["progress"]["advisory_only"])
                self.assertEqual(out["progress"]["job_state"], "running")
                self.assertEqual(out["progress"]["transaction_status"], "pending")
                self.assertEqual(out["sample_count"], row["batch"])
                self.assertEqual(out["time_history_sha256"], sha256_file(path))
            self.assertIsNone(transient_summary(store, job, [], None)["latest"])
            store.finalize_transaction(tx_id=tx["tx_id"], status="rolled_back")
            blocked = store.transition_solve_job("J", "blocked", worker="W", detail="test")
            stale = transient_summary(store, job, [], self.spec)
            self.assertIsNone(stale["latest"])
            self.assertNotIn("job_state", stale["progress"])
            out = transient_summary(store, blocked, [], self.spec)
            self.assertEqual(out["progress"]["job_state"], "blocked")
            self.assertEqual(out["progress"]["transaction_status"], "rolled_back")
            self.assertIsNone(out["stats_window"])
            original = path.read_bytes()
            for data in [original+b'{"unfinished":', original.replace(b'"batch": 2', b'"batch": 3'),
                         original.replace(b', "transcript": "solve/record"', b''), original.replace(b'"batch": 1', b'"batch": true'),
                         original.splitlines()[0], original+b'{"batch": 1, "batch": 1}']:
                path.write_bytes(data)
                bad = transient_summary(store, blocked, [], self.spec)
                self.assertIsNone(bad["sample_count"])
                self.assertNotIn("active_samples", bad["progress"])
            path.unlink()
            self.assertEqual(transient_summary(store, blocked, [], self.spec)["progress"]["reason"],
                             "missing_transient_history")

    def test_short_budget_and_full_cadence_are_distinct(self):
        for stride, streak, limit, first, span in [(10,3,800,80,20), (10,3,71,71,11), (10,3,70,None,None),
                                                   (1,3,800,53,2), (1,21,800,71,20), (10,1,60,60,0)]:
            monitor = dict(batch_iterations=stride, consecutive=streak, window=2, min_span_iterations=50,
                           residual_limits={"continuity": .001})
            plan, = convergence_plan({"solution": {"stages": [dict(iterations=limit, monitor=monitor)]}})
            self.assertEqual(plan.get("earliest_scheduled_stop"), first)
            self.assertEqual(plan.get("confirmation_span_iterations"), span)
            self.assertEqual(plan["acceptance_possible"], first is not None)
