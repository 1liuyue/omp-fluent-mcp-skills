"""Study dispatch and workflow advancement at real queue/reopen boundaries (no Fluent)."""
from contextlib import redirect_stdout
import io
import json
import multiprocessing as mp
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_fluent_mcp.study import dispatch
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, RunStoreError
from omp_platform.studies.study import load
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from tests._assessment_run import freeze, solve_in
from tests._host_receipts import host_matrix
from tests.test_signoff_assessment import PROFILE
from tests.test_task_admission import TaskProject
from tests.workstation import isolated_workstation


def _at_spawn(account, root, control, ready, leave):
    """Crash at the subprocess boundary *after* real admission and Job commit."""
    os.environ.update(TEMP=root, TMP=root, TMPDIR=root)
    tempfile.tempdir = None
    isolated_workstation(account).start()
    store = RunStore(control)

    def hold(*_):
        ready.send(('queued', tempfile.gettempdir()))
        if not leave.wait(20):
            raise TimeoutError('missed contender')
        os._exit(73)

    backend = PyFluentBackend(launcher=lambda **kw: os._exit(76))
    with (patch('pyfluent_mcp_compat.server.create_backend', return_value=backend),
          patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', side_effect=host_matrix),
          patch('omp_fluent_mcp.cli_ops.capability_matrix', side_effect=host_matrix),
          patch('psutil.virtual_memory', return_value=SimpleNamespace(available=40 * 10**9)),
          patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=hold)):
        dispatch(store, load(store)['points']['low'], 'run', False)


def _failed_preflight(root, run):
    tempfile.tempdir = root
    isolated_workstation(root).start()
    store = RunStore(run)
    job_id = store.get_kv('solve_job')['job_id']
    store.transition_solve_job(job_id, 'claim', worker='first')
    store.transition_solve_job(job_id, 'blocked', worker='first', detail='host_admission_failed')



class StudyAdvance(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.root)))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=40 * 10**9)))

    def family(self, *, mesh=False, seconds=None):
        project = self.mesh_project() if mesh else self.project()
        if seconds:
            init_project_run(project, run_id='budget', decision='one study task', task_budget={'execution_seconds': seconds})
        plan = dict(name='study', schema_version=1, max_core_seconds=50000,
                    variables={'load': dict(role='air_inlet', field='velocity_m_s', minimum=.1, maximum=1.)},
                    objectives={'drop': dict(metric='pressure_drop', role='air_inlet', reference='outlet',
                                             weighting='area', iteration_abs_tol=.01, gci_limit_pct=1.)},
                    points=[dict(name='low', scale=1., values={'load': .1}),
                            dict(name='high', scale=1., values={'load': .7})])
        source = self.root / 'design.json'
        source.write_text(json.dumps(plan))
        trial = self.cli('study', 'preview', project, '--plan', source)
        self.assertFalse((project / 'runs' / 'study').exists())
        prepared = self.cli('study', 'create', project, '--plan', source)
        control = RunStore(prepared['control'])
        self.assertEqual(trial['points'], load(control)['points'])
        return control, *(RunStore(control.run_dir.parent / prepared['points'][name]) for name in ('low', 'high'))

    def run_one(self, control, name, expected, *options):
        trace = io.StringIO()
        with redirect_stdout(trace):
            code = main(['study', 'run', str(control.run_dir), '--point', name, *options])
        self.assertEqual(code, expected, trace.getvalue())
        return json.loads(trace.getvalue().split('\n', 1)[1])

    def test_launch_guard_never_materializes_a_future_member(self):
        from omp_fluent_mcp.advancement import advancing
        control, _, _ = self.family()
        unborn = control.run_dir.parent / 'future-cold-point'
        with advancing(unborn):
            self.assertFalse(unborn.exists())
        self.assertFalse(unborn.exists())


    def test_probe_rejects_replaced_mesh_even_with_committed_transaction(self):
        control, low, _ = self.family(mesh=True)
        point = load(control)['points']['low']
        self.accepted_mesh(low)
        self.assertEqual(dispatch(control, point, 'probe', False)['state'], 'meshed')
        mesh = next((low.run_dir / 'setup/mesh').rglob('volume.cas.h5'))
        mesh.write_bytes(b'x' * mesh.stat().st_size)
        with self.assertRaisesRegex((RunStoreError, ValueError), 'mesh_handoff_required'):
            dispatch(control, point, 'probe', False)
        self.assertIsNone(low.get_kv('solve_job'))
        self.assertEqual(len(low.list_transactions()), 1)

    def test_watch_never_redispatches_a_point_held_between_queue_and_spawn(self):
        from omp_fluent_mcp.advancement import advancing
        from omp_fluent_mcp.worker import dispatch as watch

        control, low, _ = self.family()
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=OSError('interrupted')):
            self.run_one(control, 'low', 2)
        queued = low.get_kv('solve_job')
        self.assertEqual(queued['state'], 'queued')
        with patch('omp_fluent_mcp.worker.BatchSubprocessRunner.run_worker', side_effect=AssertionError('watch respawn')):
            with advancing(low.run_dir):
                self.assertEqual(watch(control.run_dir.parent.parent), 0)
        self.assertEqual(low.get_kv('solve_job'), queued)
        with patch('omp_fluent_mcp.worker.BatchSubprocessRunner.run_worker', return_value=2) as launch:
            self.assertEqual(watch(control.run_dir.parent.parent), 1)
        self.assertEqual(launch.call_count, 1)

    def test_producer_death_leaves_queue_but_competitor_never_spawns_twice(self):
        self.compete(self.root)

    def test_same_queue_different_temp_roots_cannot_spawn_twice_but_sibling_can_start(self):
        other = self.root / 'independent-temp'
        other.mkdir()
        with patch.dict(os.environ, TEMP=str(self.root), TMP=str(self.root), TMPDIR=str(self.root)):
            self.assertNotEqual(str(other), tempfile.gettempdir())
            self.compete(other)

    def compete(self, producer_temp):
        control, low, high = self.family()
        context = mp.get_context('spawn')
        ready, sender = context.Pipe(duplex=False)
        leave = context.Event()
        proc = context.Process(target=_at_spawn, args=(self.root, str(producer_temp), str(control.run_dir), sender, leave))
        proc.start()
        sender.close()
        try:
            self.assertTrue(ready.poll(20))
            self.assertEqual(ready.recv(), ('queued', str(producer_temp)))
            job = low.get_kv('solve_job')
            self.assertEqual(job['state'], 'queued')
            with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker',
                       side_effect=AssertionError('second Worker dispatch')):
                result = self.run_one(control, 'low', 2)
            self.assertEqual(result['points']['low']['reason'], 'member_advance_busy')
            if producer_temp != self.root:
                with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=OSError('other point')) as launch:
                    sibling = self.run_one(control, 'high', 2)
                self.assertEqual(sibling['points']['high']['reason'], 'other point')
                self.assertEqual(launch.call_count, 1)
                self.assertEqual(launch.call_args.args[0], high.run_dir)
                self.assertNotEqual(high.get_kv('solve_job')['job_id'], job['job_id'])
        finally:
            ready.close()
            leave.set()
            proc.join(15)
            if proc.is_alive():
                proc.kill()
                proc.join(10)
        self.assertEqual(proc.exitcode, 73)
        self.assertEqual(low.get_kv('solve_job'), job)
        if producer_temp == self.root:
            self.assertIsNone(high.get_kv('solve_job'))
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=OSError('spawn fault')):
            reopened = self.run_one(control, 'low', 2)
        self.assertEqual(reopened['points']['low']['reason'], 'spawn fault')
        self.assertEqual(low.get_kv('solve_job'), job)
        self.assertEqual(reopened['points']['high']['state'], 'not_selected')
        self.assertIsNot(reopened['assessment']['research_goal_met'], True)
        self.assertFalse(reopened['command_outcome']['met'])

    def test_point_then_global_stop_rechecked_after_reopening_queued_jobs(self):
        control, low, high = self.family()
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=OSError('spawn fault')) as start:
            self.run_one(control, 'low', 2)
            low.revoke_active_grant(reason='hold this point', stop_scope='point')
            local = self.run_one(control, 'low', 2)
            self.assertIn('point_stopped', local['points']['low']['reason'])
            self.run_one(control, 'high', 2)
            self.assertEqual(high.get_kv('solve_job')['state'], 'queued')
            high.revoke_active_grant(reason='stop all', stop_scope='task')
            global_stop = self.run_one(control, 'high', 2)
            self.assertIn('task_stopped', global_stop['points']['high']['reason'])
            self.assertEqual(start.call_count, 2)
            self.assertNotEqual(low.get_kv('solve_job')['job_id'], high.get_kv('solve_job')['job_id'])

    def test_two_design_points_compete_for_one_remaining_task_interval(self):
        from tests.test_execution_races import _child, _receive
        from omp_platform.studies.members import member_usage
        control, low, high = self.family(seconds=100)
        ctx = mp.get_context('spawn')
        ready = ctx.Event()
        workers = []
        try:
            for store in (low, high):
                parent, child = ctx.Pipe()
                proc = ctx.Process(target=_child, args=(child, ready, self.root, store.run_dir, 'reserve', 'study'))
                proc.start()
                child.close()
                workers.append((proc, parent))
            for _, pipe in workers:
                self.assertEqual(_receive(pipe), 'ready')
            ready.set()
            results = [_receive(pipe) for _, pipe in workers]
            self.assertCountEqual([row.get('reason', row.get('reserved')) for row in results],
                                  ['insufficient_task_budget', 70])
            for store in (control, low, high):
                self.assertEqual(store.task_usage()['remaining']['execution_seconds'], 30)
            for (proc, pipe), row in zip(workers, results, strict=True):
                if 'reserved' in row:
                    pipe.send('continue')
                    self.assertTrue(_receive(pipe)['ok'])
                proc.join(15)
                self.assertEqual(proc.exitcode, 0)
        finally:
            for proc, pipe in workers:
                pipe.close()
                if proc.is_alive():
                    proc.kill()
                    proc.join(10)
                proc.close()
        self.assertEqual(control.task_usage()['attempts'], 1)
        usage = member_usage([low, high])
        self.assertEqual(usage['settled_attempts'], 1)
        self.assertEqual(usage['state'], 'incomplete')
        # A manual selection does not erase a sibling's recorded cost.
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=OSError('spawn fault')):
            result = self.run_one(control, 'high', 2)
        self.assertEqual(result['usage'], usage)

    def test_preflight_failure_only_requeues_with_explicit_resume_after_owner_exit(self):
        control, low, _ = self.family()
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=OSError('launch interrupted')) as start:
            self.run_one(control, 'low', 2)
            original = low.get_kv('solve_job')
            worker = mp.get_context('spawn').Process(target=_failed_preflight, args=(str(self.root), low.run_dir))
            worker.start()
            worker.join(20)
            if worker.is_alive():
                worker.kill()
                worker.join(10)
            self.assertEqual(worker.exitcode, 0)
            worker.close()
            result = self.run_one(control, 'low', 2)
            self.assertEqual(result['points']['low']['detail'], 'host_admission_failed')
            self.assertEqual(start.call_count, 1)
            resumed = self.run_one(control, 'low', 2, '--resume')
            self.assertEqual(resumed['points']['low']['reason'], 'launch interrupted')
            queued = low.get_kv('solve_job')
            self.assertEqual(queued['state'], 'queued')
            self.assertEqual(queued['detail'], 'explicit_preflight_retry')
            self.assertEqual(start.call_count, 2)
            for key in ('job_id', 'preview_sha256', 'grant_id'):
                self.assertEqual(queued[key], original[key])
            self.assertFalse(low.list_transactions())

    def test_reopen_after_terminal_commit_before_job_event_never_admits_or_spawns(self):
        from tests.test_study_assessment import ResearchPoints
        self.project = freeze(self.root).run_dir.parent.parent
        control, definition, low, _ = ResearchPoints.points(self)
        solve_in(low, profile=PROFILE, completed=False, converged=False)
        before = low.get_kv('task_instruction'), low.get_kv('solve_job')
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=AssertionError('recompute')):
            result = dispatch(control, definition['points']['low'], 'run', True)
        self.assertEqual(result['state'], 'blocked')
        self.assertEqual(result['reason'], 'job_reconciliation_required')
        self.assertEqual(result['assessment']['transaction_integrity']['state'], 'committed')
        self.assertEqual((low.get_kv('task_instruction'), low.get_kv('solve_job')), before)
        self.assertEqual(len(low.list_transactions()), 1)
