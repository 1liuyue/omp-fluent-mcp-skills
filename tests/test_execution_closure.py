"""Isolation tests for external execution. Only the Fluent endpoint and host sizing are simulated."""
from contextlib import ExitStack
import multiprocessing
import subprocess
import sys
import tempfile

import psutil

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from omp_fluent_mcp.cli_ops import admit_task
from omp_platform.project import init_project_run
from omp_platform.jobs.supervision import reserved_workstation_resources, workstation_slot
from tests import test_execution_races as races
from tests.test_execution_races import _receive
from omp_platform.store import RunStore, RunStoreError
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_task_admission import TaskProject
from tests.workstation import isolated_workstation
from tests._host_receipts import host_matrix


class Endpoint:
    def __init__(self):
        self.calls = 0
        self.exit_error = True
        self.finished = False

    def launch(self, **kwargs):
        self.calls += 1
        return self

    def exit(self):
        if self.exit_error:
            raise OSError('connection lost before exit acknowledgement')

    def wait_process_finished(self, wait):
        return self.finished


class LocalEndpoint(Endpoint):
    """A real OS process with an intentionally independent RPC acknowledgement."""
    def launch(self, **kwargs):
        # A Windows venv executable is a redirector with a second, unowned-by-Popen
        # process. Pin the actual interpreter so the observed PID is the one we join.
        python = getattr(sys, '_base_executable', None) or sys.executable
        self.proc = subprocess.Popen([python, '-I', '-S', '-c', 'import sys; sys.stdin.buffer.read(1)'],
                                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        self.connection_properties = SimpleNamespace(fluent_host_pid=self.proc.pid, cortex_pid=self.proc.pid)
        return super().launch(**kwargs)

    def close(self):
        proc = getattr(self, 'proc', None)
        if proc is not None:
            proc.stdin.close()
            proc.wait(timeout=15)

    def exit(self):
        super().exit()
        if self.finished:
            self.close()


def _survivor(control, signal=None):
    if signal is not None:
        child = multiprocessing.get_context('spawn').Process(target=_survivor, args=(signal,))
        child.start()
        signal.close()
    control.send(os.getpid())
    if control.poll(60):
        try:
            control.recv()
        except EOFError:
            pass
    control.close()
    if signal is not None:
        os._exit(29)  # Host exited; its child has a separate parent-controlled pipe.


def _abandon(root, path, controller, child, descendant):
    tempfile.tempdir = str(root)
    isolated_workstation(root).start()  # dedicated spawn process
    store = RunStore(path)
    job = store.get_kv('solve_job')
    store.transition_solve_job(job['job_id'], 'claim', worker='lost')
    endpoint = Endpoint()

    def launch(**kwargs):
        proc = multiprocessing.get_context('spawn').Process(target=_survivor, args=(child, descendant))
        proc.start()
        controller.send(proc.pid)
        if _receive(controller) != 'tree_ready':
            raise RuntimeError('no process observation')
        endpoint.connection_properties = SimpleNamespace(fluent_host_pid=proc.pid, cortex_pid=proc.pid)
        return endpoint.launch(**kwargs)

    with (patch('psutil.cpu_count', return_value=8),
          patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)),
          workstation_slot(max_slots=3, reserve_cores=2, reserve_ram_gb=3) as slot):
        server = OmpMcpServer(backend=PyFluentBackend(launcher=launch), allowed_roots=[root])
        server.worker_slot = slot
        server.worker_id = 'lost'
        args = dict(run_dir=str(path))
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        with patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', side_effect=host_matrix):
            preview = server.call_tool('cfd_transaction', dict(args, dry_run=True, patch={'solve_spec': True}))
            if preview.get('preview_sha256') != job['preview_sha256']:
                raise RuntimeError('stale_job_preview')
            server.execution_meter = store.reserve_execution('solve', 2, 60).start()
            result = server.call_tool('connect', dict(args, cores=2))
        controller.send((result['status'], endpoint.calls))
        controller.close()
        os._exit(23)


def _capacity(root, control):
    tempfile.tempdir = str(root)
    isolated_workstation(root).start()  # dedicated spawn process
    with (patch('psutil.cpu_count', return_value=4),
          patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9))):
        for count in (3, 2):
            try:
                with workstation_slot(max_slots=2, reserve_cores=count, reserve_ram_gb=2) as index:
                    control.send((index, reserved_workstation_resources()['reserved_cores']))
            except RunStoreError as exc:
                control.send(str(exc))
        control.close()


def _contender(root, run, channel, action, attempt, start):
    tempfile.tempdir = str(root)
    isolated_workstation(root).start()  # dedicated spawn process
    store = RunStore(run)
    with channel:
        channel.send('ready')
        if not start.wait(35):
            raise TimeoutError('stop barrier')
        try:
            if action == 'exit':
                channel.send(store.reconcile_execution(attempt)['exit_proof'])
            else:
                run = init_project_run(store.run_dir.parent.parent, decision='execute frozen task', run_id=action)
                channel.send(run['task_id'])
        except RunStoreError as exc:
            channel.send(str(exc))

class ExecutionClosure(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS='3', OMP_FLUENT_MIN_AVAILABLE_RAM_GB='1'))
        self.enterContext(patch('psutil.cpu_count', return_value=8))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)))
        self.project_dir = self.project()
        self.endpoint = Endpoint()

    def server(self):
        server = OmpMcpServer(backend=PyFluentBackend(launcher=self.endpoint.launch), allowed_roots=[self.root])
        self.addCleanup(server.call_tool, 'disconnect')
        return server

    def disconnect_failure(self, **limits):
        run = init_project_run(self.project_dir, run_id='original', decision='run', task_budget=limits or None)
        self.store = RunStore(run['run_dir'])
        self.args = dict(run_dir=run['run_dir'], cores=2)
        self.initial = admit_task(self.store.run_dir, operation='solve')
        self.first = self.server()
        opened = self.first.call_tool('connect', self.args)
        self.assertEqual(opened['status'], 'ok', opened)
        out = self.first.call_tool('disconnect')
        self.assertFalse(out['exited'], out)
        self.assertEqual(self.endpoint.calls, 1)
        self.assertEqual(self.store.task_usage()['state'], 'unproven')

    def assert_fenced(self, server, store):
        result = server.call_tool('connect', dict(run_dir=str(store.run_dir), cores=2))
        self.assertEqual(self.endpoint.calls, 1, result)
        self.assertIn('external_exit_unverified', str(result))
        self.assertEqual(store.task_usage()['attempts'], 1)

    def interrupt_creation(self):
        with patch.object(RunStore, 'init_run', side_effect=OSError('before child birth')):
            with self.assertRaisesRegex(OSError, 'before child birth'):
                self.freeze(self.project_dir, 'interrupted')
        with self.store.read_snapshot() as view, view._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM run_kv WHERE key GLOB 'task_pending:*'").fetchone()[0], 1)

    def test_close23_stop_precedes_competing_exit_and_child_recovery(self):
        from omp_platform.store._coordination import execution_fence
        endpoint = self.local_endpoint()
        self.disconnect_failure()
        endpoint.close()
        self.interrupt_creation()
        data = self.store.task_status()
        attempt = data['external_holds'][0]['attempt_id']
        start = multiprocessing.get_context('spawn').Event()
        actions = ('exit', 'interrupted', 'replacement')
        contenders = [self.spawn(_contender, self.store.run_dir, act, attempt, start) for act in actions]
        for _, channel in contenders:
            self.assertEqual(_receive(channel), 'ready')
        with execution_fence():
            start.set()
            stop = self.store.revoke_active_grant(stop_scope='task')['stop']
        for act, (proc, channel) in zip(actions, contenders):
            reply = _receive(channel)
            proc.join(timeout=15)
            self.assertEqual(proc.exitcode, 0)
            if act == 'exit':
                self.assertEqual(reply, 'observed_tree_gone')
            else:
                self.assertEqual(reply, data['task_id'])
                child = RunStore(self.store.run_dir.parent / act)
                self.assertEqual(child.task_status()['stop'], stop)
                with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
                    admit_task(child.run_dir, operation='solve')
                self.assertIsNone(child.get_active_grant())
        self.assertFalse(self.store.external_holds())
        self.assertIsNone(self.store.get_active_grant())
        self.assertEqual(self.store.task_status()['stop'], stop)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(endpoint.calls, 1)

    def test_close24_status_preview_and_assessment_do_not_recover(self):
        from omp_platform.post.assessment import assess_run
        self.local_endpoint()
        self.disconnect_failure()
        self.interrupt_creation()
        self.endpoint.close()  # Reconciliation is possible, but no read is allowed to do it.
        def snapshot():
            with self.store.read_snapshot() as view, view._connect() as db:
                sql = [list(map(tuple, db.execute('SELECT * FROM ' + t)))
                       for t in ('events', 'run_kv', 'transactions', 'grants', 'run_meta', 'gates')]
            return sql, {p.name: p.read_bytes() for p in self.root.glob('*.meta.json')}
        before = snapshot()
        server = self.server()
        view = server.call_tool('run_status', {'run_dir': str(self.store.run_dir)})
        self.assertEqual(view['status'], 'ok', view)
        self.assertFalse(view['task']['executable'])
        self.assertEqual(view['task']['external_holds'][0]['state'], 'unverified')
        self.assertEqual(view['task']['budget']['attempts'], 1)
        self.assertEqual(view['assessment']['verification_depth'], 'summary')
        self.assertEqual(assess_run(self.store, scope='solve', depth='full')['verification_depth'], 'full')
        self.assertEqual(server.call_tool('case_inspect', {'run_dir': str(self.store.run_dir)})['status'], 'ok')
        self.assertEqual(admit_task(self.store.run_dir, operation='read-only', check_only=True)['allow_actions'], [])
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            admit_task(self.store.run_dir, operation='solve', check_only=True)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        self.assertEqual(self.store.native_check_usage(task=True)['checks'], 0)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.endpoint.calls, 1)
    def test_close01_unlimited_reconnect(self):
        self.disconnect_failure()
        self.assertEqual(self.store.task_usage()['limits'], {})
        self.assert_fenced(self.first, self.store)

    def test_close02_limited_budget(self):
        self.disconnect_failure(execution_seconds=60)
        self.assertIsNone(self.store.task_usage()['remaining']['execution_seconds'])
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            self.store.check_execution_budget()
        self.assert_fenced(self.first, self.store)

    def test_close03_recovery_ceiling_only(self):
        self.disconnect_failure(recoveries=1)
        self.assert_fenced(self.first, self.store)

    def test_close04_fresh_server(self):
        self.disconnect_failure()
        self.assert_fenced(self.server(), RunStore(self.store.run_dir))

    def test_close04_legacy_attempt_reserved_before_a_sibling_connect(self):
        from omp_platform.project.manager import _project_inputs
        from omp_platform.tx import freeze_spec_snapshot
        from omp_platform.store._external import external_scope
        from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime
        endpoint = self.local_endpoint()
        project = self.project_dir
        old = RunStore(project / 'runs' / 'legacy')
        spec, manifest = _project_inputs(project)
        snapshot = freeze_spec_snapshot(spec, old.run_dir, input_manifest_sha256=manifest)
        old.init_run(run_id='legacy', decision='old', spec_sha256=snapshot['spec_sha256'],
                     snapshot_file_sha256=snapshot['snapshot_file_sha256'])
        admit_task(old.run_dir, operation='solve')
        peer = self.freeze(project, 'peer')
        admit_task(peer.run_dir, operation='solve')
        with workstation_slot(reserve_cores=1) as slot, old.reserve_execution('connection', 1, 60) as meter:
            server = self.server()
            self.assertEqual(server.call_tool('connect', dict(run_dir=str(peer.run_dir)))['status'], 'ok')
            self.assertFalse(server.call_tool('disconnect')['exited'])
            calls = []
            with external_scope(slot, meter), self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
                SessionLifetime().launch(lambda: calls.append('duplicate'))
            self.assertFalse(calls)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        endpoint.close()
        peer.reconcile_execution(peer.external_holds()[0]['attempt_id'])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(endpoint.calls, 1)

    def test_close04_legacy_launch_is_protected_without_fabricating_history(self):
        from omp_platform.project.manager import _project_inputs
        from omp_platform.tx import freeze_spec_snapshot
        project = self.project_dir
        store = RunStore(project / 'runs' / 'old')
        source, manifest = _project_inputs(project)
        frozen = freeze_spec_snapshot(source, store.run_dir, input_manifest_sha256=manifest)
        store.init_run(run_id='old', decision='before task attribution', spec_sha256=frozen['spec_sha256'],
                       snapshot_file_sha256=frozen['snapshot_file_sha256'])
        before = (store.run_dir / 'input/spec-snapshot.json').read_bytes()
        endpoint = self.local_endpoint()
        admit_task(store.run_dir, operation='solve')
        session = self.server()
        self.assertEqual(session.call_tool('connect', dict(run_dir=str(store.run_dir)))['status'], 'ok')
        self.assertFalse(session.call_tool('disconnect')['exited'])
        hold = RunStore(store.run_dir).external_holds()[0]
        self.assertIsNone(store.task_identity())
        blocked = self.server().call_tool('connect', dict(run_dir=str(store.run_dir)))
        self.assertIn('external_exit_unverified', str(blocked))
        self.assertEqual(store.external_holds(), [hold])
        self.assertIsNone(store.task_usage()['used']['execution_seconds'])
        with self.assertRaisesRegex(RunStoreError, 'protected_task_fact'):
            store.set_kv('task_external_legacy', {})
        successor = self.freeze(project, 'refrozen')
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            admit_task(successor.run_dir, operation='solve')
        endpoint.close()
        self.assertEqual(store.reconcile_execution(hold['attempt_id'])['usage'], 'unproven')
        self.assertEqual(admit_task(successor.run_dir, operation='solve')['status'], 'active')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertIsNone(successor.task_usage()['used']['execution_seconds'])
        self.assertIsNone(store.task_identity())
        self.assertEqual((store.run_dir / 'input/spec-snapshot.json').read_bytes(), before)
        self.assertEqual(endpoint.calls, 1)

    def test_close06_new_study_point_cannot_borrow_a_live_sibling_solver(self):
        from tests.test_task_lineage import study_points
        control, left, right = study_points(self.project_dir)
        endpoint = self.local_endpoint()
        admit_task(left.run_dir, operation='solve')
        server = self.server()
        self.assertEqual(server.call_tool('connect', dict(run_dir=str(left.run_dir)))['status'], 'ok')
        # A different point can queue under the same finite Study ceiling while usage is bounded.
        right_job = self.cli('solve', 'submit', right.run_dir)['job']
        self.assertFalse(server.call_tool('disconnect')['exited'])
        self.assert_fenced(self.server(), left)
        with self.assertRaisesRegex(RunStoreError, 'study_usage_unproven'):
            right.transition_solve_job(right_job['job_id'], 'claim', worker='different')
        self.assertEqual(right_job['state'], 'queued')
        self.assertEqual(len(control.external_holds()), 1)
        self.assertFalse(right.external_holds())
        self.assertEqual(endpoint.calls, 1)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        endpoint.close()
        left.reconcile_execution(left.external_holds()[0]['attempt_id'])
        self.assertFalse(control.external_holds())
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(right.get_kv('solve_job'), right_job)
        with self.assertRaisesRegex(RunStoreError, 'study_usage_unproven'):
            right.transition_solve_job(right_job['job_id'], 'claim', worker='different')

    def test_close06_refreeze_continuation_and_queued_worker(self):
        armed = self.freeze(self.project_dir, 'queued')
        queued = self.cli('solve', 'submit', armed.run_dir)['job']
        self.disconnect_failure()
        for name in ('refreeze', 'continuation'):
            link = {} if name == 'refreeze' else dict(task_parent=self.store.run_dir, relationship='continuation')
            child = RunStore(init_project_run(self.project_dir, run_id=name, decision='continue', **link)['run_dir'])
            with self.subTest(name=name):
                self.assertEqual(self.store.task_identity()['task_id'], child.task_identity()['task_id'])
                with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
                    admit_task(child.run_dir, operation='solve')
                self.assertFalse(child.has_activated_grant())
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            armed.transition_solve_job(queued['job_id'], 'claim', worker='different')
        self.assertEqual(armed.get_kv('solve_job')['state'], 'queued')
        denied = self.cli('solve', 'submit', self.store.run_dir, expected=1)
        self.assertIn('external_exit_unverified', str(denied))
        self.assertIsNone(self.store.get_kv('solve_job'))
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            self.store.begin_transaction(layer='solve', request={}, idempotency_key='direct', preview_sha256='P',
                                         grant_id=self.initial['grant_id'])
        self.assertFalse(self.store.list_transactions())
        self.assertEqual(self.endpoint.calls, 1)

    def local_endpoint(self):
        self.endpoint = LocalEndpoint()
        self.addCleanup(self.endpoint.close)
        return self.endpoint

    def reconcile(self, attempt=None, *, expected=0):
        attempt = attempt or self.store.task_status()['external_holds'][0]['attempt_id']
        return self.cli('reconcile-execution', self.store.run_dir, '--attempt', attempt, expected=expected)

    def spawn(self, target, *args):
        ctx = multiprocessing.get_context('spawn')
        channel, child = ctx.Pipe()
        proc = ctx.Process(target=target, args=(self.root, *args[:1], child, *args[1:]))
        proc.start()
        child.close()
        self.addCleanup(races.ExecutionRaces._close, proc, channel)
        return proc, channel

    def test_close07_exit_before_disconnect_is_still_a_measured_interval(self):
        endpoint = self.local_endpoint()
        store = self.freeze(self.project_dir)
        admit_task(store.run_dir, operation='solve')
        server = self.server()
        args = dict(run_dir=str(store.run_dir))
        self.assertEqual(server.call_tool('connect', args)['status'], 'ok')
        endpoint.close()
        reply = server.call_tool('disconnect')
        self.assertFalse(reply['exit_acknowledged'])
        self.assertTrue(reply['exited'], reply)
        self.assertEqual(store.task_usage()['state'], 'measured')
        self.assertFalse(store.external_holds())
        self.assertEqual(endpoint.calls, 1)

    def test_close08_unknown_clock_alone_is_not_a_solver(self):
        store = self.freeze(self.project_dir)
        with patch('omp_platform.store._usage._clock', side_effect=[(50, 10), (51, 9)]):
            meter = store.reserve_execution('mesh-check', 1, 10).start()
            with self.assertRaisesRegex(RunStoreError, 'invalid_resource_clock'):
                meter.finish('failed')
        self.assertFalse(store.external_holds())
        self.assertEqual(store.task_usage()['state'], 'unproven')
        self.assertEqual(admit_task(store.run_dir, operation='solve')['status'], 'active')
        endpoint = self.local_endpoint()
        endpoint.exit_error, endpoint.finished = False, True
        server = self.server()
        self.assertEqual(server.call_tool('connect', dict(run_dir=str(store.run_dir)))['status'], 'ok')
        self.assertTrue(server.call_tool('disconnect')['exited'])
        self.assertEqual(endpoint.calls, 1)
        self.assertIsNone(store.task_usage()['used']['execution_seconds'])

    def test_close10_no_observed_pid_requires_a_local_boot_boundary(self):
        # Boot change is simulated. No caller-supplied identity or bypass flag is accepted.
        with patch('omp_platform.store._external._boot_id', return_value='start'):
            self.disconnect_failure()
            self.assertIn('external_identity_unverified', str(self.reconcile(expected=1)))
        with patch('omp_platform.store._external._boot_id', return_value='after-restart'):
            self.assertEqual(self.reconcile()['exit_proof'], 'host_rebooted')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(self.store.task_usage()['state'], 'unproven')
        self.assertEqual(self.endpoint.calls, 1)

    def test_close12_old_launch_cannot_publish_again_after_a_restart_in_same_interval(self):
        from omp_platform.store._external import external_scope
        from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime
        endpoint = self.local_endpoint()
        endpoint.exit_error, endpoint.finished = False, True
        store = self.freeze(self.project_dir)
        admit_task(store.run_dir, operation='solve')
        with (workstation_slot(reserve_cores=1) as slot,
              store.reserve_execution('connection', 1, 60) as meter,
              external_scope(slot, meter)):
            a, b = SessionLifetime(), SessionLifetime()
            self.assertTrue(a.close(a.launch(endpoint.launch))['exited'])
            current = b.launch(endpoint.launch)
            head = store.get_kv('task_usage_head')
            with self.assertRaisesRegex(RunStoreError, 'external_owner_changed'):
                a.exposure.complete({k: a.exposure.fact[k] for k in ('host', 'boot', 'processes')})
            self.assertEqual(store.get_kv('task_usage_head'), head)
            self.assertEqual(store.external_holds()[0]['state'], 'connected')
            self.assertIsNone(current.proc.poll())
            self.assertTrue(b.close(current)['exited'])
        self.assertEqual(endpoint.calls, 2)
        self.assertEqual(store.task_usage()['attempts'], 1)
        self.assertEqual(store.task_usage()['state'], 'measured')

    def test_close13_live_direct_connection_cannot_be_borrowed_or_double_launched(self):
        self.store = self.freeze(self.project_dir)
        grant = admit_task(self.store.run_dir, operation='solve')
        endpoint = self.local_endpoint()
        endpoint.exit_error, endpoint.finished = False, True
        server = self.server()
        args = dict(run_dir=str(self.store.run_dir))
        self.assertEqual(server.call_tool('connect', args)['status'], 'ok')
        self.assert_fenced(self.server(), self.store)
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            self.store.begin_transaction(layer='solve', idempotency_key='not-ours', preview_sha256='P',
                                         request={}, grant_id=grant['grant_id'])
        self.assertEqual(server.call_tool('connect', args)['reused'], True)
        self.assertTrue(server.call_tool('disconnect')['exited'])
        self.assertEqual(endpoint.calls, 1)
        self.assertFalse(self.store.external_holds())

    def test_close07_verified_exit_allows_continuation(self):
        endpoint = self.local_endpoint()
        self.disconnect_failure()
        blocked = self.reconcile(expected=1)
        self.assertIn('external_process_alive', str(blocked))
        self.assertIsNone(endpoint.proc.poll())
        endpoint.close()
        receipt = self.reconcile()
        self.assertEqual(receipt['exit_proof'], 'observed_tree_gone')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(self.store.get_active_grant()['grant_id'], self.initial['grant_id'])
        endpoint.exit_error = False
        endpoint.finished = True
        reopened = self.server()
        self.assertEqual(reopened.call_tool('connect', self.args)['status'], 'ok')
        self.assertTrue(reopened.call_tool('disconnect')['exited'])
        self.assertEqual(endpoint.calls, 2)
        self.assertEqual(self.store.task_usage()['attempts'], 2)

    def test_close08_reconciliation_is_not_a_refund(self):
        self.local_endpoint()
        self.disconnect_failure(core_seconds=120)
        self.endpoint.close()
        self.reconcile()
        self.assertFalse(self.store.task_status()['external_holds'])
        self.assertIsNone(self.store.task_usage()['remaining']['core_seconds'])
        self.assertIn('task_usage_unproven', str(self.server().call_tool('connect', self.args)))
        self.assertEqual(self.endpoint.calls, 1)

    def test_close09_worker_dies_then_solver_host_dies_before_child(self):
        self.store = self.freeze(self.project_dir)
        job = self.cli('solve', 'submit', self.store.run_dir)['job']
        ctx = multiprocessing.get_context('spawn')
        with ExitStack() as pipes:
            host, host_child, leaf, leaf_child = [pipes.enter_context(c) for c in (*ctx.Pipe(), *ctx.Pipe())]
            proc, control = self.spawn(_abandon, self.store.run_dir, host_child, leaf_child)
            host_child.close()
            leaf_child.close()
            main = psutil.Process(_receive(host))
            child = psutil.Process(_receive(leaf))
            self.assertEqual(_receive(control), main.pid)
            control.send('tree_ready')
            self.assertEqual(_receive(control), ('ok', 1))
            proc.join(15)
            self.assertEqual(proc.exitcode, 23)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
            self.assertEqual(self.store.transition_solve_job(job['job_id'], 'reconcile')['state'], 'blocked')
            self.assertIn('external_process_alive', str(self.reconcile(expected=1)))
            host.send('finish')
            main.wait(timeout=15)
            self.assertTrue(child.is_running())
            self.assertIn('external_process_alive', str(self.reconcile(expected=1)))
            with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
                self.store.check_execution_start()
            leaf.send('finish')
            child.wait(timeout=15)
            self.reconcile()
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(self.store.task_usage()['state'], 'unproven')
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'blocked')

    def test_close10_missing_identity_and_wait_ack_do_not_prove_exit(self):
        self.endpoint.exit_error = False
        self.endpoint.finished = True
        self.disconnect_failure()
        self.assertIn('external_identity_unverified', str(self.reconcile(expected=1)))
        self.assert_fenced(self.server(), self.store)

    def test_close10_queryable_process_identity_is_not_liveness(self):
        # PID information can outlive execution. Observe real termination while the parent
        # still owns its OS handle. A reaped child also establishes absence on POSIX.
        from omp_platform.store._external import process_observation
        endpoint = self.local_endpoint()
        endpoint.launch()
        pid = endpoint.proc.pid
        original = psutil.Process(pid)
        fact = dict(pid=pid, process_start=original.create_time())
        self.assertEqual(process_observation(fact), 'alive')
        if sys.platform == 'win32':
            import _winapi
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            self.addCleanup(_winapi.CloseHandle, handle)
            endpoint.close()
            self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_OBJECT_0)
            # Only the creation-time query is stale. The wait object is not mocked.
            with patch('psutil.Process', return_value=original):
                self.assertEqual(process_observation(fact), 'exited')
        else:
            endpoint.proc.stdin.close()
            endpoint.proc.wait(timeout=15)
            self.assertEqual(process_observation(fact), 'exited')
        self.assertEqual(endpoint.calls, 1)

    def test_close10_pid_reuse_or_access_denied_is_not_exit(self):
        endpoint = self.local_endpoint()
        self.disconnect_failure()
        pid = endpoint.proc.pid
        live = psutil.Process(pid)
        real = psutil.Process
        for replacement in (SimpleNamespace(create_time=lambda: live.create_time() + 5), psutil.AccessDenied(pid)):
            def observe(value=None):
                if value == pid:
                    if isinstance(replacement, Exception):
                        raise replacement
                    return replacement
                return real(value)
            with self.subTest(replacement=replacement), patch('psutil.Process', side_effect=observe):
                self.assertIn('external_identity_unverified', str(self.reconcile(expected=1)))
            self.assertIsNone(endpoint.proc.poll())
        self.assert_fenced(self.first, self.store)

    def test_close11_partial_launch_is_not_a_free_slot(self):
        endpoint = self.local_endpoint()
        real = endpoint.launch
        def abort(**kwargs):
            real(**kwargs)
            raise OSError('launch failed after child was created: SECRET_START_COMMAND')
        endpoint.launch = abort
        self.store = self.freeze(self.project_dir)
        admit_task(self.store.run_dir, operation='solve')
        result = self.server().call_tool('connect', dict(run_dir=str(self.store.run_dir), cores=2))
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('SECRET_START_COMMAND', str(result))
        self.assertIsNone(endpoint.proc.poll())
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        self.assert_fenced(self.server(), self.store)
        endpoint.close()
        self.assertIn('external_identity_unverified', str(self.reconcile(expected=1)))

    def test_close12_confirmed_empty_rollback_is_not_lost_on_disconnect(self):
        endpoint = self.local_endpoint()
        endpoint.finished, endpoint.exit_error = True, False
        endpoint.scheme = SimpleNamespace(eval=lambda expression: False)
        endpoint.settings = SimpleNamespace(file=SimpleNamespace(read_data=SimpleNamespace(is_active=lambda: False)))
        store = self.freeze(self.project_dir)
        admit_task(store.run_dir, operation='solve')
        server = self.server()
        args = dict(run_dir=str(store.run_dir))
        self.assertEqual(server.call_tool('connect', args)['status'], 'ok')
        checkpoint = server.backend.source_checkpoint('fresh', check=server.execution_meter.check)
        store.execution_meter = server.execution_meter
        self.assertTrue(server.backend.rollback(checkpoint, check=lambda: store.require_external_clear(continuing=True))['verified'])
        reply = server.call_tool('disconnect')
        self.assertTrue(reply['exited'], reply)
        self.assertFalse(reply['exit_requested'])
        self.assertFalse(store.external_holds())
        self.assertEqual(store.task_usage()['state'], 'measured')
        self.assertEqual(store.task_usage()['attempts'], 1)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(endpoint.calls, 1)

    def test_close12_duplicate_disconnect_and_old_receipt(self):
        self.local_endpoint()
        self.disconnect_failure()
        old = self.store.task_status()['external_holds'][0]['attempt_id']
        self.assertFalse(self.first.call_tool('disconnect')['exited'])
        self.assertEqual(self.store.task_usage()['attempts'], 1)
        self.endpoint.close()
        self.reconcile(old)
        current = self.server()
        self.assertEqual(current.call_tool('connect', self.args)['status'], 'ok')
        self.assertFalse(current.call_tool('disconnect')['exited'])
        new = self.store.task_status()['external_holds'][0]['attempt_id']
        self.assertNotEqual(old, new)
        before = self.store.get_kv('task_usage_head')
        self.assertTrue(self.reconcile(old)['duplicate'])
        self.assertEqual(before, self.store.get_kv('task_usage_head'))
        self.assertEqual(self.store.task_status()['external_holds'][0]['attempt_id'], new)
        self.assertEqual(self.store.task_usage()['attempts'], 2)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        self.endpoint.close()
        self.reconcile(new)

    def test_close13_detached_capacity_visible_to_another_process(self):
        self.local_endpoint()
        self.disconnect_failure()
        proc, control = self.spawn(_capacity)
        self.assertEqual(_receive(control), 'core_budget_exceeded')
        self.assertEqual(_receive(control), (1, 4))
        proc.join(15)
        self.assertEqual(proc.exitcode, 0)
        with self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(max_slots=1):
            self.fail('slot must remain reserved')
        with patch('psutil.virtual_memory', return_value=SimpleNamespace(available=4 * 10**9)):
            with self.assertRaisesRegex(RunStoreError, 'insufficient_available_memory'), workstation_slot(reserve_ram_gb=2):
                self.fail('RAM overbooking')
        from tests._assessment_run import freeze
        independent = freeze(self.root)
        self.assertNotEqual(independent.task_identity()['task_id'], self.store.task_identity()['task_id'])
        admit_task(independent.run_dir, operation='solve')
        previous = self.endpoint
        self.local_endpoint()
        self.endpoint.exit_error = False
        self.endpoint.finished = True
        other = self.server()
        self.assertEqual(other.call_tool('connect', dict(run_dir=str(independent.run_dir)))['status'], 'ok')
        self.assertTrue(other.call_tool('disconnect')['exited'])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        previous.close()
        self.reconcile()
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def committed_worker(self, *, clock_lost=False):
        from tests._assessment_run import freeze, final_files
        from omp_platform.tx.segments import transaction_request
        import json
        endpoint = self.local_endpoint()
        if clock_lost:
            def exit_before_clock_reset():
                endpoint.close()
                self.enterContext(patch('omp_platform.store._usage._clock', return_value=(0, -1)))
            endpoint.exit = exit_before_clock_reset
        self.store = freeze(self.root)
        self.backend._launcher = self.endpoint.launch
        job = self.cli('solve', 'submit', self.store.run_dir)['job']
        original = OmpMcpServer.call_tool
        preview = {}
        def offline(server, name, args=None):
            if name == 'cfd_transaction' and not args.get('dry_run'):
                store = server.execution_meter.store
                store.execution_meter = server.execution_meter
                tx, _ = store.begin_transaction(idempotency_key=job['job_id'], layer='solve',
                                                request=transaction_request(preview), worker=server.worker_id,
                                                preview_sha256=job['preview_sha256'])
                data = final_files(store)
                rows = json.loads((store.run_dir / 'solve/final/reload-receipt.json').read_bytes())
                for batch in rows['stages'][0]['batches']:
                    store.heartbeat(server.worker_id, observation=dict(batch, tx_id=tx['tx_id']))
                from tests._assessment_run import stage_solution
                stage_solution(store, tx['tx_id'])
                store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=data)
                return dict(status='committed', tx_id=tx['tx_id'])
            result = original(server, name, args)
            if name == 'cfd_transaction':
                preview.update(result)
            return result
        with (patch.object(OmpMcpServer, 'call_tool', offline),
              patch('pyfluent_mcp_compat.handlers_deliver.capability_matrix',
                    side_effect=lambda *a, **kw: preview['context']['capabilities'])):
            result = self.cli('solve', 'run', self.store.run_dir, expected=2)
        self.assertFalse(result['command_outcome']['met'])
        self.assertEqual(result['state'], 'completed')
        return result

    def test_close14_bad_settlement_does_not_discard_committed_solution(self):
        result = self.committed_worker(clock_lost=True)
        self.assertEqual(result['cleanup_error'], 'resource_settlement_unverified')
        self.assertEqual(self.store.task_usage()['state'], 'unproven')
        self.assertFalse(self.store.external_holds())
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        reopened = self.cli('solve', 'run', self.store.run_dir, expected=2)
        self.assertEqual(reopened['cleanup_error'], result['cleanup_error'])
        self.assertEqual(reopened['assessment']['transaction_integrity']['state'], 'committed')
        self.assertEqual(self.endpoint.calls, 1)

    def test_close14_committed_worker_cleanup_is_not_a_new_solve(self):
        result = self.committed_worker()
        self.assertEqual(result['cleanup_error'], 'session_exit_not_verified')
        reopened = self.cli('solve', 'run', self.store.run_dir, expected=2)
        self.assertEqual(reopened['assessment']['transaction_integrity']['state'], 'committed')
        self.assertEqual(reopened['cleanup_error'], result['cleanup_error'])
        self.assertEqual(self.endpoint.calls, 1)
        self.assertEqual(self.store.task_usage()['state'], 'unproven')
        self.endpoint.close()
        self.reconcile()
        self.assertNotIn('cleanup_error', self.cli('solve', 'run', self.store.run_dir))
        self.assertEqual(self.endpoint.calls, 1)

    def test_close15_exit_is_not_transaction_reconciliation(self):
        endpoint = self.local_endpoint()
        self.store = self.freeze(self.project_dir)
        grant = admit_task(self.store.run_dir, operation='solve')
        server = self.server()
        self.assertEqual(server.call_tool('connect', dict(run_dir=str(self.store.run_dir)))['status'], 'ok')
        self.store.execution_meter = server.execution_meter
        tx, _ = self.store.begin_transaction(layer='solve', idempotency_key='inflight', preview_sha256='P',
                                              request={}, grant_id=grant['grant_id'])
        self.assertFalse(server.call_tool('disconnect')['exited'])
        endpoint.close()
        self.reconcile()
        self.assertEqual(self.store.list_transactions()[0]['status'], 'pending')
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted')
        self.assertEqual(self.store.list_transactions()[0]['status'], 'unknown-interrupted')
        with self.assertRaisesRegex(RunStoreError, 'unresolved_or_halted'):
            admit_task(self.store.run_dir, operation='solve')
        self.assertEqual(endpoint.calls, 1)
