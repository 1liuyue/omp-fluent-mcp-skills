"""Task accounting. Only clocks, host capacity and external RPCs are substituted."""
import json
import math
import os
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli_ops import admit_task
from omp_platform.jobs.supervision import reserved_workstation_resources, run_native_check, workstation_slot
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, RunStoreError
from tests.test_task_admission import TaskProject
from tests.test_task_lineage import study_points


def receipt(label, **values):
    if os.getenv('OMP_B3_SHOW_RECEIPTS') == '1':
        print('RECEIPT-' + label, json.dumps(values, sort_keys=True, allow_nan=False), flush=True)


class ResourceTests(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))
        self.tick = 0

    def budget(self, project, **limits):
        run = init_project_run(project, run_id='origin', decision='budgeted task', task_budget=limits)
        return RunStore(run['run_dir'])

    def clock(self):
        self.enterContext(patch('omp_platform.store._usage._clock', side_effect=lambda: (100000 + self.tick, self.tick)))

    def charge(self, store, op, cores, seconds, *, status='completed'):
        meter = store.reserve_execution(op, cores, seconds)
        meter.start()
        self.tick += seconds
        return meter.finish(status, peak=1000 * cores)

    def test_a_cumulative_cost_is_inherited_by_refreeze_and_continuation(self):
        project = self.project()
        root = self.budget(project, execution_seconds=3600)
        self.assertEqual(root.task_usage()['remaining']['execution_seconds'], 3600)
        self.clock()
        self.charge(root, 'mesh-check', 1, 100)
        self.charge(root, 'mesh', 2, 500)
        self.charge(root, 'solve', 2, 1800)
        frozen = self.freeze(project, 'refrozen')
        self.charge(frozen, 'resume', 2, 600)
        last = RunStore(init_project_run(project, decision='continue', run_id='derived',
                                        task_parent=frozen.run_dir, relationship='continuation')['run_dir'])
        usage = RunStore(last.run_dir).task_usage()
        self.assertEqual(usage['used']['execution_seconds'], 3000)
        self.assertEqual(usage['remaining']['execution_seconds'], 600)
        self.assertEqual(usage['used']['core_seconds'], 5900)
        self.assertEqual(usage['used']['peak_sampled_rss_bytes'], 2000)
        self.assertEqual(usage['attempts'], 4)
        self.assertEqual(usage['task_id'], root.task_identity()['task_id'])
        receipt('C', root=root.run_dir.name, refreeze=frozen.run_dir.name, continuation=last.run_dir.name,
                task_id=usage['task_id'], limits=usage['limits'], used=usage['used'], remaining=usage['remaining'])
        with self.assertRaisesRegex(RunStoreError, 'insufficient_task_budget'):
            last.reserve_execution('retry', 2, 601)
        self.charge(last, 'retry', 2, 600, status='rolled_back')
        with self.assertRaisesRegex(RunStoreError, 'task_budget_exhausted'):
            admit_task(root.run_dir, operation='solve')
        with self.assertRaisesRegex(RunStoreError, 'task_budget_immutable'):
            init_project_run(project, decision='no reset', run_id='bad', task_budget=dict(execution_seconds=7200))

    def test_b_overlap_is_wall_union_not_sum_or_cpu_measurement(self):
        root, low, high = study_points(self.project())
        self.clock()
        a = low.reserve_execution('solve', 2, 100)
        b = high.reserve_execution('solve', 4, 100)
        self.assertEqual(root.task_usage()['reserved']['core_seconds'], 600)
        a.start()
        b.start()
        self.tick = 100
        a.finish('completed', peak=500)
        b.finish('completed', peak=800)
        report = root.task_usage()
        self.assertEqual(report['used']['wall_seconds'], 100)
        self.assertEqual(report['used']['execution_seconds'], 200)
        self.assertEqual(report['used']['core_seconds'], 600)
        self.assertEqual(report['used']['peak_sampled_rss_bytes'], 800)
        for point, cost in ((low, 200), (high, 400)):
            usage = point.task_usage()
            self.assertEqual(usage['point']['used']['execution_seconds'], 100)
            self.assertEqual(usage['point']['used']['core_seconds'], cost)
            self.assertEqual(usage['study']['remaining']['core_seconds'], 1800)
            self.assertEqual(usage['point']['remaining']['core_seconds'], 1200 - cost)
            with self.assertRaisesRegex(RunStoreError, 'insufficient_point_budget'):
                point.reserve_execution('solve', 2, 600)

    def test_c_compensation_still_costs_and_same_receipt_is_idempotent(self):
        store = self.budget(self.project(), execution_seconds=60)
        self.clock()
        meter = store.reserve_execution('solve', 2, 60)
        meter.start()
        self.tick = 22
        first = meter.finish('rolled_back')
        self.tick += 10
        self.assertEqual(first, meter.finish('rolled_back'))
        self.assertEqual(first['core_seconds'], 44)
        with self.assertRaisesRegex(RunStoreError, 'settlement_conflict'):
            meter.finish('completed')
        usage = store.task_usage()
        self.assertEqual(usage['used']['execution_seconds'], 22)
        self.assertIsNone(usage['used']['peak_sampled_rss_bytes'])
        self.assertEqual(usage['reserved']['execution_seconds'], 0)
        self.assertEqual(usage['remaining']['execution_seconds'], 38)
        self.assertIsNone(usage['remaining']['core_seconds'])

    def test_delayed_reservation_cannot_start_after_another_rpc_overran(self):
        project = self.project()
        origin = self.budget(project, execution_seconds=100)
        other = self.freeze(project, 'other')
        self.clock()
        first = origin.reserve_execution('solve', 1, 70).start()
        second = other.reserve_execution('retry', 1, 30)
        self.tick += 75
        first.finish('wall_time_exhausted')
        with self.assertRaisesRegex(RunStoreError, 'insufficient_task_budget'):
            second.start()
        self.assertEqual(origin.task_usage()['remaining']['execution_seconds'], 25)
        self.assertEqual(other.task_usage()['attempts'], 1)
        self.assertEqual(other.task_usage()['reserved']['execution_seconds'], 0)
        with origin.reserve_execution('retry', 1, 25):
            self.tick += 25
        self.assertEqual(other.task_usage()['remaining']['execution_seconds'], 0)

    def test_budget_exhaustion_blocks_compute_but_allows_delivery(self):
        store = self.budget(self.project(), execution_seconds=10)
        self.clock()
        self.charge(store, 'reopen-check', 1, 10)
        with self.assertRaisesRegex(RunStoreError, 'task_budget_exhausted'):
            admit_task(store.run_dir, operation='solve')
        self.assertEqual(admit_task(store.run_dir, operation='deliver')['allow_actions'], ['deliver'])

    def test_uncertain_sibling_usage_cancels_unstarted_reservation(self):
        project = self.project()
        store = self.budget(project, core_seconds=1000)
        self.clock()
        meter = store.reserve_execution('solve', 1, 20).start()
        pending = self.freeze(project, 'sibling').reserve_execution('retry', 2, 50)
        self.tick += 10
        meter.finish('unconfirmed_exit', verified_end=False)
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            pending.start()
        self.assertIsNone(store.task_usage()['used']['core_seconds'])
        self.assertEqual(store.task_usage()['reserved']['core_seconds'], 0)


    def test_d_invalid_usage_or_missing_receipt_is_never_zero_cost(self):
        store = self.budget(self.project(), core_seconds=100)
        self.clock()
        for value in (math.nan, math.inf, -1, True, 0):
            with self.subTest(value=value), self.assertRaisesRegex(RunStoreError, 'invalid_resource'):
                store.reserve_execution('solve', 2, value)
        meter = store.reserve_execution('solve', 2, 10)
        meter.start()
        self.tick = 2
        meter.finish('failed')
        with store._connect(write=True) as conn:
            conn.execute("DELETE FROM events WHERE phase='execution' AND action='resource' AND status='settled'")
        with self.assertRaisesRegex(RunStoreError, 'invalid_task_usage'):
            store.task_usage()
        with self.assertRaisesRegex(RunStoreError, 'invalid_task_usage'):
            admit_task(store.run_dir, operation='solve')

    def test_unreliable_clock_and_lost_rss_have_distinct_effects(self):
        store = self.budget(self.project(), wall_seconds=32)
        self.clock()
        meter = store.reserve_execution('solve', 2, 20)
        meter.start()
        self.tick = -1
        with self.assertRaisesRegex(RunStoreError, 'invalid_resource_clock'):
            meter.finish('failed')
        report = store.task_usage()
        self.assertIsNone(report['remaining']['wall_seconds'])
        self.assertEqual(report['state'], 'unproven')
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            store.reserve_execution('retry', 1, 10)

    def test_f_slot_checks_live_ram_cores_and_preserves_other_owners_on_failure(self):
        with patch('psutil.cpu_count', return_value=4), patch('psutil.virtual_memory') as memory:
            memory.return_value.available = 10 * 10**9
            with workstation_slot(max_slots=2, reserve_cores=3, reserve_ram_gb=5):
                with self.assertRaisesRegex(RunStoreError, 'core_budget_exceeded'):
                    with workstation_slot(max_slots=2, reserve_cores=2):
                        self.fail('second slot oversubscribed CPU')
                with self.assertRaisesRegex(RunStoreError, 'insufficient_available_memory'):
                    with workstation_slot(max_slots=2, reserve_cores=1, reserve_ram_gb=5):
                        self.fail('second slot oversubscribed RAM')
                self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3)
            self.assertEqual(reserved_workstation_resources()['reserved_ram_gb'], 0)
        self.assertFalse(list(self.root.rglob('*.meta.json')))

    def test_native_check_failed_attempt_slot_debit_and_exhaustion_across_cli(self):
        project = self.project()
        result = self.cli('init-run', '--project-dir', project, '--run-id', 'budgeted', '--decision', 'check',
                          '--task-execution-seconds', 8, '--task-core-seconds', 10)
        store = RunStore(result['run_dir'])
        self.clock()
        def invoke(seconds):
            self.assertEqual(seconds, 5)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
            self.tick += 5
            raise RuntimeError('offline launch failed')
        with patch('psutil.cpu_count', return_value=4), patch('psutil.virtual_memory') as memory:
            memory.return_value.available = 40 * 10**9
            usage = run_native_check('mesh-check', 2, invoke, store=store)['resource_usage']
            self.assertTrue(usage['charged'])
            self.assertEqual(usage['core_seconds'], 10)
            self.assertEqual(usage['task_id'], result['task_id'])
            self.assertEqual(store.native_check_usage()['core_seconds'], 10)
            self.assertEqual(store.task_usage()['used']['core_seconds'], 10)
            self.assertEqual(store.task_usage()['attempts'], 1)
            self.assertEqual(run_native_check('doctor', 1, self.fail, store=store)['stage'], 'task_budget_exhausted')
        with self.assertRaisesRegex(RunStoreError, 'task_budget_exhausted'):
            admit_task(store.run_dir, operation='solve')

    def test_recovery_tighter_task_ceiling_does_not_modify_machine_policy(self):
        project = self.project()
        store = self.budget(project, recoveries=1)
        other = self.freeze(project, 'derived')
        store.record_recovery_attempt('tx-a', 1)
        store.record_recovery_attempt('tx-a', 1)
        self.assertEqual(other.task_usage()['used']['recoveries'], 1)
        with self.assertRaisesRegex(RunStoreError, 'task_recovery_budget_exhausted'):
            other.record_recovery_attempt('tx-b', 1)
        self.assertEqual(other.task_usage()['remaining']['recoveries'], 0)

    def test_live_session_reserves_once_across_reconnect_and_meters_opted_in_render(self):
        from unittest.mock import Mock
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer

        project = self.project()
        path = project / 'project.json'
        raw = json.loads(path.read_bytes())
        raw['figures'] = [dict(macro='contour_2d')]
        path.write_text(json.dumps(raw), encoding='utf-8')
        store = self.budget(project, execution_seconds=60, include_postprocess=True)
        admit_task(store.run_dir, operation='solve')
        self.clock()
        from tests.test_execution_closure import LocalEndpoint
        session = LocalEndpoint()
        session.exit_error, session.finished = False, True
        self.addCleanup(session.close)
        launcher = Mock(side_effect=session.launch)
        server = OmpMcpServer(backend=PyFluentBackend(launcher=launcher), allowed_roots=[self.root])
        self.addCleanup(server.call_tool, 'disconnect')
        args = dict(run_dir=str(store.run_dir))
        with patch('psutil.cpu_count', return_value=4), patch('psutil.virtual_memory') as memory:
            memory.return_value.available = 32 * 10**9
            for _ in range(2):
                self.assertEqual(server.call_tool('connect', dict(args, cores=2))['status'], 'ok')
            self.assertEqual(launcher.call_count, 1)
            self.assertEqual(store.task_usage()['reserved']['execution_seconds'], 60)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
            self.tick = 15
            closure = server.call_tool('disconnect')
            self.assertTrue(closure['exited'], closure)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
            self.assertEqual(store.task_usage()['used']['core_seconds'], 30)
            server.call_tool('set_workflow_phase', dict(args, layer='deliver'))
            template = store.verify_spec_snapshot_integrity()['spec']['figures'][0]['macro']
            def render(*args, **kwargs):
                self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
                self.tick += 3
                return {'status': 'unavailable', 'reason': 'offline_renderer_failed'}
            with patch('omp_platform.viz.solve_figures.render_solution', side_effect=render):
                out = server.call_tool('figure_render', dict(args, figure_id=template, template=template))
            self.assertEqual(out['reason'], 'offline_renderer_failed')
            self.assertEqual(store.task_usage()['used']['core_seconds'], 33)
            self.assertEqual(store.task_usage()['attempts'], 2)
            self.assertFalse(store.list_transactions())

    def test_unknown_disconnect_does_not_publish_a_final_charge_or_allow_relaunch(self):
        from unittest.mock import Mock
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer

        store = self.budget(self.project(), execution_seconds=60)
        admit_task(store.run_dir, operation='solve')
        self.clock()
        launcher = Mock()
        launcher.return_value.exit.side_effect = OSError('external session still unconfirmed')
        server = OmpMcpServer(backend=PyFluentBackend(launcher=launcher), allowed_roots=[self.root])
        args = dict(run_dir=str(store.run_dir))
        with patch('psutil.cpu_count', return_value=4), patch('psutil.virtual_memory') as memory:
            memory.return_value.available = 32 * 10**9
            self.assertEqual(server.call_tool('connect', args)['status'], 'ok')
            self.tick += 5
            self.assertFalse(server.call_tool('disconnect')['exited'])
            self.assertEqual(store.task_usage()['state'], 'unproven')
            self.assertIsNone(store.task_usage()['remaining']['execution_seconds'])
            self.assertIn('task_usage_unproven', str(server.call_tool('connect', args)))
        self.assertEqual(launcher.call_count, 1)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        self.assertEqual(store.task_status()['external_holds'][0]['state'], 'unverified')

    def test_nonfinite_and_negative_totals_refused_before_publishing_an_identity(self):
        project = self.project()
        for bad in [math.nan, math.inf, -1, True, 0]:
            with self.subTest(value=bad), self.assertRaisesRegex(RunStoreError, 'invalid_task_budget'):
                self.budget(project, wall_seconds=bad)
        self.assertFalse((project / 'runs/origin/.evidence/state.db').exists())

    def test_legacy_unattributed_and_preview_do_not_invent_consumption(self):
        legacy = RunStore(self.root / 'legacy')
        legacy.init_run(decision='legacy')
        self.assertIsNone(legacy.task_usage()['used']['execution_seconds'])
        self.assertEqual(legacy.task_usage()['state'], 'legacy_unattributed')
        store = self.budget(self.project(), execution_seconds=40)
        plan = admit_task(store.run_dir, operation='solve', check_only=True)
        self.assertEqual(plan['budget']['remaining']['execution_seconds'], 40)
        self.assertEqual(store.task_usage()['attempts'], 0)
