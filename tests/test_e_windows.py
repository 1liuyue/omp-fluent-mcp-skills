"""E2 ⑥⑦⑨: a solver batch is not a sample until its observations are verified."""
from contextlib import nullcontext
import json
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from omp_platform.convergence.transient import compute_time_series_stats
from omp_platform.convergence.transient_metrics import StatisticsUnverified, replay_statistics
from omp_platform.jobs.convergence import Convergence
from omp_platform.jobs.supervision import SolveGuard
from omp_platform.post.solve_evidence import _replay_transient_batch, evidence_check, replay_steady_batch
from omp_platform.post.trn_parser import stage_result
from omp_platform.post.transient_progress import transient_summary
from omp_platform.store import RunStore
from omp_platform.tx.segments import SegmentJournal
from omp_platform.tx.transient import TransientIO, run_transient
from tests._assessment_run import final_files, freeze, queue, stage_solution
from tests.test_b5_monitoring import recovery_spec
from tests.test_pub_checkpoints import CheckpointWriter
from tests.workstation import isolated_workstation


class TimeBatches(TestCase):
    def setUp(self):
        self.enterContext(isolated_workstation(self.enterContext(TemporaryDirectory())))

    def start(self, *, count=1, dt=.1):
        self.run = Path(self.enterContext(TemporaryDirectory()))
        self.store = RunStore(self.run)
        self.store.init_run(decision="offline monitor")
        grant = self.store.get_active_grant()
        self.store.transition_solve_job("J", "submit", grant_id=grant["grant_id"], preview_sha256="P")
        self.store.transition_solve_job("J", "claim", worker="W")
        tx, _ = self.store.begin_transaction(idempotency_key="J", layer="solve", preview_sha256="P",
                                             request={}, worker="W")
        self.guard = SolveGuard(self.store, "W", grant, {}, tx["tx_id"])
        self.path = self.run / "solve/time_history.jsonl"
        self.stages = []
        self.cfg = dict(time_mode="transient", time_step_s=dt, iterations=2, steps=count,
                        transient_monitor=dict(batch_time_steps=1, min_samples=4))
        conditions = {"feed": {"kind": "pressure-inlet"}, "out": {"kind": "pressure-outlet"}}
        limits = {"continuity": .001, "energy": 1.e-6}
        self.settings = dict(physics={}, residual_criteria=limits, conditions=conditions)
        self.spec = dict(schema_version=4, execution=dict(stages=[self.cfg]), observations={},
                         expanded_boundaries={z: dict(bc, zone=z) for z, bc in conditions.items()})
        self.cfg["residual_targets"] = limits

    def execute(self, *, residuals="1e-4 1e-7", header="continuity energy", converged=True, signal="",
                first=None, observed_dt=None):
        start = self.stages[-1]["flow_time_end_s"] if self.stages else 0.
        step = 0
        dt = self.cfg["time_step_s"]

        def iterate(path, requested, chunk, cap):
            nonlocal step
            step += 1
            prefix = f" 1 {first} 0:00:01 1\n" if first else ""
            inner = 2 if first else 1
            last = step * inner
            marker = f"! {last} solution is converged\n" if converged else ""
            path.write_text(f"iter {header} time/iter\n{prefix} {last} {residuals} 0:00:01 {cap-inner}\n{marker}{signal}\n"
                            f"Flow time = {start + step*dt}s, time step = {step}\n", encoding="utf-8")
            return requested if observed_dt is None else observed_dt

        fluxes = {"feed": dict(mass_flow_kg_s=1.), "out": dict(mass_flow_kg_s=-1.)}
        io = TransientIO(flow_time=lambda: start + step*dt, inventory=lambda: {"mass_kg": 1.}, iterate=iterate,
                         reports=lambda: nullcontext(lambda: fluxes), measurements=dict, energy_options=dict,
                         verify=lambda phase, final: self.assertEqual(phase, f"stage_{len(self.stages)}_end"))
        result = run_transient(io, self.cfg, self.settings, len(self.stages), self.guard, {}, self.stages,
                               run_dir=self.run, checkpoint=None)
        self.stages.append(result)
        return result

    def progress(self):
        store = RunStore(self.run)
        return transient_summary(store, store.get_kv("solve_job"), self.stages, self.spec)

    def test_invalid_step_never_publishes_even_without_a_convergence_marker(self):
        for invalid, reason in [
            (dict(residuals="-1e-4 1e-7"), "nan_or_inf"),
            (dict(residuals="1e-4 -1e-7", converged=False), "nan_or_inf"),
            (dict(residuals="NaN 1e-7"), "nan_or_inf"),
            (dict(residuals="NaN 1e-7", signal="floating point exception"), "nan_or_inf"),
            (dict(residuals="1e-4 Inf", converged=False), "nan_or_inf"),
            (dict(residuals="1e-4", header="continuity", converged=False), "missing_transient_residuals"),
            (dict(signal="negative volume detected"), "negative_cell_volume"),
            (dict(signal="license connection lost"), "license_lost"),
        ]:
            with self.subTest(invalid=invalid):
                self.start()
                with self.assertRaisesRegex(ValueError, f"^{reason}$"):
                    self.execute(**invalid)
                self.assertFalse(self.path.exists())
                self.assertIsNone(RunStore(self.run).get_kv("solve_job").get("latest"))

        self.start()
        row = self.execute(residuals=".1 1e-7", converged=False)["batches"][0]
        self.assertEqual(row["unconverged_steps"], [1])
        self.assertEqual(self.progress()["progress"]["unconverged_steps"], 1)

    def test_rolled_back_transaction_does_not_lend_statistics_to_solve_monitor(self):
        self.start(count=4)
        self.execute()
        active = self.progress()
        self.assertEqual(active["progress"]["active_samples"], 4)
        self.assertEqual(active["stats_window"]["verdict"], "EVIDENCE-COMPLETE")
        self.store.finalize_transaction(tx_id=self.guard.tx_id, status="rolled_back", checkpoint_ref="before")
        self.store.transition_solve_job("J", "blocked", worker="W")
        retired = self.progress()
        self.assertEqual(retired["progress"]["transaction_outcome"], "rollback_verified")
        self.assertNotIn("active_samples", retired["progress"])
        self.assertIsNone(retired["stats_window"])
        self.assertIsNone(retired["latest"])

    def test_progress_rejects_invalid_published_residuals_even_when_event_and_file_agree(self):
        self.start(count=4)
        rows = self.execute()["batches"]
        self.assertEqual(self.progress()["progress"]["active_samples"], 4)
        with self.store._connect() as db:
            seq, text = db.execute("SELECT seq, detail_json FROM events WHERE action='sample' ORDER BY seq "
                                   "LIMIT 1 OFFSET 1").fetchone()
        terminal = rows[1]["last_residuals"]
        for bad in [None, dict(terminal, iter=1), dict(terminal, iter=5),
                    dict(terminal, values={"continuity": 0.}),
                    dict(terminal, values={"continuity": -1., "energy": 1e-7}),
                    dict(terminal, values={"continuity": .1, "energy": 1e-7})]:
            with self.subTest(residuals=bad):
                rows[1]["last_residuals"] = bad
                self.path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
                with self.store._connect(write=True) as db:
                    db.execute("UPDATE events SET detail_json=? WHERE seq=?",
                               (json.dumps(dict(json.loads(text), last_residuals=bad)), seq))
                view = self.progress()
                self.assertNotIn("active_samples", view["progress"])
                self.assertIsNone(view["latest"])

    def test_unconverged_samples_and_time_reversal_cannot_certify_a_spectrum(self):
        self.start(count=4)
        self.cfg["transient_monitor"]["fft_measurement"] = "net_mass_flow_kg_s"
        stage = self.execute(converged=False, residuals=".01 1e-7")
        self.assertEqual(stage["stats_window"]["reason"], "unconverged_inner_time_steps")
        for result in (stage["spectral_stats"], compute_time_series_stats(stage["batches"], "net_mass_flow_kg_s")):
            with self.subTest(result=result):
                self.assertEqual(result["verdict"], "FAIL")
                self.assertNotIn("time_mean", result)
        for times in ((.1, .1, .3, .4), (.3, .2, .4)):
            with self.subTest(times=times), self.assertRaisesRegex(ValueError, "strictly increasing"):
                compute_time_series_stats([dict(time_s=t, v=1.) for t in times], "v", burn_in_time_s=.3)

    def test_control_changes_are_stage_local_across_live_progress_and_replay(self):
        self.start(count=4)
        previous = self.execute()
        self.assertEqual(replay_statistics(self.spec, self.cfg, previous)["window"]["active_samples"], 4)
        self.cfg = dict(self.cfg, time_step_s=.05, steps=2)
        self.spec["execution"]["stages"].append(self.cfg)
        stage = self.execute()
        self.assertEqual(stage["stats_window"]["active_samples"], 2)
        self.assertEqual(stage["stats_window"]["verdict"], "UNKNOWN")
        latest = self.progress()["progress"]
        self.assertEqual((latest["stage"], latest["active_samples"]), (1, 2))
        with self.assertRaises(StatisticsUnverified) as error:
            replay_statistics(self.spec, self.cfg, stage)
        self.assertEqual(error.exception.observation["active_samples"], 2)
        before = self.path.read_bytes()
        self.stages = []
        with self.assertRaisesRegex(ValueError, "existing_transient_history"):
            self.execute()
        self.assertEqual(self.path.read_bytes(), before)

    def test_unplanned_time_step_change_is_rejected_before_publication(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "time_step"):
            self.execute(observed_dt=.2)
        self.assertFalse(self.path.exists())
        self.assertIsNone(RunStore(self.run).get_kv("solve_job").get("latest"))

    def test_negative_intermediate_iteration_is_not_erased_by_a_good_terminal_step(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "^nan_or_inf$"):
            self.execute(first="-1e-4 1e-7")
        self.assertFalse(self.path.exists())
        path = next((self.run / "solve").rglob("*.trn"))
        terminal = dict(iter=2, columns=["continuity", "energy"], values=dict(continuity=.0001, energy=1e-7))
        row = dict(last_residuals=terminal, step_count=1, inner_iterations=2, flow_time_s=.1,
                   all_inner_converged=True, unconverged_steps=[])
        with self.assertRaises(ValueError):
            _replay_transient_batch(path, row, self.cfg, self.settings["residual_criteria"], rejected=[])


def _journal(store, worker):
    store.transition_solve_job("J", "claim", worker=worker)
    writer = CheckpointWriter(store.run_dir)
    guard = SolveGuard(store, worker, store.get_active_grant(), {}, "")
    preview = dict(preview_sha256="P", context={}, snapshot_sha256=store.get_kv("spec_snapshot_sha256"),
                   backend="offline", patch={"solve_spec": True}, compiled_ops=[], boundary_areas={}, expected_readback={})
    return SegmentJournal(guard, writer, preview, "J"), writer


def _commit_batches(journal, writer, rows):
    journal.begin({"iterate_stage": 0, "first_batch": rows[0]["batch"], "remaining": rows[0]["remaining"] + rows[0]["completed"]})
    for row in rows:
        row.update(tx_id=journal.tx_id, window_reset=False)
    writer.iteration = rows[-1]["last"]["iter"]
    journal.commit(dict(stage=0, methods={}, stages=[], batches=rows, last_iteration=writer.iteration))


def _first_worker(root, run, rows, sender):
    with sender, isolated_workstation(root):
        journal, writer = _journal(RunStore(run), "first")
        _commit_batches(journal, writer, rows)
        sender.send(journal.before)


def _network_resume(case, worker, part):
    store = case.store
    job = store.get_kv("solve_job")
    case.key, case.digest = job["job_id"], job["preview_sha256"]
    case.spec = store.verify_spec_snapshot_integrity()["spec"]
    case.fluxes = job["latest"]["fluxes"]
    case.tracker = Convergence.from_spec(case.spec, 0)
    store.transition_solve_job(case.key, "reconcile")
    store.transition_solve_job(case.key, "resume")
    store.transition_solve_job(case.key, "claim", worker=worker)
    case.commit(case.begin(part, "restore"), part)
    case.commit(case.begin(part + 1, dict(configure_stage=0)), part + 1)


class SteadyBatches(TestCase):
    def exited_worker(self, target, *args):
        ctx = multiprocessing.get_context("spawn")
        receiver, sender = ctx.Pipe(duplex=False)
        with receiver, sender:
            worker = ctx.Process(target=target, args=(*args, sender))
            worker.start()
            try:
                sender.close()
                self.assertTrue(receiver.poll(15))
                result = receiver.recv()
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
                return result
            finally:
                if worker.is_alive():
                    worker.kill()
                    worker.join(5)
                worker.close()

    def test_restore_cannot_certify_a_window_built_by_the_previous_worker(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(isolated_workstation(root))
        store = freeze(root)
        queue(store)
        readback = final_files(store)
        receipt = store.run_dir / "solve/final/reload-receipt.json"
        payload = json.loads(receipt.read_bytes())
        rows = payload["stages"][0]["batches"]
        checkpoint = self.exited_worker(_first_worker, root, store.run_dir, rows[:2])
        resumed = store.transition_solve_job("J", "reconcile")
        self.assertEqual((resumed["state"], resumed["checkpoint"]), ("resumable", checkpoint))
        store.transition_solve_job("J", "resume")
        journal, writer = _journal(store, "second")
        rows[:2] = journal.resume["batches"]
        writer.iteration = journal.resume["last_iteration"]
        journal.begin("restore")
        journal.commit(dict(journal.resume, batches=[]))
        # Simulate a faulty producer retaining the prior worker's trend and streak.
        _commit_batches(journal, writer, rows[2:])
        receipt.write_text(json.dumps(payload), encoding="utf-8")
        journal.begin("save_verify", final=True)
        stage_solution(store, journal.tx_id)
        store.finalize_transaction(tx_id=journal.tx_id, status="committed", checkpoint_ref=journal.before,
                                   readback=readback)
        store.transition_solve_job("J", "completed", worker="second", detail=journal.tx_id)
        reopened = RunStore(store.run_dir)
        report = evidence_check(reopened, reopened.verify_spec_snapshot_integrity()["spec"], include_figures=False)
        self.assertEqual((report["verdict"], report.get("reason")), ("UNKNOWN", "inconsistent_resume_window"))

    def test_rejected_observations_advance_neither_samples_nor_trends_and_legacy_limits_stay_strict(self):
        spec = recovery_spec()
        fluxes = dict(feed=dict(mass_flow_kg_s=1., pressure_pa=10.), out=dict(mass_flow_kg_s=-1., pressure_pa=1.))
        values = dict.fromkeys(spec["execution"]["stages"][0]["monitor"]["residual_limits"], .0001)
        tracker = Convergence.from_spec(spec, 0)
        tracker.sample(values, fluxes, 0., iteration=10)
        for step, rejected in ((10, values), (9, values), (20, {}), (20, dict(values, continuity=-.0001)),
                               (20, dict(values, continuity=float("nan"))), (20, dict(values, continuity=float("inf")))):
            with self.subTest(step=step, rejected=rejected), self.assertRaises(ValueError):
                tracker.sample(rejected, fluxes, 0., iteration=step)
        result = tracker.sample(values, fluxes, 0., iteration=20)
        self.assertEqual((result["samples"], result["diagnosis"]["samples"], result["span_iterations"]), (2, 2, 10))
        policy = spec["execution"]["stages"][0]["monitor"]
        policy.pop("policy_version")
        from omp_platform.jobs.convergence import monitor_settings
        settings = monitor_settings(spec, 0)
        settings["residual_criteria"] = dict(policy["residual_limits"], continuity=.00001)
        old = Convergence.for_settings(policy, settings)
        replay = old.sample(values, fluxes, 0.)
        self.assertEqual(replay["residual_failures"]["continuity"]["limit"], .00001)
        self.assertEqual(replay["decision"], "continue")

    def test_invalid_iteration_cannot_be_hidden_by_an_unchanged_terminal_observation(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "batch.trn"
        header = "iter continuity x-velocity y-velocity time/iter\n"
        baseline = "40 1e-4 1e-5 1e-5 0:00:00 2\n"
        first = "41 1e-4 1e-5 1e-5 0:00:00 1\n"
        last = "42 1e-4 1e-5 1e-5 0:00:00 0\n"
        path.write_text(header + baseline + first + last)
        cfg = dict(iterations=2, monitor=dict(batch_iterations=2))
        row = dict(stage_result(path, 2), stage=0, batch=1, remaining=0)

        def replay():
            return replay_steady_batch(path, row, cfg, stage_index=0, batch_number=1, completed=0)

        self.assertEqual(replay()["iter"], 42)
        for problem, reason in [
            (first.replace("1e-4", "-1e-4"), "nan_or_inf"),
            (first.replace("1e-4", "NaN"), "nan_or_inf"),
            (first.replace("1e-4", "Inf"), "nan_or_inf"),
            (first + first, "iteration"),
            (first.replace("41", "43"), "iteration"),
            (first.replace("1e-4", "BAD"), "iteration"),
            (first.replace("1e-4", ""), "iteration"),
            (first + "FlexNet Licensing error\\n", "license_lost"),
            (first + "negative cell volume\\n", "negative_cell_volume"),
        ]:
            with self.subTest(problem=problem):
                path.write_text(header + baseline + problem + last)
                for read in (lambda: stage_result(path, 2), replay):
                    with self.subTest(reader=read.__name__), self.assertRaisesRegex(ValueError, reason):
                        read()
