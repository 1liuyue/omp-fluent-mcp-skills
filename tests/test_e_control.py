"""Offline Worker and campaign supervision at real Job, Grant and delivery boundaries."""
from contextlib import contextmanager, redirect_stderr
from io import StringIO
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import h5py
import psutil

from omp_fluent_mcp.worker import dispatch, process_job
from omp_platform.jobs.supervision import reserved_workstation_resources
from omp_platform.post import report
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.store import RunStore, RunStoreError, sha256_file
from pyfluent_mcp_compat.backends import PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests import test_b5_production as production
from tests import _assessment_run
from tests.test_b5_backend import Reports, Setting
from tests.test_command_outcomes import cli
from tests.test_task_admission import TaskProject
from tests.workstation import isolated_workstation


class _SurfaceReports(Reports):
    def create(self, name):
        item = super().create(name)
        item.field = Setting(None, [])
        return item


class _WorkerTask(TaskProject, unittest.TestCase):
    def freeze(self, project, run_id='trial'):
        if self.monitored:
            path = project / 'project.json'
            spec = json.loads(path.read_bytes())
            spec['execution']['stages'][0]['monitor'] = {'batch_iterations': 1}
            spec['acceptance'] = dict(relative_tolerances=dict(mass=.001))
            path.write_text(json.dumps(spec))
        return super().freeze(project, run_id)


def _worker(root, pipe, release, target):
    os.environ.update(TEMP=str(root), TMP=str(root), TMPDIR=str(root))
    tempfile.tempdir = None
    case = _WorkerTask()
    case.monitored = target is _exit_during_delivery
    try:
        case.setUp()
        case.root = root
        case.enterContext(isolated_workstation(root))
        os.environ['OMP_FLUENT_ALLOWED_ROOTS'] = str(root)
        store, sdk, endpoint = production.BoundProduction.live_sdk(case)
        case.cli('solve', 'submit', store.run_dir)
        target(store, sdk, endpoint, pipe, release)
    finally:
        pipe.close()
        case.doCleanups()


def _pause_during_load(store, sdk, endpoint, pipe, release):
    verify = RunStore.verify_execution_owner
    observed = False

    def load(**kwargs):
        sdk.load(**kwargs)
        pipe.send(store.run_dir)
        if not pipe.poll(15) or pipe.recv() != 'pause':
            raise TimeoutError('pause barrier')

    def observe(ledger, *args, **kwargs):
        nonlocal observed
        job = verify(ledger, *args, **kwargs)
        if job['state'] == 'paused' and not observed:
            observed = True
            pipe.send(job)
            if not release.wait(15):
                raise TimeoutError('revocation barrier')
        return job

    sdk.settings.file.read_mesh = load
    with patch.object(RunStore, 'verify_execution_owner', observe):
        result = process_job(store.run_dir)
    pipe.send((result['state'], sdk.writes, endpoint.calls, endpoint.proc.returncode))


def _exit_during_delivery(store, sdk, endpoint, pipe, release):
    def save(**kwargs):
        sdk.save(**kwargs)
        path = Path(kwargs['file_name']).with_suffix('.dat.h5')
        iteration = sdk.writes.count(('iterate', 1))
        with h5py.File(path, 'a') as data:
            marker = f'({iteration} (unsteady? . #f) (data-file . "{path.name}"))'
            data['settings/Data Variables'] = [marker.encode()]

    sdk.settings.file.write_case_data = save
    sdk.settings.solution.report_definitions.surface = _SurfaceReports()
    write = report.atomic_write_text

    def staged(path, text):
        write(path, text)
        pipe.send((store.run_dir, store.get_kv('solve_job')['job_id'], path, endpoint.proc.returncode,
                   sdk.writes.count(('iterate', 1))))
        if not release.wait(15):
            raise TimeoutError('parent missed delivery barrier')
        os._exit(61)

    with patch.object(report, 'atomic_write_text', staged):
        result = process_job(store.run_dir)
    raise AssertionError((result['state'], result.get('detail'), result.get('delivery_error'),
                          [(t['status'], t['error_json']) for t in store.list_transactions()]))


class LaunchInterval(_WorkerTask):
    monitored = False

    def test_actions_narrowed_after_preview_before_sdk_launch(self):
        from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime

        store, sdk, endpoint = production.BoundProduction.live_sdk(self)
        self.cli('solve', 'submit', store.run_dir)
        launch = SessionLifetime.launch

        def narrow(lifetime, launcher, **kwargs):
            with store._connect(write=True) as db:
                db.execute(
                    "INSERT INTO grants (grant_id, scope, allow_actions_json, status, challenge_nonce, proposed_by, created_utc) "
                    "VALUES ('ro-lock', 'read-only', '[]', 'active', 'nonce-ro', 'test', '2026-01-01T00:00:00Z')"
                )
            return launch(lifetime, launcher, **kwargs)

        with patch.object(SessionLifetime, 'launch', narrow):
            result = process_job(store.run_dir)
        reopened = RunStore(store.run_dir)
        self.assertFalse(reopened.get_active_grant()['allow_actions'])
        self.assertEqual(endpoint.calls, 0, result)
        self.assertEqual(sdk.writes, [])
        self.assertFalse(reopened.list_transactions())
        self.assertFalse(reopened.external_holds())
        self.assertEqual(reopened.get_kv('solve_job')['state'], 'blocked')


class WorkerControl(unittest.TestCase):
    @contextmanager
    def worker(self, target):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_workstation(root))
        self.enterContext(patch.object(tempfile, 'tempdir', str(root)))
        self.enterContext(patch('pyfluent_mcp_compat.server.create_backend', return_value=PyFluentBackend(launcher=self.fail)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(root),
                                     OMP_FLUENT_CONFIG=str(root / 'config.toml')))
        ctx = multiprocessing.get_context('spawn')
        receiver, sender = ctx.Pipe()
        release = ctx.Event()
        child = ctx.Process(target=_worker, args=(root, sender, release, target))
        child.start()
        sender.close()
        try:
            self.assertTrue(receiver.poll(30))
            yield root, receiver, child, release
        finally:
            release.set()
            receiver.close()
            child.join(5)
            if child.is_alive():
                child.kill()
                child.join(10)
            child.close()

    def test_07_08_pause_then_revoke_during_pending_worker_rpc(self):
        with self.worker(_pause_during_load) as (root, pipe, child, release):
            run = pipe.recv()
            store = RunStore(run)
            tx, = store.has_unresolved_transactions()
            self.assertEqual(tx['status'], 'pending')
            client = OmpMcpServer(backend_mode='fake', allowed_roots=[root])

            def call(name, **kwargs):
                return client.call_tool(name, dict(run_dir=str(run), **kwargs))

            self.assertEqual(call('set_workflow_phase', layer='solve')['status'], 'ok')
            paused = call('solve_control', action='pause')
            self.assertEqual(paused['job']['state'], 'paused')
            pipe.send('pause')
            self.assertTrue(pipe.poll(15))
            owner = pipe.recv()
            self.assertEqual(owner['pid'], child.pid)
            self.assertEqual(owner['state'], 'paused')
            self.assertEqual(owner['process_start'], psutil.Process(child.pid).create_time())
            holds = store.external_holds()
            self.assertEqual(len(holds), 1)
            for fault, reason in ((patch('time.time', return_value=owner['lease_until'] + 1), 'Live owner'),
                                  (patch.object(psutil.Process, 'create_time', side_effect=psutil.AccessDenied(child.pid)),
                                   'process_identity_unverified')):
                with self.subTest(reason=reason), fault, redirect_stderr(StringIO()) as errors:
                    self.assertEqual(dispatch(root), 1)
                    self.assertIn(reason, errors.getvalue())
                self.assertTrue(child.is_alive())
                self.assertEqual(store.get_kv('solve_job')['state'], 'paused')
                self.assertEqual(store.has_unresolved_transactions(), [tx])
                self.assertEqual(store.external_holds(), holds)
            revoked = store.revoke_active_grant(reason='stop_task', stop_scope='task')
            self.assertEqual(revoked['stop']['state'], 'requested')
            self.assertIsNone(store.get_active_grant())
            self.assertEqual(store.external_holds(), holds)
            self.assertEqual(call('set_workflow_phase', layer='solve')['status'], 'ok')
            self.assertEqual(call('solve_control', action='resume')['error_code'], 'permission_denied')
            release.set()
            self.assertTrue(pipe.poll(15))
            state, writes, launches, exit_code = pipe.recv()
            child.join(10)
            self.assertEqual(child.exitcode, 0)
        self.assertEqual((state, writes, launches, exit_code), ('blocked', ['load'], 1, 0))
        reopened = RunStore(run)
        self.assertEqual(reopened.task_status()['stop']['scope'], 'task')
        self.assertEqual(reopened.get_kv('solve_job')['state'], 'blocked')
        self.assertFalse(reopened.external_holds())
        rolled_back, = reopened.list_transactions()
        self.assertEqual((rolled_back['tx_id'], rolled_back['outcome']), (tx['tx_id'], 'rollback_verified'))
        self.assertFalse(reopened.list_artifacts())
        self.assertEqual(dispatch(root), 0)
        self.assertEqual(reopened.task_usage()['attempts'], 1)

    def test_06_worker_dies_with_staged_report_only_delivery_can_resume(self):
        with self.worker(_exit_during_delivery) as (root, receiver, child, release):
            run, job_id, staged, endpoint_exit, iterations = receiver.recv()
            self.assertEqual((endpoint_exit, iterations), (0, 1))
            self.assertTrue(staged.is_file())
            store = RunStore(run)
            job, rows = store.get_kv('solve_job'), store.list_transactions()
            self.assertEqual((job['state'], job['job_id']), ('completed', job_id))
            self.assertEqual(rows[-1]['tx_id'], job['detail'])
            self.assertTrue(all(row['outcome'] == 'committed' for row in rows))
            self.assertFalse(store.external_holds())
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
            self.assertFalse((run / 'result/report.md').exists())
            release.set()
            child.join(15)
            self.assertEqual(child.exitcode, 61)
        store = RunStore(run)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(dispatch(root), 0)
        before = store.get_kv('task_instruction'), store.task_usage()
        self.assertEqual(before[1]['attempts'], 1)
        _, source = verified_solution(store, verify_fields=True)
        self.assertEqual(source['tx_id'], job['detail'])
        paths = list((run / 'solve/final').iterdir())
        hashes = {p: sha256_file(p) for p in paths}
        code, pending = cli('solve', 'run', run)
        self.assertEqual(code, 2, pending)
        self.assertTrue(pending['reopened'])
        self.assertFalse(pending['command_outcome']['met'])
        delivery = pending['assessment']['delivery']
        self.assertEqual((delivery['state'], delivery['last_attempt']['status']), ('pending', 'started'))
        self.assertFalse(delivery['report']['registered'])
        with self.assertRaisesRegex(RunStoreError, 'No queued solve'):
            process_job(run)
        code, report_result = cli('build-report', run)
        self.assertEqual(code, 0, report_result)
        self.assertEqual(report_result['assessment']['delivery']['state'], 'complete')
        code, completed = cli('solve', 'run', run)
        self.assertEqual(code, 0, completed)
        self.assertTrue(completed['command_outcome']['met'])
        self.assertEqual((store.get_kv('solve_job'), store.list_transactions()), (job, rows))
        self.assertEqual((store.get_kv('task_instruction'), store.task_usage()), before)
        self.assertEqual({p: sha256_file(p) for p in paths}, hashes)


class ControlFreeze(unittest.TestCase):
    def test_unknown_between_mcp_authorization_and_pause_allows_only_stop(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_workstation(root))
        store = _assessment_run.freeze(root)
        _assessment_run.queue(store)
        owner = store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = store.begin_transaction(idempotency_key='J', layer='solve', preview_sha256='P',
                                        worker='W', request={})
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[root])

        def call(tool, **kwargs):
            return server.call_tool(tool, dict(run_dir=str(store.run_dir), **kwargs))

        self.assertEqual(call('set_workflow_phase', layer='all')['status'], 'ok')
        transition = RunStore.transition_solve_job

        def lost_response(ledger, *args, **kwargs):
            store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted')
            return transition(ledger, *args, **kwargs)

        with patch.object(RunStore, 'transition_solve_job', lost_response):
            result = call('solve_control', action='pause')
        self.assertEqual(result.get('error_code'), 'writes_frozen_interrupted', result)
        self.assertEqual(store.get_kv('solve_job'), owner)
        grant = store.get_active_grant()
        gates = store.list_gates()
        for action in ('pause', 'resume', 'retry', 'submit', 'checkpoint', 'initialize'):
            self.assertEqual(call('solve_control', action=action)['error_code'], 'writes_frozen_interrupted')
        self.assertEqual(call('approve_gate', gate_id='delivery', verdict='PASS', reason='no authority')['error_code'],
                         'writes_frozen_interrupted')
        self.assertEqual(store.get_active_grant(), grant)
        self.assertEqual(store.list_gates(), gates)
        self.assertEqual(call('solve_control', action='interrupt')['job']['state'], 'interrupting')
        self.assertEqual(store.task_status()['stop']['state'], 'requested')
        unresolved, = store.has_unresolved_transactions()
        self.assertEqual((unresolved['tx_id'], unresolved['status']), (tx['tx_id'], 'unknown-interrupted'))
        self.assertEqual(store.task_usage()['attempts'], 0)
