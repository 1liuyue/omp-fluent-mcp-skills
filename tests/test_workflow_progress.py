"""Synthetic publications and job transitions in an isolated RunStore. No solver or worker."""
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import psutil

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser
from omp_fluent_mcp.network_progress import progress
from omp_platform.convergence.transient_metrics import port_metrics
from omp_platform.jobs.convergence import Convergence
from omp_platform.jobs.supervision import SolveGuard
from omp_platform.meshing.internal_flow import sst_spec
from omp_platform.spec_identity import normalized_identity, physical_intent
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import compute_preview_sha256
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.utils import utc_now_z


class WorkflowProgress(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.run = self.root / "runs" / "sample"
        self.store = RunStore(self.run)
        self.snapshot = self.run / "input/spec-snapshot.json"
        self.snapshot.parent.mkdir(parents=True)
        self.history = self.run / "solve/time_history.jsonl"
        self.memory = self.enterContext(patch("psutil.virtual_memory", return_value=SimpleNamespace(available=2*10**9)))
        self.enterContext(patch("shutil.disk_usage", return_value=SimpleNamespace(free=3*10**9)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MIN_AVAILABLE_RAM_GB="2"))

    def prepare(self, transient=False, *, journal=False, recovery=False):
        raw = sst_spec(dict(rel_path="inputs/geometry/grid.msh.h5", sha256="a"*64, cell_count=100),
                       dict(inlets={"feed": 1.}, outlets={"out": 0.}, intensity=.05, viscosity_ratio=10.,
                            density_kg_m3=998., viscosity_pa_s=.001, diameter_m=.02, iterations=100, residual_limit=.001),
                       {}, resources=dict(max_cores=2, max_ram_gb=8., max_wall_seconds=300, min_free_disk_gb=1.))
        if recovery:
            raw["solution"]["coupling"] = "SIMPLE"
            raw["solution"]["stages"][0]["monitor"]["recovery"] = [{"urf_momentum": .5}]
        spec, _ = normalize_project(raw)
        fluxes = dict(feed=dict(mass_flow_kg_s=1., pressure_pa=10.), out=dict(mass_flow_kg_s=-1., pressure_pa=1.))
        if transient:
            spec["source"].update(kind="case_data", data_sha256="b"*64, allowed_transitions=["steady_to_transient"])
            spec["physics"].update(time_mode="transient", transient_formulation="second-order-implicit")
            spec["solution"].update(initialization="resume", stages=[dict(
                time_step_s=.1, num_time_steps=12, max_iter_per_step=5,
                transient_monitor=dict(batch_time_steps=2, min_samples=4, min_window_s=.6, burn_in_time_s=.4,
                                       mean_abs_tol=0., mean_rel_tol=.02, port_statistics="flow-and-pressure"))])
        snap = dict(spec=spec, spec_sha256="c"*64, input_manifest_sha256="d"*64,
                    **normalized_identity(spec, physical_intent(spec)))
        self.snapshot.write_text(json.dumps(snap), encoding="utf-8")
        self.pin = sha256_file(self.snapshot)
        self.store.init_run(decision="fixture", spec_sha256=snap["spec_sha256"], snapshot_file_sha256=self.pin)
        self.args = SimpleNamespace(root=self.root, request=self.run.relative_to(self.root), request_sha256=self.pin)
        request = dict(snapshot_sha256=self.pin, patch=dict(solve_spec=True))
        digest = compute_preview_sha256(dict(request, layer="solve", run_id=self.run.name, spec_sha256=snap["spec_sha256"]))
        key = "job-" + digest[:20]
        if journal:
            self.key, self.digest, self.spec, self.fluxes = key, digest, spec, fluxes
            self.tracker = Convergence.from_spec(spec, 0)
            proposal = self.store.propose_grant(scope="write-approved", allow_actions=["solve", "recover"])
            self.grant = self.store.approve_grant_oob(nonce=proposal["challenge_nonce"], grantor="unit test")
            self.store.transition_solve_job(key, "submit", grant_id=self.grant["grant_id"], preview_sha256=digest)
            self.store.transition_solve_job(key, "claim", worker="first")
            self.commit(self.begin(0, "setup"), 0)
            return
        if transient:
            metrics, _ = port_metrics(spec["boundaries"], fluxes)
            row = dict(stage=0, batch=1, fluxes=fluxes, metrics=metrics, decision="continue", measurements={},
                       step_count=2, steps_parsed=2, inner_iterations=4, total_steps_completed=2, remaining_steps=10,
                       time_step_s=.1, flow_time_s=.2, all_inner_converged=True, unconverged_steps=[])
            self.history.write_text(json.dumps(row)+"\n", encoding="utf-8")
            tx_key = key
        else:
            request = dict(segment=1, operation=dict(iterate_stage=0, remaining=100, first_batch=1))
            values = dict.fromkeys(spec["solution"]["residual_criteria"], .01)
            row = dict(stage=0, batch=1, completed=10, initial_iteration=0, remaining=90, fluxes=fluxes,
                       last=dict(iter=10, values=values), window_reset=False, age_s=.1,
                       **Convergence.from_spec(spec, 0).sample(values, fluxes, .1, iteration=10))
            tx_key = key + ":part:1"
        utc = utc_now_z()
        claim = dict(job_id=key, state="running", worker="worker", pid=os.getpid(), generation=1,
                     process_start=psutil.Process().create_time(), preview_sha256=digest, heartbeat_utc=utc,
                     lease_until=time.time()+30)
        self.job = dict(claim, latest=dict(row, tx_id="tx-a", peak_sampled_rss_bytes=4*10**9,
                                           min_free_disk_bytes=2*10**9, elapsed_s=3.5))
        with self.store._connect(write=True) as db:
            db.execute("INSERT INTO transactions (tx_id,idempotency_key,layer,preview_sha256,status,request_json,"
                       "created_utc,updated_utc) VALUES ('tx-a',?,'solve',?,'pending',?,?,?)",
                       (tx_key, digest, json.dumps(request), utc, utc))
            db.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                       "VALUES (?,'solve','solve_job:claim',?,1,'running',?)", (utc, key, json.dumps(claim)))
            db.execute("UPDATE run_meta SET projection_dirty=1")
        self.publish()

    def publish(self):
        utc = self.job["heartbeat_utc"]
        with self.store._connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO run_kv VALUES ('solve_job',?,?)", (json.dumps(self.job), utc))
            db.execute("DELETE FROM events WHERE action='sample'")
            db.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                       "VALUES (?,'solve','sample',?,0,'continue',?)",
                       (utc, self.job["job_id"], json.dumps(self.job["latest"])))

    def cli(self, *extra):
        args = build_parser().parse_args(["workflow", "progress", str(self.run), "--root", str(self.root),
                                          "--request-sha256", self.pin, *extra])
        emitted = []
        code = dispatch_extended_command(args, emitted.append)
        return code, emitted[0]

    def begin(self, part, operation):
        job = self.store.get_kv("solve_job")
        if isinstance(operation, int):
            operation = dict(iterate_stage=0, first_batch=operation, remaining=110-10*operation)
        tx, _ = self.store.begin_transaction(
            idempotency_key=f"{self.key}:part:{part}", layer="solve", preview_sha256=self.digest, worker=job["worker"],
            request=dict(segment=part, operation=operation, checkpoint=job.get("checkpoint")))
        return tx["tx_id"]

    def commit(self, tx, part, batches=()):
        ref = f"pyfluent-ckpt-{tx}-end"
        self.store.finalize_transaction(tx_id=tx, status="committed",
            readback=dict(segment=part, resume_ref=ref, elapsed_s=1., restartable=True, batches=list(batches)))
        return ref

    def batch(self, tx, number, *, reset=False, resamples=0):
        if reset:
            self.tracker = Convergence.from_spec(self.spec, 0)
        values = dict.fromkeys(self.spec["solution"]["residual_criteria"], .01)
        iteration = number * 10
        row = dict(stage=0, batch=number, completed=10, initial_iteration=iteration-10, remaining=100-iteration,
                   fluxes=self.fluxes, last=dict(iter=iteration, values=values), window_reset=reset, age_s=.1,
                   resamples=resamples, tx_id=tx, peak_sampled_rss_bytes=4*10**9, min_free_disk_bytes=2*10**9,
                   elapsed_s=float(number), **self.tracker.sample(values, self.fluxes, .1, iteration=iteration))
        self.store.heartbeat(self.store.get_kv("solve_job")["worker"], observation=row)
        return row

    def test_retry_replays_only_surviving_batches_and_requires_a_verified_rollback(self):
        self.prepare(journal=True)
        first = self.begin(1, 1)
        ref = self.commit(first, 1, [self.batch(first, 1)])
        lost = self.begin(2, 2)
        self.batch(lost, 2)
        self.batch(lost, 3)
        self.store.finalize_transaction(tx_id=lost, status="rolled_back", checkpoint_ref=ref)
        self.assertEqual(progress(self.args)["status"], "blocked")
        self.store.transition_solve_job(self.key, "blocked", worker="first")
        self.store.transition_solve_job(self.key, "retry", preview_sha256=self.digest)
        self.store.transition_solve_job(self.key, "claim", worker="second")
        self.assertEqual(progress(self.args)["reason"], "awaiting_worker_sample")
        self.commit(self.begin(3, "restore"), 3)
        self.commit(self.begin(4, dict(configure_stage=0)), 4)
        current = self.begin(5, 2)
        self.batch(current, 2, reset=True)
        code, out = self.cli()
        self.assertEqual(code, 0, out)
        self.assertEqual((out["progress"]["completed_iterations"], out["progress"]["samples"]), (20, 1))
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET checkpoint_ref='wrong' WHERE tx_id=?", (lost,))
        self.assertEqual(progress(self.args)["reason"], "unverified_segment_retry")
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET checkpoint_ref=?,resolution='manual' WHERE tx_id=?", (ref, lost))
        self.assertEqual(progress(self.args)["status"], "blocked")
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET resolution=NULL WHERE tx_id=?", (lost,))
            db.execute("DELETE FROM events WHERE action='solve_job:retry'")
        self.assertEqual(progress(self.args)["status"], "blocked")

    def test_rollback_before_new_segment_publication_blocks_last_committed_reading(self):
        self.prepare(journal=True)
        first = self.begin(1, 1)
        ref = self.commit(first, 1, [self.batch(first, 1)])
        current = self.begin(2, 2)
        self.assertEqual(progress(self.args)["status"], "ok")
        self.store.finalize_transaction(tx_id=current, status="rolled_back", checkpoint_ref=ref)
        self.assertEqual(progress(self.args)["reason"], "unbound_worker_sample")

    def test_missing_sample_needs_pause_resume_and_same_transaction_resample(self):
        self.prepare(journal=True)
        tx = self.begin(1, 1)
        self.batch(tx, 1)
        guard = SolveGuard(self.store, "first", self.grant, {}, tx)
        def resume(_):
            self.assertEqual(progress(self.args)["reason"], "running_worker_required")
            self.store.transition_solve_job(self.key, "resume")
        with patch("time.sleep", side_effect=resume):
            guard.pause_for_sample("missing_surface_sample")
        self.assertEqual(progress(self.args)["reason"], "awaiting_worker_sample")
        self.batch(tx, 2, resamples=3)
        code, out = self.cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["progress"]["completed_iterations"], 20)
        with self.store._connect(write=True) as db:
            db.execute("UPDATE events SET detail_json=json_set(detail_json,'$.worker','other') "
                       "WHERE action IN ('solve_job:pause','solve_job:resume')")
        self.assertEqual(progress(self.args)["reason"], "unverified_sample_resume")
        with self.store._connect(write=True) as db:
            db.execute("DELETE FROM events WHERE action='solve_job:resume'")
        self.assertEqual(progress(self.args)["reason"], "unverified_sample_resume")

    def test_recovery_restarts_joint_window_even_without_resume_flag(self):
        self.prepare(journal=True, recovery=True)
        tx = self.begin(1, 1)
        batches = [self.batch(tx, i) for i in range(1, 7)]
        self.assertEqual(batches[-1]["decision"], "recover")
        self.commit(tx, 1, batches)
        self.commit(self.begin(2, dict(recovery_stage=0, before=batches[-1]["current_ratio"])), 2)
        self.tracker = Convergence.from_spec(self.spec, 0)
        self.batch(self.begin(3, 7), 7)
        code, out = self.cli()
        self.assertEqual(code, 0, out)
        self.assertEqual((out["progress"]["completed_iterations"], out["progress"]["samples"]), (70, 1))

    def test_cli_reads_pending_and_committed_sample_without_flushing_projections(self):
        self.prepare()
        def files():
            return {p: sha256_file(p) for p in self.run.rglob("*") if p.is_file()}
        before = files()
        code, out = self.cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(files(), before)
        self.assertEqual(out["progress"]["completed_iterations"], 10)
        self.assertEqual(out["diagnosis"]["state"], "monitoring")
        self.assertEqual(out["resources"]["host"]["min_available_ram_bytes"], 2*10**9)
        self.assertEqual(out["resources"]["worker_sample"]["peak_sampled_rss_bytes"], 4*10**9)
        self.assertTrue(out["advisory_only"])
        self.assertEqual(out["physical_verdict"], "UNKNOWN")
        self.assertNotIn("would_pass_admission", json.dumps(out))
        self.assertEqual(self.cli("--prune-obsolete-segments")[0], 2)
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET status='committed'")
        self.assertEqual(progress(self.args)["status"], "ok")

    def test_transient_file_and_event_must_be_synchronized(self):
        self.prepare(transient=True)
        out = progress(self.args)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["progress"]["completed_steps"], 2)
        self.assertEqual(out["progress"]["actual_inner_iterations"], 4)
        self.assertIsNone(out["progress"]["observed_span_s"])
        self.assertFalse(out["progress"]["statistical_early_stop"])
        with self.history.open("a", encoding="utf-8") as f:
            f.write('{"partial":')
        self.assertEqual(progress(self.args)["reason"], "inconsistent_transient_history_retry")
        self.history.unlink()
        self.assertNotIn("progress", progress(self.args))

    def test_unbound_stale_and_inconsistent_readings(self):
        self.prepare()
        latest = self.job["latest"]
        for edit in (dict(tx_id="other"), dict(stage=True), dict(remaining=89), dict(elapsed_s=None),
                     dict(peak_sampled_rss_bytes=float("inf")), dict(age_s=100.), dict(residual_ratio=0.)):
            self.job["latest"] = dict(latest, **edit)
            self.publish()
            self.assertEqual(progress(self.args)["status"], "blocked", edit)
        self.job.update(latest=latest, lease_until=time.time()-1)
        self.publish()
        self.assertEqual(progress(self.args)["reason"], "stale_worker_lease")
        self.job.update(lease_until=time.time()+30, generation=2)
        self.publish()
        self.assertEqual(progress(self.args)["reason"], "unbound_worker")

    def test_runtime_limit_and_concurrent_change(self):
        self.prepare()
        self.memory.return_value.available -= 1
        code, out = self.cli()
        self.assertEqual((code, out["reason"]), (2, "host_memory_reserve_breached"))
        def stop():
            self.store.set_kv("solve_job", dict(self.job, state="blocked"))
            return self.memory.return_value
        self.memory.side_effect = stop
        self.assertEqual(progress(self.args)["reason"], "worker_changed_retry")

    def test_rollback_before_job_update_and_strict_operation_types(self):
        self.prepare()
        def rollback():
            with self.store._connect(write=True) as db:
                db.execute("UPDATE transactions SET status='rolled_back'")
            return self.memory.return_value
        self.memory.side_effect = rollback
        self.assertEqual(progress(self.args)["reason"], "worker_changed_retry")
        self.assertEqual(progress(self.args)["reason"], "unbound_worker_sample")
        request = dict(segment=1, operation=dict(iterate_stage=0, remaining=100, first_batch=True))
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET status='pending', request_json=?", (json.dumps(request),))
        self.assertEqual(progress(self.args)["reason"], "unbound_steady_segment")

    def test_escape_unknown_run_and_drift_are_blocked(self):
        self.prepare()
        empty = self.root / "runs" / "unknown"
        empty.mkdir()
        for edit in (dict(root=empty, request=self.run), dict(request=empty), dict(request_sha256="0"*64),
                     dict(request="runs/../runs/sample")):
            self.assertEqual(progress(SimpleNamespace(**{**vars(self.args), **edit}))["status"], "blocked")
        self.assertEqual(list(empty.iterdir()), [])
        self.snapshot.write_bytes(self.snapshot.read_bytes()+b" ")
        self.assertEqual(progress(self.args)["reason"], "unverified_run_snapshot")
