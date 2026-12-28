"""Time-step budget projections must include measured overhead and a verified progress sequence."""
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import json

from omp_platform.studies.workflow_timing import _history, estimate, time_advisory


class TimeBudget(TestCase):
    def setUp(self):
        self.limits = dict(max_wall_seconds=35, max_ram_gb=1)
        self.batches = [
            dict(batch=i, stage=0, total_steps_completed=i*2, time_step_s=.1, step_count=2,
                 decision="continue" if i < 6 else "time_steps_completed",
                 inner_iterations=4, batch_elapsed_s=2 if i < 6 else 3)
            for i in range(1, 7)]
        self.rows = [dict(row, tx_id="solve", elapsed_s=t, peak_sampled_rss_bytes=500,
                          min_free_disk_bytes=4000) for row, t in zip(self.batches, (7, 10, 13, 16, 19, 23))]
        self.job = dict(job_id="worker", latest=self.rows[-1], generation=1, updated_utc="2026-01-01T00:00:25Z")

    def test_overhead_and_late_slowdown_use_full_intervals(self):
        result = estimate(self.rows, self.batches, "solve", 25, self.limits)
        self.assertEqual(result["startup_first_sample_and_final_overhead_s"], 7)
        self.assertEqual(result["full"]["mean_outside_batch_s"], 1)
        self.assertEqual(result["full"]["inner_iterations_per_step"], 2)
        self.assertEqual(result["full"]["projected_wall_s"], 38)
        self.assertEqual(result["last_fifth"]["projected_wall_s"], 46)
        self.assertTrue(result["timeout_risk"])
        limits = dict(self.limits, max_wall_seconds=40)
        self.assertTrue(estimate(self.rows, self.batches, "solve", 25, limits)["timeout_risk"])
        self.assertFalse(estimate(self.rows, self.batches, "solve", 25,
                                  dict(limits, max_wall_seconds=46))["timeout_risk"])

    def test_refuse_missing_or_changed_samples_and_impossible_clocks(self):
        for change in (dict(tx_id="another"), dict(batch=3), dict(elapsed_s=8), dict(elapsed_s=0),
                       dict(batch_elapsed_s=1), dict(elapsed_s=float("nan")), dict(peak_sampled_rss_bytes=499),
                       dict(min_free_disk_bytes=4001), dict(peak_sampled_rss_bytes=float("inf"))):
            rows = deepcopy(self.rows)
            rows[1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                estimate(rows, self.batches, "solve", 25, self.limits)
        with self.assertRaises(ValueError):
            estimate(self.rows[:-1], self.batches, "solve", 25, self.limits)
        with self.assertRaises(ValueError):
            estimate(self.rows, self.batches, "solve", 22, self.limits)

    def test_reject_interrupted_job_changed_latest_and_wrong_decisions(self):
        from unittest.mock import MagicMock
        store = MagicMock()
        sql = store._connect.return_value.__enter__.return_value.execute
        events = [dict(action="solve_job:submit", status="queued"),
                  dict(action="solve_job:claim", status="running", utc="2026-01-01T00:00:00Z")]
        events.extend(dict(action="sample", status=r["decision"], detail_json=json.dumps(r)) for r in self.rows)
        events.append(dict(action="solve_job:completed", status="completed", utc=self.job["updated_utc"]))
        sql.return_value.fetchall.return_value = events
        self.assertEqual(_history(store, self.job), (self.rows, 25))
        for change in (dict(generation=2), dict(latest=None), dict(updated_utc="2026-01-01T00:01:01Z")):
            with self.assertRaises(ValueError):
                _history(store, dict(self.job, **change))
        events[3]["status"] = "paused"
        with self.assertRaises(ValueError):
            _history(store, self.job)

    def test_preflight_only_uses_the_previous_pinned_clock_without_submitting(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from omp_fluent_mcp.network_queue import schedule
        from omp_platform.studies.workflow import digest
        from omp_platform.store import sha256_file
        request = Path(__file__).resolve()
        group = MagicMock(plan={"level": 3}, clocks=[Path("a"), Path("b"), Path("c")])
        group.sources = {p: "pin" for p in group.clocks}
        spec = dict(resource_limits=dict(max_cores=4), source=dict(cell_count=100))
        args = SimpleNamespace(root=request.parent, request=request, request_sha256=sha256_file(request),
                               plan_sha256=digest(group.plan), action="schedule", disk_reference=request.name,
                               output=None, manifest_sha256=None, ledger=None, ledger_sha256=None,
                               release=None, run_id=None, prune_obsolete_segments=False)
        module = "omp_fluent_mcp.network_queue."
        with patch(module + "prepare", return_value=group), patch(module + "_next") as pick, \
                patch(module + "_snapshot", return_value=dict(spec=spec)), \
                patch(module + "plan_disk", return_value=dict(snapshot_sha256="pin", fits_frequent=True)), \
                patch(module + "_required", return_value=["solve"]), \
                patch(module + "host_budget_advisory", return_value=dict(would_pass_admission=True)), \
                patch(module + "time_advisory", return_value=dict(status="advisory", timeout_risk=True)) as timing, \
                patch(module + "_advance") as advance:
            store = MagicMock(run_dir=group.clocks[0])
            store.get_active_grant.return_value = None
            pick.return_value = (store, "transient", None)
            self.assertEqual(schedule(args)["time_advisory"]["reason"], "first_time_level")
            timing.assert_not_called()
            store.run_dir = group.clocks[2]
            result = schedule(args)
            timing.assert_called_once_with(group.clocks[1], spec)
            self.assertEqual(result["blockers"], ["independent_grant_required"])
            self.assertTrue(result["time_advisory"]["timeout_risk"])
            advance.assert_not_called()

    def test_bound_pair_only_and_missing_telemetry_never_returns_a_prediction(self):
        first = dict(num_time_steps=12, time_step_s=.1, batch_time_steps=2)
        spec = dict(solution=dict(stages=[first]), resource_limits=dict(self.limits, max_cores=4))
        target = deepcopy(spec)
        target["solution"]["stages"] = [dict(num_time_steps=24, time_step_s=.05, batch_time_steps=4)]
        receipt = dict(stages=[dict(steps_completed=12, batches=self.batches)])
        data = (None, None, dict(spec=spec), receipt, dict(tx_id="solve"), self.job, None)
        module = "omp_platform.studies.workflow_timing."
        previous = Path("previous")
        with patch(module + "_load", return_value=data), patch(module + "_identity", return_value={}), \
                patch(module + "_history", return_value=(self.rows, 25)) as history:
            self.assertEqual(time_advisory(previous, target)["full"]["projected_wall_s"], 38)
            history.return_value = (self.rows[:-1], 25)
            self.assertEqual(time_advisory(previous, target)["status"], "unavailable")
            target["resource_limits"]["max_cores"] = 1
            self.assertEqual(time_advisory(previous, target)["reason"], "core_limit_changed")
            target["solution"]["stages"][0]["time_step_s"] = .02
            with self.assertRaisesRegex(ValueError, "unpaired"):
                time_advisory(previous, target)
