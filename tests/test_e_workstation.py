"""Different scratch folders; one OS account, real locks, RunStores and process identities."""
from __future__ import annotations

from contextlib import ExitStack
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from omp_fluent_mcp.cli_ops import admit_task
from omp_platform.jobs.supervision import reserved_workstation_resources, workstation_slot
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, RunStoreError, _coordination
from omp_platform.store._external import begin_exposure, external_scope
from tests.test_task_admission import TaskProject
from tests.workstation import isolated_workstation


def receive(channel):
    if not channel.poll(30):
        raise TimeoutError('child did not reach the observation boundary')
    return channel.recv()


def _barrier(channel, value):
    channel.send(value)
    if receive(channel) != 'go':
        raise AssertionError('rendezvous protocol')


def _child(account, temp, pipe, run, mode, start):
    os.environ.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp), OMP_FLUENT_CONFIG=str(temp / 'local.toml'))
    tempfile.tempdir = None
    with (pipe, isolated_workstation(account), ExitStack() as stack,
          patch('psutil.cpu_count', return_value=4),
          patch('psutil.virtual_memory', return_value=SimpleNamespace(available=10 * 10**9))):
        store = RunStore(run)
        pipe.send(Path(tempfile.gettempdir()))
        if not start.wait(30):
            raise TimeoutError('start barrier')
        try:
            if mode == 'submit-again':
                active = store.get_active_grant()
                result = store.transition_solve_job('J', 'submit', grant_id=active['grant_id'], preview_sha256='P')
                pipe.send(result)
                return
            if mode == 'reserve':
                meter = store.reserve_execution('solve', 1, 70)
                _barrier(pipe, ('reserved', meter.seconds))
                meter.start()
                meter.finish('completed')
            elif mode == 'submit':
                grant = store.get_active_grant()
                first = True
                check, lock = store.require_task_not_stopped, _coordination.try_lock

                def observe(point):
                    nonlocal first
                    if first:
                        first = False
                        _barrier(pipe, point)

                def watched_lock(stream):
                    acquired = lock(stream)
                    if not acquired:
                        observe('fenced')
                    return acquired

                def validated(anchor):
                    check(anchor)
                    observe('validated')

                # Stop at whichever boundary is reached first: waiting on the actual
                # owner's lock, or (with a split lock) past the last cross-Run stop read.
                with (patch.object(_coordination, 'try_lock', watched_lock),
                      patch.object(store, 'require_task_not_stopped', validated)):
                    store.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256='P')
            else:
                slots = 2 if mode == 'occupy' else 1
                slot = stack.enter_context(workstation_slot(max_slots=slots, reserve_cores=3, reserve_ram_gb=6))
                if mode in ('occupy', 'exclusive'):
                    _barrier(pipe, ('held', slot))
                else:
                    meter = store.reserve_execution('connection', 3, 40).start()
                    with external_scope(slot, meter):
                        if mode == 'launch':
                            lock = _coordination.try_lock
                            def before_lock(stream):
                                _barrier(pipe, 'before_launch_lock')
                                return lock(stream)
                            try:
                                with patch.object(_coordination, 'try_lock', before_lock):
                                    attempt = begin_exposure()
                                (run / 'solve' / 'issued').write_bytes(b'issued')
                                attempt.not_launched()
                            finally:
                                meter.finish('finished')
                        else:
                            # The test process is the observable external endpoint. No
                            # RPC acknowledgement and no OS exit until the parent releases it.
                            attempt = begin_exposure()
                            attempt.publish(state='unverified', processes=[dict(
                                pid=os.getpid(), process_start=psutil.Process().create_time())])
                            meter.finish('session_exit_not_verified', verified_end=False)
                            stack.close()
                            _barrier(pipe, ('detached', meter.item['attempt_id']))
            pipe.send('completed')
        except RunStoreError as exc:
            pipe.send(str(exc))


class CrossTemp(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.parent_temp = self.root / 'mcp-temp'
        self.parent_temp.mkdir()
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.parent_temp)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MIN_AVAILABLE_RAM_GB='1'))
        self.enterContext(patch('psutil.cpu_count', return_value=4))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=10 * 10**9)))
        self.ctx = mp.get_context('spawn')
        self.start = self.ctx.Event()
        project = self.project()
        self.root_store = RunStore(init_project_run(project, run_id='base', decision='offline',
                                                   task_budget={'execution_seconds': 100})['run_dir'])
        self.peer = self.freeze(project, 'peer')
        self.assertEqual(self.root_store.task_identity()['task_id'], self.peer.task_identity()['task_id'])
        for store in (self.root_store, self.peer):
            admit_task(store.run_dir, operation='solve')

    def spawn(self, mode, *, store=None, shared=False):
        run = (store or self.peer).run_dir
        temp = self.parent_temp if shared else self.root / ('temp-' + mode + '-' + run.name)
        temp.mkdir(exist_ok=True)
        channel, writer = self.ctx.Pipe()
        process = self.ctx.Process(target=_child, args=(self.root, temp, writer, run, mode, self.start))
        process.start()
        writer.close()
        self.addCleanup(self.close, process, channel)
        self.assertEqual(receive(channel), temp)
        if not shared:
            self.assertNotEqual(temp, Path(tempfile.gettempdir()))
        return process, channel

    @staticmethod
    def close(proc, channel):
        if not channel.closed:
            channel.close()
            proc.join(5)
            if proc.is_alive():
                proc.kill()
                proc.join(10)
            proc.close()

    def finish(self, child, *, release=False):
        proc, channel = child
        if release:
            channel.send('go')
        result = receive(channel)
        proc.join(30)
        self.assertEqual(proc.exitcode, 0)
        self.close(proc, channel)
        return result

    def test_last_allowance_is_one_root_sql_decision(self):
        children = [self.spawn('reserve', store=s) for s in (self.root_store, self.peer)]
        self.start.set()
        messages = [receive(child[1]) for child in children]
        self.assertCountEqual(messages, [('reserved', 70), 'insufficient_task_budget'])
        self.assertEqual(self.root_store.task_usage()['remaining']['execution_seconds'], 30)
        for child, reply in zip(children, messages):
            if reply == ('reserved', 70):
                self.assertEqual(self.finish(child, release=True), 'completed')
            else:
                child[0].join(30)
                self.assertEqual(child[0].exitcode, 0)
        self.assertEqual(RunStore(self.peer.run_dir).task_usage()['attempts'], 1)

    def test_two_submitters_reopen_one_queue_record(self):
        children = self.spawn('submit-again'), self.spawn('submit-again', shared=True)
        self.start.set()
        reopened = RunStore(self.peer.run_dir)
        first, second = map(self.finish, children)
        self.assertEqual(first, second)
        self.assertEqual(first, reopened.get_kv('solve_job'))
        self.assertEqual((first['job_id'], first['state']), ('J', 'queued'))
        with reopened._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE action='solve_job:submit'").fetchone()[0], 1)
        with self.assertRaisesRegex(RunStoreError, 'different job'):
            reopened.transition_solve_job('other', 'submit', grant_id=first['grant_id'], preview_sha256='P')
        self.assertFalse(reopened.list_transactions())
        self.assertEqual(reopened.task_usage()['attempts'], 0)

    def test_stop_serializes_before_sibling_submit(self):
        child = self.spawn('submit')
        with _coordination.execution_fence():
            self.start.set()
            first = receive(child[1])
            self.root_store.revoke_active_grant(reason='stop', stop_scope='task')
        result = self.finish(child, release=True)
        self.assertEqual((first, result, self.peer.get_kv('solve_job')), ('fenced', 'task_stopped', None))

    def launch_stop(self, *, shared):
        child = self.spawn('launch', shared=shared)
        self.start.set()
        self.assertEqual(receive(child[1]), 'before_launch_lock')
        self.root_store.revoke_active_grant(reason='stop', stop_scope='task')
        result = self.finish(child, release=True)
        self.assertEqual(result, 'task_stopped')
        self.assertFalse((self.peer.run_dir / 'solve' / 'issued').exists())
        self.assertFalse(self.peer.external_holds())
        self.assertFalse(RunStore(self.peer.run_dir).task_status()['executable'])

    def test_stop_after_reservation_before_launch_different_temp(self):
        self.launch_stop(shared=False)

    def test_even_shared_temp_must_revalidate_launch_under_fence(self):
        self.launch_stop(shared=True)

    def test_other_configuration_cannot_expand_exclusive_slot(self):
        child = self.spawn('exclusive')
        self.start.set()
        self.assertEqual(receive(child[1]), ('held', 0))
        try:
            with (patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS='4'),
                  self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(reserve_cores=1)):
                self.fail('private configuration defeated a live exclusive check')
        finally:
            self.assertEqual(self.finish(child, release=True), 'completed')
        with workstation_slot(max_slots=1) as slot:
            self.assertEqual(slot, 0)

    def test_active_slot_and_capacity_are_not_local_to_tmp(self):
        child = self.spawn('occupy')
        self.start.set()
        self.assertEqual(receive(child[1]), ('held', 0))
        try:
            for slots, cores, ram, reason in ((1, 1, 1, 'workstation_busy'), (2, 2, 1, 'core_budget_exceeded'),
                                              (2, 1, 4, 'insufficient_available_memory')):
                with self.subTest(reason=reason), self.assertRaisesRegex(RunStoreError, reason):
                    with workstation_slot(max_slots=slots, reserve_cores=cores, reserve_ram_gb=ram):
                        pass
            self.assertEqual(reserved_workstation_resources(), {'reserved_cores': 3, 'reserved_ram_gb': 6})
            with workstation_slot(max_slots=2, reserve_cores=1, reserve_ram_gb=3) as slot:
                self.assertEqual(slot, 1)
                self.assertEqual(reserved_workstation_resources()['reserved_cores'], 4)
        finally:
            self.assertEqual(self.finish(child, release=True), 'completed')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_unverified_external_outlives_the_slot_lock_across_temps(self):
        child = self.spawn('detach')
        self.start.set()
        state, key = receive(child[1])
        self.assertEqual(state, 'detached')
        try:
            self.assertEqual(self.root_store.external_holds()[0]['attempt_id'], key)
            with self.assertRaisesRegex(RunStoreError, 'external_process_alive'):
                self.peer.reconcile_execution(key)
            with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
                self.root_store.check_execution_start()
            with self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(max_slots=1):
                pass
        finally:
            self.assertEqual(self.finish(child, release=True), 'completed')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3)
        self.assertEqual(self.peer.reconcile_execution(key)['exit_proof'], 'observed_tree_gone')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            self.root_store.check_execution_start()

    def test_explicit_pre_upgrade_temp_preserves_a_run_bound_hold(self):
        child = self.spawn('detach')
        self.start.set()
        state, key = receive(child[1])
        self.assertEqual(state, 'detached')
        try:
            # Recreate a pre-upgrade slot. The originating launcher used a
            # non-default TMPDIR unknown to any other process until inventory.
            custom = self.root / 'legacy-client'
            custom.mkdir()
            home = _coordination.workstation_root()
            current = home / 'omp-fluent-worker-slot-0.meta.json'
            old = custom / current.name
            row = json.loads(current.read_bytes())
            row.pop('max_slots')
            old.write_text(json.dumps(row))
            current.unlink()
            self.assertEqual(self.root_store.external_holds()[0]['attempt_id'], key)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
            with patch.dict(os.environ, TMPDIR=str(custom)):
                self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3)
                self.assertFalse((home / 'inherited.json').exists())
                with self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(max_slots=3):
                    self.fail('legacy single-slot capacity was expanded')
            old.unlink()
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3)
        finally:
            self.assertEqual(self.finish(child, release=True), 'completed')
        self.assertEqual(reserved_workstation_resources()['reserved_ram_gb'], 6)
        self.assertEqual(self.peer.reconcile_execution(key)['exit_proof'], 'observed_tree_gone')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            self.root_store.check_execution_start()

    def test_snapshot_rechecked_at_mcp_launch(self):
        self._reject_at_launch(self.peer.run_dir / 'input/spec-snapshot.json')

    def test_source_rechecked_at_mcp_launch(self):
        source = self.peer.verify_spec_snapshot_integrity()['spec']['source']
        self._reject_at_launch(self.peer.run_dir.parent.parent / source['rel_path'])

    def test_halt_rechecked_at_mcp_launch(self):
        self._reject_at_launch(None)

    def test_mcp_resource_shortfall_precedes_ledger_charge_and_launch(self):
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer

        calls = []
        def reject(**kwargs):
            calls.append(kwargs)
            raise RuntimeError('unexpected launch')

        run = dict(run_dir=str(self.peer.run_dir))
        server = OmpMcpServer(backend=PyFluentBackend(launcher=reject), allowed_roots=[self.root])
        server.call_tool('set_workflow_phase', dict(run, layer='solve'))
        for target, sample, reason in (
            ('shutil.disk_usage', SimpleNamespace(free=0), 'insufficient_disk'),
            ('psutil.virtual_memory', SimpleNamespace(available=0), 'insufficient_available_memory'),
        ):
            with self.subTest(fault=target), patch(target, return_value=sample):
                result = server.call_tool('connect', run)
                self.assertIn(reason, str(result))
                self.assertEqual(result['status'], 'error')
                self.assertFalse(calls)
                reopened = RunStore(self.peer.run_dir)
                self.assertEqual(reopened.task_usage()['attempts'], 0)
                self.assertFalse(reopened.external_holds())
                self.assertFalse(reopened.list_transactions())
                self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def _reject_at_launch(self, target):
        from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer

        run = self.peer.run_dir
        args = dict(run_dir=str(run))
        original = SessionLifetime.launch
        issued = []
        injected = []
        def launcher(**kw):
            issued.append(kw['dimension'])
            raise RuntimeError('would have launched')

        server = OmpMcpServer(backend=PyFluentBackend(launcher=launcher), allowed_roots=[self.root])
        self.addCleanup(server.call_tool, 'disconnect')
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))

        def race(lifetime, launcher, **kwargs):
            injected.append(target)
            if target is None:
                self.peer.save_recovery_state(dict(halted=True, halt_reason='license_lost'))
            else:
                target.write_bytes(target.read_bytes() + b'!')
            return original(lifetime, launcher, **kwargs)

        with patch.object(SessionLifetime, 'launch', race):
            result = server.call_tool('connect', args)
        self.assertEqual(injected, [target], result)
        self.assertEqual(issued, [], result)
        self.assertEqual(result['status'], 'error')
        self.assertFalse(RunStore(run).external_holds())
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_preview_and_status_never_materialize_a_workstation(self):
        other = self.root / 'clean-account'
        other.mkdir()
        before = self.peer.task_status()
        with isolated_workstation(other), patch.object(tempfile, 'tempdir', str(other)):
            admit_task(self.peer.run_dir, operation='solve', check_only=True)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
            self.assertEqual(before, self.peer.task_status())
            self.assertEqual(list(other.iterdir()), [])


class Migration(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.old = self.root / 'Temp'
        self.old.mkdir()
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.old)))
        self.enterContext(isolated_workstation(self.root))
        self.new = self.root / '.omp-fluent-workstation'
        self.name = 'omp-fluent-worker-slot-0.meta.json'

    def test_os_account_is_not_selected_by_environment(self):
        # No synthetic locator, no I/O in the account directory. Vary the process
        # environment independently of the test harness and compare discovery only.
        code = ('from omp_platform.store._coordination import _account_home; '
                'import hashlib; print(hashlib.sha256(bytes(_account_home())).hexdigest())')
        locations = []
        for folder in (self.root, self.old):
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
            env.update(dict.fromkeys(('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'XDG_RUNTIME_DIR',
                                      'OMP_FLUENT_CONFIG', 'TEMP', 'TMP', 'TMPDIR'), str(folder)))
            locations.append(subprocess.check_output([os.sys.executable, '-B', '-c', code],
                                                     cwd=folder, env=env, timeout=20))
        self.assertEqual(locations[0], locations[1])
        self.assertFalse(self.new.exists())

    def test_missing_or_broken_occupancy_cannot_offer_other_slots(self):
        self.new.mkdir(mode=0o700)
        with (self.new / 'omp-fluent-worker.lock').open('a+b') as stream:
            self.assertTrue(_coordination.try_lock(stream))
            with self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(max_slots=2):
                self.fail('slot with unknown usage was bypassed')
        path = self.new / self.name
        row = dict(slot_id=0, pid=os.getpid(), reserved_cores=3, reserved_ram_gb=6, detached=True)
        for bad in (row, dict(row, external={})):
            path.write_text(json.dumps(bad))
            with self.subTest(bad=bad), self.assertRaisesRegex(RunStoreError, 'invalid_workstation_reservation'):
                with workstation_slot(max_slots=2):
                    self.fail('damaged detached slot was overwritten')
            self.assertEqual(json.loads(path.read_bytes()), bad)

    def test_legacy_held_lock_without_a_receipt_does_not_imply_free_cores(self):
        with (self.old / 'omp-fluent-worker.lock').open('a+b') as stream:
            self.assertTrue(_coordination.try_lock(stream))
            with self.assertRaisesRegex(RunStoreError, 'legacy_workstation_busy'):
                reserved_workstation_resources()
            self.assertFalse(self.new.exists())
            with self.assertRaisesRegex(RunStoreError, 'legacy_workstation_busy'), workstation_slot(max_slots=3):
                self.fail('unmetered legacy worker')
        pin = self.new / 'inherited.json'
        before = pin.read_bytes()
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(pin.read_bytes(), before)
        with workstation_slot(max_slots=1) as slot:
            self.assertEqual(slot, 0)

    def test_observed_old_orphan_is_not_erased_by_a_temp_change_or_deletion(self):
        from omp_platform.store._external import local_host
        proc = subprocess.Popen([os.sys.executable, '-I', '-S', '-c', 'import sys; sys.stdin.read()'],
                                stdin=subprocess.PIPE)
        try:
            old = self.old / self.name
            identity = dict(pid=proc.pid, process_start=psutil.Process(proc.pid).create_time())
            old.write_text(json.dumps(dict(slot_id=0, pid=os.getpid(), process_start=psutil.Process().create_time(),
                                           reserved_cores=3, reserved_ram_gb=6, detached=True,
                                           external=dict(local_host(), state='unverified', processes=[identity]))))
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3)
            self.assertFalse(self.new.exists(), 'a capacity query must not migrate a legacy slot')
            with self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(max_slots=1):
                self.fail('lost historical unverified hold')
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3, 'must not double bill')
            old.unlink()
            with patch.object(tempfile, 'tempdir', str(self.root)):
                self.assertEqual(reserved_workstation_resources()['reserved_cores'], 3)
                with self.assertRaisesRegex(RunStoreError, 'workstation_busy'), workstation_slot(max_slots=1):
                    self.fail('unverified orphan disappeared')
        finally:
            proc.stdin.close()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(10)
                raise
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        with workstation_slot(max_slots=1) as slot:
            self.assertEqual(slot, 0)

    def test_redirected_account_and_hardlinked_lock_or_metadata_fail_closed(self):
        outside = self.root / 'other'
        outside.mkdir()
        if os.name == 'nt':
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(self.new), str(outside)],
                           check=True, capture_output=True, timeout=10)
            unlink = self.new.rmdir
        else:
            self.new.symlink_to(outside, target_is_directory=True)
            unlink = self.new.unlink
        try:
            with self.assertRaisesRegex(RunStoreError, 'unsafe_workstation'), workstation_slot(max_slots=1):
                self.fail('followed reparse point')
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            unlink()
        self.new.mkdir(mode=0o700)
        sentinel = outside / 'sentinel'
        sentinel.write_bytes(b'protected')
        for name in ('omp-fluent-execution.lock', 'omp-fluent-worker.lock', self.name):
            alias = self.new / name
            alias.unlink(missing_ok=True)
            os.link(sentinel, alias)
            with self.subTest(name=name), self.assertRaisesRegex(RunStoreError, 'unsafe_workstation'):
                with workstation_slot(max_slots=1):
                    self.fail('accepted an aliased lock or metadata')
            self.assertEqual(sentinel.read_bytes(), b'protected')
            alias.unlink()
