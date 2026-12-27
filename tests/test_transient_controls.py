"""Single-factor sensitivity, sampling clocks and storage admission."""
from copy import deepcopy
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli_ops import handle_solve_run
from omp_platform.post.transient_controls import _Control, _paired, _responses
from omp_platform.project.cleanup import CleanupError
from omp_platform.project.disk_plan import _forecast, _history_bytes, _schedule
from omp_platform.store import sha256_file


class PairedControls(unittest.TestCase):
    def make(self, *, cores=4, limit=.001, last=30, stride=3, amplitude=2.):
        policy = dict(mean_rel_tol=.02, mean_abs_tol=0., min_samples=8)
        identity = dict(source=dict(sha256="case", data_sha256="data"),
                        solution=dict(stages=[dict(transient_monitor=policy)]))
        rows = [dict(step=i, time_s=i/1000, metrics={"drop_pa:i:o": 10+amplitude*(-1)**i})
                for i in range(3, last+1, stride)]
        evidence = dict(run_id="trial", snapshot_sha256="s", receipt_sha256="r", time_history_sha256="h",
                        cas_sha256="c", dat_sha256="d", time_step_s=.001, steps=last,
                        iterations=last, single_iteration_steps=last, active_samples=len(rows),
                        reversal_batches=0, observed_turnovers=2.5, balance={"within_limit": True},
                        terminal_backflow_kg_s={}, sampling={}, resource_limits=dict(max_cores=cores))
        return _Control(identity, dict(equations="fixed"), cores, {"k": limit}, stride, rows, evidence)

    def test_stable_mean_can_hide_large_rms_error(self):
        before = self.make()
        after = self.make(limit=.0001, amplitude=1.)
        result = _paired(before, after, "residuals")
        effect = result["comparisons"]["residuals"]
        self.assertTrue(effect["mean"]["within_limit"])
        self.assertAlmostEqual(effect["rms_relative"]["max_change"], .5)
        self.assertFalse(effect["rms_relative"]["within_limit"])
        self.assertEqual(result["long_window_verdict"], "UNKNOWN")
        self.assertEqual(result["grid_independence"], "UNKNOWN")
        with self.assertRaisesRegex(ValueError, "tighter"):
            _paired(after, before, "residuals")

    def test_window_effects_use_actual_common_steps_and_both_clocks(self):
        a, b = self.make(), self.make(last=60, stride=1)
        b.rows[1]["metrics"]["drop_pa:i:o"] += 10
        b.rows[-2]["metrics"]["drop_pa:i:o"] += 2
        result = _paired(a, b, "window")
        w = result["windows"]
        self.assertEqual(w["common"], w["baseline"])
        self.assertEqual(w["dense_short"]["samples"], 28)
        self.assertEqual(w["dense_long"]["samples"], 58)
        self.assertEqual(w["sparse_long"]["samples"], 20)
        self.assertEqual(w["dense_long"]["end_s"], w["sparse_long"]["end_s"])
        self.assertEqual(result["max_absolute_difference_at_common_times"]["drop_pa:i:o"], 0)
        self.assertFalse(result["comparisons"]["sampling_short"]["rms_relative"]["within_limit"])
        b.rows[3]["metrics"]["drop_pa:i:o"] += 1
        self.assertEqual(_paired(a, b, "window")["max_absolute_difference_at_common_times"]["drop_pa:i:o"], 1)

    def test_reject_changed_settings_missing_samples_and_mixed_factors(self):
        a, b = self.make(), self.make(stride=1, last=60)
        for edit in ("clock", "criteria", "core", "source", "readback", "gap", "nan"):
            trial = deepcopy(b)
            if edit == "clock":
                trial.rows[2]["time_s"] += .0001
            elif edit == "criteria":
                trial.criteria["k"] /= 10
            elif edit == "core":
                trial.cores = 1
            elif edit == "source":
                trial.identity["source"]["sha256"] = "other"
            elif edit == "readback":
                trial.observed["equations"] = "different"
            elif edit == "gap":
                trial.rows.pop(2)
            else:
                trial.rows[5]["metrics"]["drop_pa:i:o"] = math.nan
            with self.assertRaises(ValueError, msg=edit):
                _paired(a, trial, "window")
        with self.assertRaisesRegex(ValueError, "nested"):
            _paired(a, self.make(stride=2, last=61), "window")
        with self.assertRaisesRegex(ValueError, "confounded"):
            _paired(a, self.make(), "cores")

    def test_constant_response_and_signed_outlet_fractions(self):
        pair = _paired(self.make(cores=1, amplitude=0), self.make(amplitude=0), "cores")
        rms = pair["comparisons"]["cores"]["rms_relative"]
        self.assertFalse(rms["within_limit"])
        self.assertIsNone(rms["max_change"])
        metrics = {"mass_flow_kg_s:a": -1., "mass_flow_kg_s:b": -3.}
        batch = dict(total_steps_completed=1, flow_time_s=.1, metrics=metrics)
        values = _responses(batch, metrics)["metrics"]
        self.assertEqual(values["split:a"], .25)
        self.assertEqual(values["split:b"], .75)
        self.assertNotIn("split:a", metrics)
        metrics["mass_flow_kg_s:a"] = 1.
        with self.assertRaisesRegex(ValueError, "outlet"):
            _responses(batch, metrics)

    def test_plot_rechecks_per_port_values_and_the_worst_summary(self):
        from scripts.plot_transient_controls import effects
        a, b = self.make(), self.make(limit=.0001, amplitude=1.)
        b.rows[1]["metrics"]["drop_pa:i:o"] += 1
        pair = _paired(a, b, "residuals")
        points, limit = effects(pair, "residuals")
        self.assertGreater(points[1][0], limit)
        self.assertEqual(points[0][1], "drop_pa:i:o")
        with self.assertRaisesRegex(ValueError, "factor"):
            effects(pair, "cores")
        pair["comparisons"]["residuals"]["mean"]["within_limit"] = None
        with self.assertRaisesRegex(ValueError, "summary"):
            effects(pair, "residuals")
        pair["windows"]["trial"]["metrics"]["drop_pa:i:o"]["mean"] *= 1.2
        with self.assertRaisesRegex(ValueError, "difference"):
            effects(pair, "residuals")
        flat = _paired(self.make(cores=1, amplitude=0), self.make(amplitude=0), "cores")
        with self.assertRaisesRegex(ValueError, "unresolved"):
            effects(flat, "cores")


class Storage(unittest.TestCase):
    def test_history_size_requires_correct_route_digest_and_original_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "solve").mkdir()
            trn = root / "solve/batch.trn"
            history = root / "solve/time_history.jsonl"
            history.write_bytes(b"{}\n")
            for transient in (False, True):
                trn.write_bytes(b"batch")
                key = "transcript_sha256" if transient else "sha256"
                row = {"transcript": "solve/batch.trn"}
                stage = dict(batches=[row], time_history_sha256=sha256_file(history))
                with self.assertRaisesRegex(ValueError, "storage_reference_file_changed"):
                    _history_bytes(root, stage, transient=transient)
                row[key] = sha256_file(trn)
                self.assertEqual(_history_bytes(root, stage, transient=transient), 8 if transient else 5)
                trn.write_bytes(b"other")
                with self.assertRaisesRegex(ValueError, "storage_reference_file_changed"):
                    _history_bytes(root, stage, transient=transient)

    def spec(self):
        return dict(source=dict(cell_count=100, kind="mesh", dimension=3), physics=dict(time_mode="steady"),
                    solution=dict(stages=[dict(iterations=100, monitor=dict(batch_iterations=5, segment_batches=4))]),
                    resource_limits=dict(min_free_disk_gb=1.))

    def test_frequent_saves_can_exceed_free_space_despite_normal_fit(self):
        ref, target = self.spec(), self.spec()
        target["source"]["cell_count"] *= 2
        values = dict(pair_bytes=100, other_bytes=10, reference_batches=10, free_bytes=10**9+1420)
        d = _forecast(target, ref, **values)
        self.assertEqual((d["normal_checkpoints"], d["frequent_checkpoints"]), (6, 21))
        self.assertEqual((d["estimated_bytes"], d["frequent_save_bytes"]), (1420, 4420))
        self.assertTrue(d["fits_normal"])
        self.assertFalse(d["fits_frequent"])
        ref["source"]["cell_count"] = None
        with self.assertRaises(ValueError):
            _forecast(target, ref, **values)
        with self.assertRaises(ValueError):
            _forecast(target, dict(target, physics={"time_mode": "transient"}), **values)

    def test_quartile_forecast_matches_writer(self):
        from pyfluent_mcp_compat.backends.transient_runner import _checkpoint_batches
        for count in (1, 2, 3, 4, 5, 45, 202):
            spec = self.spec()
            spec["solution"]["stages"] = [dict(num_time_steps=count, transient_monitor={"batch_time_steps": 2})]
            _, normal, frequent = _schedule(spec)
            self.assertEqual(normal, len(_checkpoint_batches(count, 2)))
            self.assertEqual(normal, frequent)

    def test_no_claim_on_disk_shortfall_or_missing_deliver_permission(self):
        with (patch("omp_platform.project.disk_plan.plan_disk", return_value=dict(fits_frequent=False)),
              patch("omp_fluent_mcp.worker.process_job") as worker,
              patch("omp_fluent_mcp.cli_ops.RunStore") as store):
            store.return_value.get_active_grant.return_value = None
            result = handle_solve_run(Path("."), disk_reference=Path("ref"))
            self.assertEqual(result["state"], "blocked")
            with self.assertRaises(CleanupError):
                handle_solve_run(Path("."), prune_obsolete=True)
            worker.assert_not_called()

    def test_preflight_is_remeasured_under_the_same_slot_before_claim(self):
        from contextlib import contextmanager
        early = dict(snapshot_sha256="snap", reference_receipt_sha256="pair", fits_frequent=True,
                     fits_normal=True, free_bytes=1000)
        late = dict(early, fits_frequent=False, free_bytes=99)
        events = []

        @contextmanager
        def lease():
            events.append("enter")
            try:
                yield
            finally:
                events.append("exit")

        def measure(run, ref):
            self.assertEqual(ref, Path("ref"))
            events.append("measure")
            return early if len(events)==1 else late

        with (patch("omp_platform.project.disk_plan.plan_disk",side_effect=measure),
              patch("omp_fluent_mcp.worker.workstation_slot",lease),
              patch("omp_fluent_mcp.worker.RunStore") as db,
              patch("omp_fluent_mcp.worker.OmpMcpServer") as server):
            db.return_value.get_kv.return_value = dict(state="queued")
            result = handle_solve_run(Path("."),disk_reference=Path("ref"))
            self.assertEqual(events,["measure","enter","measure","exit"])
            self.assertEqual(result["state"],"blocked")
            self.assertEqual(result["disk_plan"]["free_bytes"],99)
            self.assertEqual(result["disk_plan"]["preflight_free_bytes"],1000)
            db.return_value.transition_solve_job.assert_not_called()
            server.assert_not_called()

    def test_storage_plan_rejects_reference_target_and_schedule_drift(self):
        from omp_platform.project.disk_plan import recheck_disk
        plan = dict(run_id="r",snapshot_sha256="s",reference_receipt_sha256="d",
                    frequent_save_bytes=100,free_bytes=200,fits_normal=True,fits_frequent=True)
        with patch("omp_platform.project.disk_plan.plan_disk",return_value=plan):
            for field in ("run_id","snapshot_sha256","reference_receipt_sha256","frequent_save_bytes"):
                with self.assertRaisesRegex(ValueError,"stale_storage_plan"):
                    recheck_disk(Path("."),Path("ref"),dict(plan,**{field:"changed"}))
            result = recheck_disk(Path("."),Path("ref"),dict(plan,free_bytes=180))
            self.assertEqual(result,dict(plan,preflight_free_bytes=180))

    def test_post_commit_pruning_cannot_reclassify_or_replay_a_solution(self):
        with (patch("omp_platform.project.cleanup.cleanup_run") as cleanup,
              patch("omp_fluent_mcp.worker.process_job") as worker,
              patch("omp_fluent_mcp.cli_ops.RunStore") as store):
            grant = dict(grant_id="g", scope="write-approved", allow_actions=["solve", "deliver"])
            store.return_value.get_active_grant.return_value = grant
            store.return_value.get_kv.return_value = dict(grant_id="g")
            worker.return_value = dict(state="blocked")
            handle_solve_run(Path("."), prune_obsolete=True)
            cleanup.assert_not_called()
            worker.return_value = dict(state="completed")
            cleanup.side_effect = CleanupError("changed", "changed")
            d = handle_solve_run(Path("."), prune_obsolete=True)
            cleanup.assert_called_once_with(Path(".").resolve(), dry_run=False, obsolete_segments=True)
            self.assertEqual(d, dict(state="completed", cleanup_error="changed"))
            self.assertEqual(worker.call_count, 2)
            worker.return_value = dict(state="completed")
            store.return_value.get_active_grant.side_effect = [grant, dict(grant, grant_id="replacement")]
            d = handle_solve_run(Path("."), prune_obsolete=True)
            self.assertEqual(d, dict(state="completed", cleanup_error="permission_denied"))
            self.assertEqual(cleanup.call_count, 1)
