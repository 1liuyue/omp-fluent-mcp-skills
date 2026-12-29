"""Real RunStore ledgers, CLI, workstation fences and short-lived OS children; no solver."""
from contextlib import ExitStack
import json
import multiprocessing
import os
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from omp_fluent_mcp.cli_ops import admit_task
from omp_platform.jobs.supervision import reserved_workstation_resources, run_native_check, workstation_slot
from omp_platform.project import init_project_run
from omp_platform.spec_identity import canonical_digest
from omp_platform.store import RunStore, RunStoreError
from omp_platform.store._external import begin_exposure, external_scope, local_host
from omp_platform.studies.members import member_usage
from tests.test_execution_closure import LocalEndpoint
from tests.test_task_admission import TaskProject
from tests.test_task_lineage import study_points
from tests.workstation import isolated_workstation


def _debit(root, run, key, ready, channel):
    with isolated_workstation(root), channel:
        store = RunStore(run)
        ready.wait(30)
        channel.send(store.settle_usage(key))


class UsageBounds(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS='3', OMP_FLUENT_MIN_AVAILABLE_RAM_GB='1'))
        self.enterContext(patch('psutil.cpu_count', return_value=8))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)))

    def origin(self, seconds=3600):
        project = self.project()
        limits = dict(execution_seconds=seconds, core_seconds=2 * seconds, wall_seconds=seconds)
        return RunStore(init_project_run(project, decision='bounded task', run_id='origin', task_budget=limits)['run_dir'])

    @staticmethod
    def ledger(store):
        with store.read_snapshot() as reader, reader._connect() as db:
            return [tuple(r) for r in db.execute('SELECT seq,action,status,detail_json FROM events ORDER BY seq')]

    def expose(self):
        exposure = begin_exposure()
        child = LocalEndpoint()
        self.addCleanup(child.close)
        child.launch()
        pid = child.proc.pid
        identity = dict(pid=pid, process_start=psutil.Process(pid).create_time())
        self.assertFalse(exposure.complete(dict(local_host(), processes=[identity])))
        return child

    def native(self, store):
        children = []
        def launch(remaining):
            children.append(self.expose())
            return dict(status='UNKNOWN', stage='exit')
        result = run_native_check('doctor', 1, launch, store=store)
        self.assertEqual(result.get('cleanup_error'), 'session_exit_not_verified', result)
        self.assertEqual(len(children), 1)
        return result['resource_usage'], children[0]

    def reconciled(self, store):
        raw, child = self.native(store)
        child.close()
        key = raw['attempt_id']
        proof = self.cli('reconcile-execution', store.run_dir, '--attempt', key)
        self.assertEqual((proof['exit_proof'], proof['usage']), ('observed_tree_gone', 'unproven'))
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        with self.assertRaisesRegex(RunStoreError, 'usage_unproven'):
            store.check_execution_start()
        return key

    def test_reconcile_is_not_settlement_cli_debits_once_and_preserves_measurements(self):
        store = self.origin()
        key = self.reconciled(store)
        original = self.ledger(store)
        initial = store.native_check_usage()
        receipt = self.cli('settle-usage', store.run_dir, '--attempt', key)
        self.assertEqual(receipt['usage'], 'bounded')
        amount = receipt['upper_bound_seconds']
        self.assertGreaterEqual(amount, initial['wall_seconds'])
        self.assertFalse(receipt['duplicate'])
        reopened = RunStore(store.run_dir)
        self.assertEqual(self.ledger(reopened)[:-1], original)
        self.assertTrue(self.cli('settle-usage', store.run_dir, '--attempt', key)['duplicate'])
        self.assertEqual(len(self.ledger(reopened)), len(original) + 1)
        report = reopened.check_execution_start()
        self.assertEqual(report['state'], 'bounded')
        self.assertEqual(report['attempts'], 1)
        self.assertEqual(report['bounded_attempts'], [key])
        for metric in ('wall_seconds', 'execution_seconds', 'core_seconds'):
            self.assertIsNone(report['used'][metric])
            self.assertEqual(report['budget_debit'][metric], amount)
            self.assertEqual(report['remaining'][metric], report['limits'][metric] - amount)
        self.assertEqual(reopened.native_check_usage(), initial)
        self.assertEqual(reopened.native_check_usage(task=True)['wall_seconds'], amount)
        self.assertFalse(reopened.has_activated_grant())
        self.assertIsNone(reopened.get_kv('solve_job'))
        self.assertEqual(admit_task(reopened.run_dir, operation='solve', check_only=True)['status'], 'eligible')
        self.assertFalse(reopened.has_activated_grant())
        with reopened.reserve_execution('solve', 1, 10):
            pass
        usage = member_usage([reopened])
        self.assertIsNone(usage['execution_seconds'])
        self.assertGreater(usage['measured']['execution_seconds'], 0)
        self.assertEqual(usage['settled_attempts'], 1)

    def test_late_reconciliation_has_a_causal_envelope_not_a_wrapper_delta(self):
        store = self.origin()
        key = self.reconciled(store)
        rows = [json.loads(raw) for _, action, _, raw in self.ledger(store) if action == 'resource']
        start = next(r for r in rows if r['state'] == 'running')
        self.assertNotIn('external', start)
        self.assertEqual(rows[-1]['external']['proof'], 'observed_tree_gone')
        self.assertEqual(rows[-1]['state'], 'uncertain')
        self.assertIsNotNone(start.get('start_clock'), 'no system clock before the first launch')
        self.assertIsNotNone(rows[-1].get('exit_clock'), 'no system clock after proven exit')
        self.assertEqual(rows[-1]['attempt_id'], key)
        delta = rows[-1]['exit_clock']['ns'] - start['start_clock']['ns']
        self.assertGreater(delta / 1e9, rows[-1]['execution_seconds'])
        self.assertEqual(self.cli('reconcile-execution', store.run_dir, '--attempt', key)['usage'], 'unproven')
        self.assertEqual(store.task_usage()['state'], 'unproven')

    def test_legacy_start_is_not_reconstructed_from_a_reservation_or_wall_clock(self):
        store = self.origin()
        with patch('omp_platform.store._usage.clock_witness', return_value=None):
            raw, child = self.native(store)
        child.close()
        key = raw['attempt_id']
        store.reconcile_execution(key)
        before = self.ledger(store)
        result = self.cli('settle-usage', store.run_dir, '--attempt', key, expected=1)
        self.assertIn('usage_start_clock_missing', str(result))
        self.assertEqual(before, self.ledger(store))
        self.assertIsNone(store.task_usage()['remaining']['wall_seconds'])
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            admit_task(store.run_dir, operation='solve', check_only=True)

    def test_untrusted_end_or_clock_jump_refuses_instead_of_refunding(self):
        from omp_platform.store._usage_bound import clock_witness
        store = self.origin()
        raw, child = self.native(store)
        key = raw['attempt_id']
        child.close()
        terminal = clock_witness()
        with patch('omp_platform.store._usage.clock_witness', return_value=dict(terminal, utc_ns=terminal['utc_ns'] + 10**11)):
            store.reconcile_execution(key)
        with self.assertRaisesRegex(RunStoreError, 'usage_clock_discontinuity'):
            store.settle_usage(key)
        self.assertIsNone(store.task_usage()['remaining']['core_seconds'])

    def test_different_boot_and_forced_auth_do_not_change_debit(self):
        store = self.origin()
        key = self.reconciled(store)
        original = self.ledger(store)
        with patch('omp_platform.store._external._boot_id', return_value='replacement'):
            with self.assertRaisesRegex(RunStoreError, 'usage_clock_domain'):
                store.settle_usage(key)
        self.assertEqual(original, self.ledger(store))

    def test_late_exit_exceeding_reservation_and_total_is_not_capped_or_refunded(self):
        from omp_platform.store._usage_bound import clock_witness
        store = self.origin(30)
        stamp = clock_witness()
        past = dict(stamp, ns=stamp['ns'] - 40 * 10**9, utc_ns=stamp['utc_ns'] - 40 * 10**9)
        with (patch('omp_platform.store._usage.clock_witness', return_value=past),
              patch('omp_platform.store._usage._clock', side_effect=lambda: (past['utc_ns'] / 1e9, time.perf_counter()))):
            raw, child = self.native(store)
        child.close()
        key = raw['attempt_id']
        store.reconcile_execution(key)
        amount = store.settle_usage(key)['upper_bound_seconds']
        self.assertGreaterEqual(amount, 40)
        self.assertEqual(store.task_usage()['remaining']['execution_seconds'], 0)
        self.assertEqual(store.native_check_usage(task=True)['wall_seconds'], amount)
        self.assertEqual(run_native_check('doctor', 1, self.fail, store=store)['stage'], 'task_budget_exhausted')
        self.assertEqual(store.task_usage()['attempts'], 1)

    def test_overlapping_points_have_one_wall_union_but_individual_core_debits(self):
        from omp_platform.store._usage_bound import clock_witness
        root, low, high = study_points(self.project())
        stamp = clock_witness()
        def prior(seconds):
            return dict(stamp, ns=stamp['ns'] - seconds * 10**9, utc_ns=stamp['utc_ns'] - seconds * 10**9)
        trials = []
        with ExitStack() as slots:
            for point, cores, lag in ((low, 2, 60), (high, 4, 30)):
                slot = slots.enter_context(workstation_slot(max_slots=3, reserve_cores=cores))
                with (patch('omp_platform.store._usage.clock_witness', return_value=prior(lag)),
                      patch('omp_platform.store._usage._clock', return_value=(prior(lag)['utc_ns'] / 1e9, time.perf_counter()))):
                    meter = point.reserve_execution('solve', cores, 90).start()
                with external_scope(slot, meter):
                    child = self.expose()
                trials.append((point, meter, child))
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 6)
            for _, meter, child in trials:
                meter.finish('failed')
                child.close()
        amounts = []
        end = clock_witness()
        for point, meter, _ in trials:
            key = meter.receipt['attempt_id']
            with patch('omp_platform.store._usage.clock_witness', return_value=end):
                point.reconcile_execution(key)
            amounts.append(point.settle_usage(key)['upper_bound_seconds'])
            if point is low:
                with self.assertRaisesRegex(RunStoreError, 'study_usage_unproven'):
                    low.reserve_execution('retry', 1, 1)
        usage = root.task_usage()
        total = 2 * amounts[0] + 4 * amounts[1]
        self.assertEqual(usage['budget_debit']['execution_seconds'], sum(amounts))
        self.assertEqual(usage['budget_debit']['core_seconds'], total)
        self.assertEqual(usage['budget_debit']['wall_seconds'], max(amounts))
        for point, cost in ((low, 2 * amounts[0]), (high, 4 * amounts[1])):
            report = point.task_usage()
            self.assertEqual(report['point']['remaining']['core_seconds'], 1200 - cost)
            self.assertEqual(report['study']['remaining']['core_seconds'], 2400 - total)
            self.assertIsNone(report['point']['used']['core_seconds'])

    def test_live_then_unreconciled_child_cannot_be_settled(self):
        store = self.origin()
        raw, child = self.native(store)
        before = self.ledger(store)
        for alive in (True, False):
            if not alive:
                child.close()
            with self.assertRaisesRegex(RunStoreError, 'usage_exit_unverified'):
                store.settle_usage(raw['attempt_id'])
            self.assertEqual(self.ledger(store), before)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
            with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
                store.check_execution_start()

    def test_competing_settlements_commit_once_across_processes(self):
        store = self.origin()
        key = self.reconciled(store)
        before = self.ledger(store)
        ctx = multiprocessing.get_context('spawn')
        ready, children = ctx.Barrier(3), []
        try:
            for _ in range(2):
                reader, writer = ctx.Pipe(False)
                p = ctx.Process(target=_debit, args=(self.root, store.run_dir, key, ready, writer))
                p.start()
                writer.close()
                children.append((reader, p))
            ready.wait(30)
            receipts = []
            for reader, p in children:
                self.assertTrue(reader.poll(30))
                receipts.append(reader.recv())
                p.join(30)
                self.assertEqual(p.exitcode, 0)
            self.assertCountEqual([r['duplicate'] for r in receipts], [True, False])
            self.assertEqual(self.ledger(store)[:-1], before)
            self.assertEqual(store.task_usage()['budget_debit']['execution_seconds'], receipts[0]['upper_bound_seconds'])
        finally:
            for reader, p in children:
                reader.close()
                if p.is_alive():
                    p.terminate()
                    p.join(10)
                p.close()

    def test_original_readers_never_mistake_a_debit_for_an_unused_budget(self):
        store = self.origin()
        key = self.reconciled(store)
        store.settle_usage(key)
        # A pre-extension reader knows only the last resource record per
        # attempt. An unknown state would silently contribute zero seconds.
        with store.read_snapshot() as view, view._connect() as db:
            state, raw = db.execute("SELECT status,detail_json FROM events WHERE phase='execution' "
                                    "AND action='resource' AND target=? ORDER BY seq DESC LIMIT 1", (key,)).fetchone()
        self.assertEqual((state, json.loads(raw)['state']), ('uncertain', 'uncertain'))
        self.assertEqual(store.check_execution_start()['state'], 'bounded')
        self.assertEqual(store.task_usage()['uncertain_attempts'], [key])
        self.assertIsNone(store.task_usage()['used']['wall_seconds'])

    def test_lost_or_edited_debit_cannot_release_budget(self):
        store = self.origin()
        key = self.reconciled(store)
        store.settle_usage(key)
        with store._connect(write=True) as db:
            db.execute("UPDATE events SET detail_json=json_set(detail_json,'$.cores',0) "
                       "WHERE json_extract(detail_json,'$.bound_version')=1")
        for check in (store.check_execution_start, lambda: store.settle_usage(key), lambda: store.reserve_execution('solve', 1, 10)):
            with self.assertRaisesRegex(RunStoreError, 'invalid_task_usage'):
                check()
        with store._connect(write=True) as db:
            db.execute("DELETE FROM events WHERE json_extract(detail_json,'$.bound_version')=1")
        with self.assertRaisesRegex(RunStoreError, 'invalid_task_usage'):
            store.task_usage()

    def test_root_member_and_family_debit_are_not_transferable(self):
        store = self.origin()
        child = self.freeze(store.run_dir.parent.parent, 'refreeze')
        key = self.reconciled(child)
        with self.assertRaisesRegex(RunStoreError, 'unknown_execution_attempt'):
            store.settle_usage(key)
        receipt = child.settle_usage(key)
        amount = receipt['upper_bound_seconds']
        for view in (store, child):
            self.assertEqual(view.task_usage()['remaining']['execution_seconds'], 3600 - amount)
            self.assertEqual(view.native_check_usage(task=True)['wall_seconds'], amount)
        self.assertEqual(store.native_check_usage()['checks'], 0)
        self.assertEqual(child.native_check_usage()['checks'], 1)

    def process_tree(self, count):
        children, identities = [], []
        for _ in range(count):
            child = LocalEndpoint()
            self.addCleanup(child.close)
            child.launch()
            children.append(child)
            process = psutil.Process(child.proc.pid)
            identities.append(dict(pid=process.pid, process_start=process.create_time()))
        return children, identities

    def test_repeated_pid_cannot_evict_a_surviving_sibling(self):
        store = self.origin()
        with workstation_slot(reserve_cores=1) as slot:
            meter = store.reserve_execution('doctor', 1, 30).start()
            with external_scope(slot, meter):
                launch = begin_exposure()
                (one, two), ids = self.process_tree(2)
                launch.publish(state='connected', processes=ids)
                before = self.ledger(store)
                with self.assertRaisesRegex(RunStoreError, 'external_identity_conflict'):
                    launch.publish(state='unverified', processes=[ids[0], ids[0]])
                self.assertEqual(self.ledger(store), before)
            key = meter.finish('failed')['attempt_id']
        one.close()
        self.assertIsNone(two.proc.poll())
        reopened = RunStore(store.run_dir)
        with self.assertRaisesRegex(RunStoreError, 'external_process_alive'):
            reopened.reconcile_execution(key)
        with self.assertRaisesRegex(RunStoreError, 'usage_exit_unverified'):
            reopened.settle_usage(key)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            reopened.check_execution_start()
        two.close()
        reopened.reconcile_execution(key)
        self.assertEqual(reopened.settle_usage(key)['usage'], 'bounded')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_late_subset_must_include_newly_discovered_live_descendants_on_reopen(self):
        store = self.origin()
        with workstation_slot(reserve_cores=1) as slot:
            meter = store.reserve_execution('doctor', 1, 30).start()
            with external_scope(slot, meter):
                launch = begin_exposure()
                (one, two, three), ids = self.process_tree(3)
                launch.publish(state='connected', processes=ids[:2])
                launch.publish(state='closing', processes=ids[::-1])
                two.close()
                one.close()
                # Only the third, newly identified PID is still alive.
                self.assertFalse(launch.complete(dict(local_host(), processes=ids[:1])))
            key = meter.finish('failed')['attempt_id']
        reopened = RunStore(store.run_dir)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        with self.assertRaisesRegex(RunStoreError, 'external_process_alive'):
            reopened.reconcile_execution(key)
        three.close()
        self.assertEqual(reopened.reconcile_execution(key)['exit_proof'], 'observed_tree_gone')
        self.assertFalse(reopened.settle_usage(key)['duplicate'])
        self.assertEqual(reopened.check_execution_start()['bounded_attempts'], [key])

    def test_prior_descendant_exits_before_shrinking_snapshot_without_losing_identity(self):
        store = self.origin()
        with workstation_slot(reserve_cores=1) as slot:
            meter = store.reserve_execution('doctor', 1, 30).start()
            with external_scope(slot, meter):
                launch = begin_exposure()
                (one, two), ids = self.process_tree(2)
                launch.publish(state='connected', processes=ids)
                two.close()
                launch.publish(state='closing', processes=ids[:1])
                launch.publish(state='closing', processes=[])
                self.assertFalse(launch.complete(dict(local_host(), processes=ids[:1])))
            key = meter.finish('failed')['attempt_id']
        one.close()
        reopened = RunStore(store.run_dir)
        reopened.reconcile_execution(key)
        self.assertEqual(reopened.settle_usage(key)['usage'], 'bounded')
        self.assertEqual(reopened.check_execution_start()['state'], 'bounded')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_conflicting_birth_and_false_exit_claim_cannot_replace_live_identities(self):
        store = self.origin()
        with workstation_slot(reserve_cores=1) as slot:
            meter = store.reserve_execution('doctor', 1, 30).start()
            with external_scope(slot, meter):
                launch = begin_exposure()
                (one, two), ids = self.process_tree(2)
                launch.publish(state='connected', processes=ids)
                original = self.ledger(store)
                # The OS children are real; only the conflicting birth time is synthetic.
                wrong = dict(ids[1], process_start=ids[1]['process_start'] + 1)
                for change in (dict(state='unverified', processes=[wrong]),
                               dict(state='exited', proof='no_launch'),
                               dict(state='exited', proof='observed_tree_gone')):
                    with self.assertRaisesRegex(RunStoreError, 'external_identity_conflict'):
                        launch.publish(**change)
                    self.assertEqual(self.ledger(store), original)
                    self.assertIsNone(two.proc.poll())
                one.close()
                two.close()
                self.assertTrue(launch.complete(dict(local_host(), processes=ids[::-1])))
            meter.finish('completed')
        self.assertEqual(store.check_execution_start()['state'], 'measured')
        self.assertFalse(store.external_holds())

    def test_debit_without_a_matching_pre_exit_tree_is_rejected(self):
        store = self.origin()
        with workstation_slot(reserve_cores=1) as slot:
            meter = store.reserve_execution('solve', 1, 100).start()
            with external_scope(slot, meter):
                # An absent PID is not a positive observation that this process existed.
                launch = begin_exposure()
                child = LocalEndpoint()
                self.addCleanup(child.close)
                child.launch()
                pid = child.proc.pid
                known = dict(pid=pid, process_start=psutil.Process(pid).create_time())
                child.close()
                launch.publish(state='unverified', processes=[known])
            key = meter.finish('failed')['attempt_id']
        store.reconcile_execution(key)
        with self.assertRaisesRegex(RunStoreError, 'usage_process_identity_unverified'):
            store.settle_usage(key)
        self.assertIsNone(store.task_usage()['remaining']['execution_seconds'])

    def test_exit_ledger_may_release_capacity_not_debit_when_clock_is_missing(self):
        store = self.origin()
        raw, child = self.native(store)
        child.close()
        key = raw['attempt_id']
        with patch('omp_platform.store._usage.clock_witness', return_value=None):
            store.reconcile_execution(key)
        self.assertFalse(store.external_holds())
        with self.assertRaisesRegex(RunStoreError, 'usage_exit_clock_missing'):
            store.settle_usage(key)
        self.assertIsNone(store.task_usage()['remaining']['core_seconds'])

    def test_bounded_event_is_recomputed_even_with_replaced_head(self):
        store = self.origin()
        key = self.reconciled(store)
        store.settle_usage(key)
        with store._connect(write=True) as db:
            last = json.loads(db.execute("SELECT detail_json FROM events WHERE json_extract(detail_json,'$.bound_version')=1").fetchone()[0])
            last['upper_bound_seconds'] = 0
            db.execute("UPDATE events SET detail_json=? WHERE json_extract(detail_json,'$.bound_version')=1", (json.dumps(last),))
            db.execute("UPDATE run_kv SET value_json=? WHERE key='task_usage_head'", (json.dumps(canonical_digest(last)),))
        with self.assertRaisesRegex(RunStoreError, 'invalid_task_usage'):
            RunStore(store.run_dir).check_execution_start()

    def test_wrong_key_snapshot_and_nondurable_time_claims_are_not_evidence(self):
        store = self.origin()
        key = self.reconciled(store)
        with self.assertRaisesRegex(RunStoreError, 'unknown_execution_attempt'):
            store.settle_usage(key + '-unknown')
        with self.assertRaisesRegex(RunStoreError, 'protected_task_fact'):
            store.append_event(phase='execution', action='resource', target=key, status='bounded', mutating=True)
        with self.assertRaisesRegex(RunStoreError, 'protected_task_fact'):
            store.set_kv('task_usage_head', '0' * 64)
        with self.assertRaisesRegex(RunStoreError, 'read_only_snapshot'):
            with store.read_snapshot() as view:
                view.settle_usage(key)
        path = store.run_dir / 'input/spec-snapshot.json'
        path.write_bytes(path.read_bytes() + b' ')
        before = self.ledger(store)
        with self.assertRaisesRegex(RunStoreError, 'invalid_spec_snapshot'):
            store.settle_usage(key)
        self.assertEqual(self.ledger(store), before)

    def test_bounded_history_survives_reboot_without_requalifying_other_unknowns(self):
        store = self.origin()
        key = self.reconciled(store)
        receipt = store.settle_usage(key)
        before = self.ledger(store)
        with patch('omp_platform.store._external._boot_id', return_value='another-boot'):
            reopened = RunStore(store.run_dir)
            self.assertTrue(reopened.settle_usage(key)['duplicate'])
            self.assertEqual(reopened.task_usage()['budget_debit']['execution_seconds'], receipt['upper_bound_seconds'])
            self.assertEqual(before, self.ledger(store))
        meter = store.reserve_execution('solve', 1, 5).start()
        meter.finish('interrupted', verified_end=False)
        self.assertEqual(store.task_usage()['state'], 'unproven')
        self.assertIsNone(store.task_usage()['remaining']['execution_seconds'])
        self.assertTrue(store.settle_usage(key)['duplicate'])
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            store.check_execution_start()

    def test_failed_head_update_rolls_back_debit_before_retry(self):
        import sqlite3
        store = self.origin()
        key = self.reconciled(store)
        before = self.ledger(store)
        with store._connect(write=True) as db:
            db.execute("CREATE TRIGGER stop_head BEFORE INSERT ON run_kv WHEN NEW.key='task_usage_head' "
                       "BEGIN SELECT RAISE(ABORT,'head_unavailable'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'head_unavailable'):
            store.settle_usage(key)
        self.assertEqual(self.ledger(store), before)
        self.assertEqual(store.task_usage()['state'], 'unproven')
        with store._connect(write=True) as db:
            db.execute("DROP TRIGGER stop_head")
        self.assertFalse(RunStore(store.run_dir).settle_usage(key)['duplicate'])
        self.assertEqual(self.ledger(store)[:-1], before)

    def test_native_bound_is_included_once_even_after_loss_of_the_wrapper_receipt(self):
        store = self.origin()
        key = self.reconciled(store)
        seconds = store.settle_usage(key)['upper_bound_seconds']
        with store._connect(write=True) as db:
            db.execute("DELETE FROM events WHERE action='native_check'")
        self.assertEqual(store.native_check_usage()['checks'], 0)
        self.assertEqual(store.native_check_usage(task=True)['wall_seconds'], seconds)
        observed = []
        def attempt(cap):
            observed.append(cap)
            return {'status': 'UNKNOWN'}
        result = run_native_check('doctor', 1, attempt, store=store)
        self.assertTrue(result['resource_usage']['charged'])
        maximum = store.verify_spec_snapshot_integrity()['spec']['resource_limits']['max_wall_seconds']
        self.assertEqual(observed, [min(3600, maximum) - seconds])
        self.assertEqual(store.task_usage()['attempts'], 2)

    def test_pending_and_unknown_saga_not_cleared_by_settlement(self):
        store = self.origin()
        key = self.reconciled(store)
        tx, _ = store.begin_transaction(idempotency_key='pending', layer='solve', request={}, preview_sha256='p')
        for state in ('pending', 'unknown-interrupted'):
            if state != 'pending':
                store.finalize_transaction(tx_id=tx['tx_id'], status=state)
            before = self.ledger(store)
            with self.assertRaisesRegex(RunStoreError, 'unresolved_transaction'):
                store.settle_usage(key)
            self.assertEqual(self.ledger(store), before)
            self.assertEqual(store.has_unresolved_transactions()[0]['status'], state)
            self.assertIsNone(store.task_usage()['remaining']['execution_seconds'])

    def test_accounting_never_revives_a_stopped_task(self):
        store = self.origin()
        key = self.reconciled(store)
        self.cli('stop-task', store.run_dir, '--scope', 'task', '--reason', 'operator stop')
        store.settle_usage(key)
        for retry in (lambda: store.reserve_execution('retry', 1, 1), lambda: admit_task(store.run_dir, operation='solve')):
            with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
                retry()
        self.assertIsNone(store.get_active_grant())
        self.assertIsNone(store.get_kv('solve_job'))
