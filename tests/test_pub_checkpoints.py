"""Checkpoint lifecycle against temporary Run ledgers, not a solver or user project."""
import json
import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py

from omp_platform.jobs.supervision import SolveGuard
from omp_platform.post.assessment import assess_run
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.project import init_project, init_project_run, prepare_continuation_run, ProjectError, register_input_file
from omp_platform.project.cleanup import cleanup_run, CleanupError
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.store._coordination import execution_fence
from omp_platform.tx.segments import SegmentJournal
from tests._assessment_run import final_files, freeze, queue


class CheckpointWriter:
    """Only the solver file/RPC boundary is synthetic."""
    def __init__(self, root, *, include_ports=False):
        self.folder = root / 'solve/checkpoints'
        self.iteration = None
        self.include_ports = include_ports

    def source_checkpoint(self, tx_id, *, check):
        check()
        return 'empty-owned:' + tx_id

    def readback(self, fields):
        return dict(solution_available=True)

    def checkpoint(self, label):
        case, data, meta = (self.folder / (label + ext) for ext in ('.cas.h5', '.dat.h5', '.ckpt.json'))
        with h5py.File(case, 'w') as f:
            f['meshes/1/id'] = [label.encode()]
            if self.include_ports:
                f['meshes/1'].attrs['faceCount'] = 2
                zones = f.create_group('meshes/1/faces/zoneTopology')
                zones['name'] = [b'cold-inlet;outlet']
                zones['minId'] = zones['maxId'] = [1, 2]
                zones['c1'] = [0, 0]
        with h5py.File(data, 'w') as f:
            f['results/1/phase-1/cells/SV_P/1'] = [0.]
            if self.include_ports:
                flux = f.create_dataset('results/1/phase-1/faces/SV_FLUX/1', data=[-1., 1.])
                flux.attrs.update(minId=1, maxId=2)
            f['settings/Case File'] = [case.name.encode()]
            f['settings/Data Variables'] = [
                f'({self.iteration} (unsteady? . #f) (data-file . "{data.name}"))'.encode()]
        ref = 'pyfluent-ckpt-' + label
        meta.write_text(json.dumps(dict(schema_version=1, checkpoint_ref=ref, shadow_state={},
                                       cas_name=case.name, dat_name=data.name, cas_sha256=sha256_file(case),
                                       dat_sha256=sha256_file(data))))
        return ref


def segmented(root, *, complete=True, store=None, restartable=False):
    if store is None:
        store = freeze(root)
    queue(store)
    store.transition_solve_job('J', 'claim', worker='W')
    writer = CheckpointWriter(store.run_dir, include_ports=restartable)
    guard = SolveGuard(store, 'W', store.get_active_grant(), {}, '')
    preview = dict(preview_sha256='P', context={}, snapshot_sha256=store.get_kv('spec_snapshot_sha256'),
                   backend='offline', patch={'solve_spec': True}, compiled_ops=[], boundary_areas={}, expected_readback={})
    journal = SegmentJournal(guard, writer, preview, 'J')
    final = final_files(store, restartable=restartable)
    receipt = store.run_dir / 'solve/final/reload-receipt.json'
    payload = json.loads(receipt.read_bytes())
    rows = payload['stages'][0]['batches']
    labels = []
    for batch in ([], rows[:1], rows[1:2], rows[2:]):
        journal.begin({'iterate_stage': 0} if batch else 'setup')
        for item in batch:
            item['tx_id'] = journal.tx_id
        writer.iteration = batch[-1]['last']['iter'] if batch else None
        journal.commit(dict(stage=0, methods={}, stages=[], batches=batch, last_iteration=writer.iteration))
        labels.append(journal.before.removeprefix('pyfluent-ckpt-'))
    if complete:
        receipt.write_text(json.dumps(payload))
        journal.begin('save_verify', final=True)
        from tests._assessment_run import stage_solution
        stage_solution(store, journal.tx_id)
        store.finalize_transaction(tx_id=journal.tx_id, status='committed', checkpoint_ref=journal.before, readback=final)
        store.transition_solve_job('J', 'completed', worker='W', detail=journal.tx_id)
    return store, labels


def _leave_resumable(root, sender):
    tempfile.tempdir = str(root)
    store, _ = segmented(root, complete=False)
    sender.send(store.run_dir)
    sender.close()


def _fork_at_fence(root, run, rel, pipe):
    tempfile.tempdir = str(root)

    def enter():
        pipe.send('verified')
        if not pipe.poll(15) or pipe.recv() != 'enroll':
            raise RuntimeError('missing cleanup result')
        return execution_fence()

    try:
        with patch('omp_platform.project.manager.execution_fence', enter):
            init_project_run(run.parent.parent, decision='stale branch', run_id='stale',
                             from_parent=run.name, parent_checkpoint_rel=rel)
    except ProjectError as exc:
        pipe.send(exc.code)
    else:
        pipe.send('created')
    finally:
        pipe.close()


def _die_during_unlink(root, run, count):
    tempfile.tempdir = str(root)
    original = Path.unlink

    def unlink(path, *args, **kwargs):
        nonlocal count
        original(path, *args, **kwargs)
        if path.parent == run / 'solve/checkpoints':
            count -= 1
            if not count:
                os._exit(77)

    with patch.object(Path, 'unlink', unlink):
        cleanup_run(run, dry_run=False)


class Checkpoints(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(tempfile, 'tempdir', temp.name))

    def test_pub24_cleanup_retains_solution_and_unrelated_evaluation(self):
        store, (setup, old, mid, latest) = segmented(self.root)
        folder = store.run_dir / 'solve/checkpoints'
        for path in folder.glob(old + '.*'):
            os.utime(path, (2_000_000_000, 2_000_000_000))
        before = verified_solution(store, verify_fields=True)
        before_eval = assess_run(store, scope='solve', depth='full')
        self.assertEqual(before_eval['evidence']['state'], 'complete', before_eval)
        plan = cleanup_run(store.run_dir, keep_latest_checkpoints=2)
        self.assertEqual(set(plan['planned_delete']), {p.relative_to(store.run_dir).as_posix()
                                                       for p in folder.glob(old + '.*')})
        result = cleanup_run(store.run_dir, keep_latest_checkpoints=2, dry_run=False)
        self.assertEqual(result['deleted'], plan['planned_delete'])
        self.assertFalse(list(folder.glob(old + '.*')))
        for label in (setup, mid, latest):
            self.assertEqual(len(list(folder.glob(label + '.*'))), 3)
        reopened = RunStore(store.run_dir)
        self.assertEqual(verified_solution(reopened, verify_fields=True), before)
        after_eval = assess_run(reopened, scope='solve', depth='full')
        for key in ('execution', 'transaction_integrity', 'numerical', 'evidence'):
            self.assertEqual(before_eval[key], after_eval[key])
        with self.assertRaises(RunStoreError):
            reopened.save_recovery_state(dict(best_checkpoint_ref='pyfluent-ckpt-' + old))

    def test_pub23_interrupted_deletion_reopens_and_finishes_exact_group(self):
        store, (_, old, mid, _) = segmented(self.root)
        folder = store.run_dir / 'solve/checkpoints'
        original = Path.unlink
        removed = []

        def crash(path, *args, **kwargs):
            if path.parent == folder:
                if removed:
                    raise PermissionError('simulated lock')
                removed.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, 'unlink', crash), self.assertRaises(PermissionError):
            cleanup_run(store.run_dir, dry_run=False, keep_latest_checkpoints=2)
        self.assertEqual(len(removed), 1)
        reopened = RunStore(store.run_dir)
        pending = cleanup_run(reopened.run_dir, keep_latest_checkpoints=2)
        self.assertEqual(pending['interrupted_cleanup'], ['pyfluent-ckpt-' + old])
        self.assertEqual(len(pending['planned_delete']), 2)
        self.assertEqual(len(list(folder.glob(old + '.*'))), 2)
        with self.assertRaises(RunStoreError):
            reopened.save_recovery_state(dict(best_checkpoint_ref='pyfluent-ckpt-' + old))
        data = folder / (old + '.dat.h5')
        with self.assertRaises(RunStoreError):
            reopened.register_artifact(path=data, role='measurement', producer='late')
        original_data = data.read_bytes()
        data.write_bytes(b'unrelated')
        with self.assertRaises(CleanupError):
            cleanup_run(reopened.run_dir, dry_run=False, keep_latest_checkpoints=2)
        self.assertEqual(data.read_bytes(), b'unrelated')
        data.write_bytes(original_data)
        cleanup_run(reopened.run_dir, dry_run=False, keep_latest_checkpoints=2)
        self.assertFalse(list(folder.glob(old + '.*')))
        self.assertEqual(len(list(folder.glob(mid + '.*'))), 3)
        self.assertFalse(cleanup_run(reopened.run_dir, keep_latest_checkpoints=2)['interrupted_cleanup'])
        self.assertTrue(verified_solution(reopened, verify_fields=True)[0]['reloaded'])

    def test_pub23_process_dies_before_sql_completion(self):
        store, (_, old, mid, latest) = segmented(self.root)
        folder = store.run_dir / 'solve/checkpoints'
        for label, count in ((old, 1), (mid, 3)):
            with self.subTest(count=count):
                worker = multiprocessing.get_context('spawn').Process(target=_die_during_unlink,
                                                                       args=(self.root, store.run_dir, count))
                worker.start()
                try:
                    worker.join(15)
                    self.assertEqual(worker.exitcode, 77)
                finally:
                    if worker.is_alive():
                        worker.kill()
                        worker.join()
                    worker.close()
                reopened = RunStore(store.run_dir)
                self.assertEqual(len(list(folder.glob(label + '.*'))), 3 - count)
                keep = 2 if label == old else 1
                plan = cleanup_run(store.run_dir, keep_latest_checkpoints=keep)
                self.assertEqual(plan['interrupted_cleanup'], ['pyfluent-ckpt-' + label])
                self.assertEqual(len(plan['planned_delete']), 3 - count)
                cleanup_run(store.run_dir, dry_run=False, keep_latest_checkpoints=keep)
                self.assertFalse(list(folder.glob(label + '.*')))
                self.assertFalse(cleanup_run(store.run_dir)['interrupted_cleanup'])
                self.assertTrue(verified_solution(reopened, verify_fields=True)[0]['reloaded'])
                self.assertEqual(len(list(folder.glob(latest + '.*'))), 3)

    def test_pub20_stopped_task_is_not_cleanup_authority(self):
        store, _ = segmented(self.root)
        store.revoke_active_grant(reason='stop task', stop_scope='task')
        with self.assertRaisesRegex(CleanupError, 'task_stopped'):
            cleanup_run(store.run_dir, dry_run=False)
        self.assertEqual(len(list((store.run_dir / 'solve/checkpoints').iterdir())), 12)

    def test_pub20_resumable_worker_rechecks_pair_before_restore(self):
        context = multiprocessing.get_context('spawn')
        receiver, sender = context.Pipe(duplex=False)
        self.addCleanup(receiver.close)
        worker = context.Process(target=_leave_resumable, args=(self.root, sender))
        worker.start()
        sender.close()
        try:
            worker.join(15)
            self.assertEqual(worker.exitcode, 0)
            store = RunStore(receiver.recv())
        finally:
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()
        job = store.transition_solve_job('J', 'reconcile')
        self.assertEqual(job['state'], 'resumable')
        with self.assertRaisesRegex(CleanupError, 'recovery'):
            cleanup_run(store.run_dir, dry_run=False)
        store.transition_solve_job('J', 'resume')
        store.transition_solve_job('J', 'claim', worker='W2')
        preview = dict(preview_sha256='P', snapshot_sha256=store.get_kv('spec_snapshot_sha256'))
        guard = SolveGuard(store, 'W2', store.get_active_grant(), {}, '')
        journal = SegmentJournal(guard, None, preview, 'J')
        self.assertEqual(journal.resume['resume_ref'], job['checkpoint'])
        data = store.run_dir / 'solve/checkpoints' / (job['last_committed_tx'] + '-end.dat.h5')
        data.write_bytes(b'X' * data.stat().st_size)
        with self.assertRaisesRegex(ValueError, 'checkpoint_pair_changed'):
            SegmentJournal(guard, None, preview, 'J')

    def test_pub20_pair_changes_before_segment_commit(self):
        store = freeze(self.root)
        queue(store)
        store.transition_solve_job('J', 'claim', worker='W')
        writer = CheckpointWriter(store.run_dir)
        guard = SolveGuard(store, 'W', store.get_active_grant(), {}, '')
        preview = dict(preview_sha256='P', context={}, snapshot_sha256=store.get_kv('spec_snapshot_sha256'))
        journal = SegmentJournal(guard, writer, preview, 'J')
        journal.begin('setup')

        def replace_data():
            (writer.folder / (journal.tx_id + '-end.dat.h5')).write_bytes(b'changed')

        with self.assertRaises(ValueError):
            journal.commit(dict(stage=0, methods={}, stages=[], batches=[], last_iteration=None), verify_end=replace_data)
        self.assertTrue(store.has_unresolved_transactions())
        self.assertNotIn('checkpoint', store.get_kv('solve_job'))

    def test_pub20_corrupt_owner_cannot_authorize_cleanup(self):
        store, (_, old, _, _) = segmented(self.root)
        with store._connect(write=True) as conn:
            conn.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.generation',99) WHERE key=?",
                         ('task_tx:' + old.removesuffix('-end'),))
        with self.assertRaises(CleanupError):
            cleanup_run(store.run_dir, dry_run=False)
        self.assertEqual(len(list((store.run_dir / 'solve/checkpoints').glob(old + '.*'))), 3)

    def test_pub20_active_unresolved_and_unverified_exit(self):
        store, labels = segmented(self.root, complete=False)
        with self.assertRaisesRegex(CleanupError, 'recovery'):
            cleanup_run(store.run_dir, dry_run=False)
        tx, _ = store.begin_transaction(layer='solve', request={'segment': 4}, idempotency_key='J:part:4',
                                        preview_sha256='P', worker='W')
        with self.assertRaisesRegex(CleanupError, 'pending'):
            cleanup_run(store.run_dir, dry_run=False)
        store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted',
                                   checkpoint_ref='pyfluent-ckpt-' + labels[-1])
        with self.assertRaisesRegex(CleanupError, 'unknown-interrupted'):
            cleanup_run(store.run_dir, dry_run=False)
        self.assertEqual(len(list((store.run_dir / 'solve/checkpoints').iterdir())), 12)
        finished, _ = segmented(self.root / 'other')
        meter = finished.reserve_execution('connection', 1, None).start()
        meter.finish('failed', verified_end=False)
        self.assertTrue(finished.external_holds())
        with self.assertRaisesRegex(CleanupError, 'external_exit_unverified'):
            cleanup_run(finished.run_dir, dry_run=False)
        self.assertEqual(len(list((finished.run_dir / 'solve/checkpoints').iterdir())), 12)

    def test_pub21_explicit_child_and_unpublished_member(self):
        store, (_, old, mid, _) = segmented(self.root)
        project = store.run_dir.parent.parent
        folder = store.run_dir / 'solve/checkpoints'
        rel = f'solve/checkpoints/{old}.dat.h5'
        unknown = folder / 'unpublished.dat.h5'
        unknown.write_bytes(b'unowned')
        with self.assertRaises(ProjectError):
            init_project_run(project, decision='invalid', run_id='bad', from_parent='trial',
                             parent_checkpoint_rel='solve/checkpoints/unpublished.dat.h5')
        args = dict(decision='branch', run_id='child', from_parent='trial', parent_checkpoint_rel=rel)
        with patch('omp_platform.project.manager.publish_member', side_effect=RuntimeError('crash')):
            with self.assertRaisesRegex(RuntimeError, 'crash'):
                init_project_run(project, **args)
        with self.assertRaisesRegex(CleanupError, 'unpublished'):
            cleanup_run(store.run_dir, dry_run=False)
        child = RunStore(init_project_run(project, **args)['run_dir'])
        plan = cleanup_run(store.run_dir)
        self.assertEqual(plan['reasons'][rel], 'derived_run')
        self.assertEqual(set(plan['planned_delete']), {p.relative_to(store.run_dir).as_posix()
                                                       for p in folder.glob(mid + '.*')})
        child.db_path.rename(child.db_path.with_suffix('.unreadable'))
        with self.assertRaises(CleanupError):
            cleanup_run(store.run_dir, dry_run=False)
        self.assertTrue((store.run_dir / rel).exists())

    def test_pub21_study_measurement_window_outlives_the_retained_tail(self):
        from omp_platform.studies.study import create
        project = freeze(self.root).run_dir.parent.parent
        study = create(project, dict(name='study', schema_version=1, max_core_seconds=100000, iteration_window=2,
                       variables={'speed': dict(role='inlet', field='velocity_m_s', minimum=.1, maximum=1.)},
                       objectives={'flow': dict(metric='mass_flow', role='outlet', weighting='mass',
                                                iteration_abs_tol=.01, gci_limit_pct=1.)},
                       points=[dict(name='low', scale=1., values={'speed': .2}),
                               dict(name='high', scale=1., values={'speed': .8})]))
        low = RunStore(project / 'runs' / study['points']['low'])
        store, (_, old, measured, latest) = segmented(self.root, store=low)
        result = cleanup_run(store.run_dir, dry_run=False, keep_latest_checkpoints=1)
        self.assertEqual(len(result['deleted']), 3)
        self.assertTrue(all(old in rel for rel in result['deleted']))
        for label in measured, latest:
            self.assertEqual(result['reasons'][f'solve/checkpoints/{label}.dat.h5'], 'study_measurement')
            self.assertEqual(len(list((store.run_dir / 'solve/checkpoints').glob(label + '.*'))), 3)

    def test_pub21_cross_project_continuation_and_restart_inputs(self):
        store, (_, old, mid, _) = segmented(self.root)
        cont = prepare_continuation_run(store.run_dir, extra_iterations=12, out_project_dir=self.root / 'continuation')
        parent = RunStore(cont['run_dir']).task_identity()
        self.assertEqual(parent['parent_dir'], str(store.run_dir))
        raw = json.loads((Path(cont['continuation_project_dir']) / 'project.json').read_bytes())
        project = Path(init_project(self.root, 'derived')['project_dir'])
        raw['project_slug'] = project.name
        for ext, prefix in (('.cas.h5', ''), ('.dat.h5', 'data_')):
            entry = register_input_file(project, store.run_dir / 'solve/checkpoints' / (old + ext), category='geometry')
            for key in ('rel_path', 'sha256'):
                raw['source'][prefix + key] = entry[key]
        (project / 'project.json').write_text(json.dumps(raw))
        init_project_run(project, run_id='cross', decision='restart', task_parent=store.run_dir,
                         relationship='workflow_restart')
        foreign = self.root / 'unrelated/runs/test/.evidence/state.db'
        foreign.parent.mkdir(parents=True)
        foreign.write_bytes(b'unreadable and unrelated')
        result = cleanup_run(store.run_dir, dry_run=False)
        self.assertEqual(len(result['deleted']), 3)
        self.assertTrue(all(mid in p for p in result['deleted']))
        self.assertEqual(result['reasons'][f'solve/checkpoints/{old}.cas.h5'], 'derived_run')

    def test_pub22_new_child_between_verification_and_unlink(self):
        store, (_, old, _, _) = segmented(self.root)
        rel = f'solve/checkpoints/{old}.dat.h5'

        def enter():
            init_project_run(store.run_dir.parent.parent, decision='new dependency', run_id='child',
                             from_parent='trial', parent_checkpoint_rel=rel)
            return execution_fence()

        with patch('omp_platform.project.cleanup.execution_fence', enter), self.assertRaises(CleanupError):
            cleanup_run(store.run_dir, dry_run=False)
        self.assertTrue((store.run_dir / rel).is_file())
        self.assertEqual(cleanup_run(store.run_dir)['reasons'][rel], 'derived_run')

    def test_pub22_cleanup_wins_before_child_enrollment(self):
        store, (_, old, _, _) = segmented(self.root)
        rel = f'solve/checkpoints/{old}.dat.h5'

        context = multiprocessing.get_context('spawn')
        pipe, remote = context.Pipe()
        self.addCleanup(pipe.close)
        worker = context.Process(target=_fork_at_fence, args=(self.root, store.run_dir, rel, remote))
        worker.start()
        remote.close()
        try:
            self.assertTrue(pipe.poll(15))
            self.assertEqual(pipe.recv(), 'verified')
            cleanup_run(store.run_dir, dry_run=False)
            pipe.send('enroll')
            self.assertTrue(pipe.poll(15))
            self.assertEqual(pipe.recv(), 'parent_checkpoint_mismatch')
            worker.join(15)
            self.assertEqual(worker.exitcode, 0)
        finally:
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()
        self.assertFalse((store.run_dir / rel).exists())
        self.assertFalse((store.run_dir.parent / 'stale').exists())

    def test_pub28_index_failure_does_not_repeat_a_published_birth(self):
        parent = freeze(self.root)
        project = parent.run_dir.parent.parent
        with patch('omp_platform.project.manager.rebuild_runs_index', side_effect=PermissionError('index locked')):
            result = init_project_run(project, run_id='child', decision='refreeze')
        self.assertEqual(result['status'], 'ok')
        self.assertIn('index locked', result['index_error'])
        child = RunStore(result['run_dir'])
        self.assertEqual(child.task_identity()['task_id'], parent.task_identity()['task_id'])
        with self.assertRaises(ProjectError):
            init_project_run(project, run_id='child', decision='refreeze')
        self.assertEqual(child.get_run_meta()['decision'], 'refreeze')

    def test_pub20_unattributed_files_are_never_scratch(self):
        store = RunStore(self.root / 'legacy')
        store.init_run(decision='legacy')
        final = store.run_dir / 'solve/final/final.dat.h5'
        final.write_bytes(b'legacy')
        store.register_artifact(path=final, role='final_data', producer='legacy')
        paths = [store.run_dir / 'solve/checkpoints' / ('old.' + ext)
                 for ext in ('cas.h5', 'dat.h5', 'ckpt.json', 'trn')]
        for path in paths:
            path.write_bytes(b'unknown')
        preview = cleanup_run(store.run_dir)
        self.assertFalse(preview['planned_delete'])
        applied = cleanup_run(store.run_dir, dry_run=False)
        self.assertFalse(applied['deleted'])
        self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual(set(applied['reasons'].values()), {'unattributed'})
