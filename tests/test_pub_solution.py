"""Offline consumer checks. All trusted facts are created by the real freezer and RunStore."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from omp_platform.post.assessment import assess_run
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.project.artifact_view import ArtifactView
from omp_platform.store import RunStore, RunStoreError, sha256_file
from tests._assessment_run import freeze, solve, final_files, legacy_solution, queue, stage_solution


class SolutionProvenance(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_pub11_swapped_fields_cannot_be_rebound_by_changing_registered_hashes(self):
        store = solve(self.root / 'first')
        second = solve(self.root / 'second', outlet=.9)
        tx = store.list_transactions()[-1]
        case, data, receipt = (store.run_dir / 'solve/final' / name for name in
                               ('final.cas.h5', 'final.dat.h5', 'reload-receipt.json'))
        # Damage both the historic hash binding and the current artifact rows.
        data.write_bytes((second.run_dir / 'solve/final/final.dat.h5').read_bytes())
        content = json.loads(receipt.read_bytes())
        content['dat_sha256'] = sha256_file(data)
        receipt.write_text(json.dumps(content))
        readback = json.loads(tx['readback_json'])
        with store._connect(write=True) as db:
            for path, role in ((case, 'final_case'), (data, 'final_data'), (receipt, 'reload_receipt')):
                readback['final_artifacts'][role] = sha256_file(path)
                db.execute('UPDATE artifacts SET sha256=?,size_bytes=? WHERE role=?',
                           (sha256_file(path), path.stat().st_size, role))
            db.execute('UPDATE transactions SET readback_json=? WHERE tx_id=?', (json.dumps(readback), tx['tx_id']))
        with self.assertRaisesRegex(ValueError, 'publication_binding_invalid'):
            verified_solution(RunStore(store.run_dir), verify_fields=True)
        self.assertFalse(ArtifactView(store.run_dir).inspect(verify_hashes=True)['final_integrity']['controlled'])

    def test_pub12_foreign_reload_receipt_is_rejected_before_terminal_commit(self):
        source = solve(self.root / 'from')
        store = freeze(self.root / 'to')
        queue(store)
        store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = store.begin_transaction(layer='solve', worker='W', preview_sha256='P', idempotency_key='J',
                                        request={'patch': {'solve_spec': True}})
        readback = final_files(store)
        path = stage_solution(store, tx['tx_id']) / 'reload-receipt.json'
        receipt = json.loads(path.read_bytes())
        receipt['publication_origin'] = {'run_id': source.get_run_meta()['run_id'],
                                         'tx_id': source.list_transactions()[-1]['tx_id'],
                                         'snapshot_sha256': source.get_kv('spec_snapshot_sha256')}
        path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(RunStoreError, 'solution_origin'):
            store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=readback)
        reopened = RunStore(store.run_dir)
        self.assertFalse(reopened.has_committed_solution())
        self.assertTrue(reopened.has_unresolved_transactions())
        self.assertEqual(reopened.list_artifacts(), [])

    def test_pub12_missing_stage_does_not_adopt_a_matching_preexisting_legacy_triad(self):
        from omp_platform.store._publication import solution_stage
        for backend in ('pyfluent-24.2.0', 'offline'):
            with self.subTest(backend=backend):
                store = freeze(self.root / backend)
                queue(store)
                store.transition_solve_job('J', 'claim', worker='W')
                tx, _ = store.begin_transaction(layer='solve', worker='W', preview_sha256='P', idempotency_key='J',
                                                request=dict(backend=backend, patch={'solve_spec': True}))
                candidate = solution_stage(store, tx['tx_id'])
                candidate.mkdir(parents=True)
                raw = final_files(store)
                for f in (store.run_dir / 'solve/final').iterdir():
                    (candidate / f.name).write_bytes(f.read_bytes())
                candidate.rename(candidate.with_name('withdrawn'))
                with self.assertRaisesRegex(RunStoreError, 'missing_transaction_solution_stage'):
                    store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=raw)
                self.assertTrue(RunStore(store.run_dir).has_unresolved_transactions())
                self.assertFalse(store.has_committed_solution())
                self.assertFalse(store.list_artifacts())
                self.assertFalse(ArtifactView(store.run_dir).verify_final_integrity()['controlled'])

    def test_pub12_lost_origin_in_private_directory_is_not_an_older_policy(self):
        from omp_platform.store._publication import solution_stage
        store = freeze(self.root)
        queue(store)
        store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = store.begin_transaction(layer='solve', worker='W', preview_sha256='P', idempotency_key='J',
                                        request={'patch': {'solve_spec': True}})
        raw = final_files(store)
        stage = solution_stage(store, tx['tx_id'])
        stage.parent.mkdir(parents=True)
        (store.run_dir / 'solve/final').rename(stage)
        with self.assertRaisesRegex(RunStoreError, 'solution_origin_mismatch'):
            store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=raw)
        self.assertFalse(store.list_artifacts())
    def test_pub13_same_size_content_change_is_not_a_commit_rollback(self):
        store = solve(self.root)
        before = ArtifactView(store.run_dir).inspect(verify_hashes=True)
        self.assertTrue(before['final_integrity']['controlled'])
        path = store.run_dir / 'solve/final/final.cas.h5'
        original = path.read_bytes()
        path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        view = ArtifactView(store.run_dir)
        self.assertEqual(view.inspect()['final_integrity']['reason'], 'hashes_unchecked')
        observed = view.inspect(verify_hashes=True)
        self.assertEqual(observed['final_integrity']['verdict'], 'FAIL')
        self.assertFalse(observed['final_integrity']['controlled'])
        self.assertEqual(observed['assessment']['transaction_integrity']['state'], 'committed')

    def test_pub34_missing_publication_anchor_cannot_downgrade_to_legacy(self):
        store = solve(self.root)
        with store._connect(write=True) as db:
            db.execute("DELETE FROM run_kv WHERE key GLOB 'artifact_group:solution:*'")
        with self.assertRaisesRegex(ValueError, 'publication_binding_invalid'):
            verified_solution(RunStore(store.run_dir), verify_fields=True)
        self.assertNotEqual(assess_run(store, depth='full')['evidence']['state'], 'complete')
        with store._connect(write=True) as db:
            db.execute("DELETE FROM events WHERE phase='publication'")
        with self.assertRaisesRegex(ValueError, 'publication_binding_invalid'):
            verified_solution(RunStore(store.run_dir), verify_fields=True)

    def test_pub14_no_execution_owner_cannot_publish_raw_solver_files(self):
        store = freeze(self.root)
        tx, _ = store.begin_transaction(layer='solve', preview_sha256='P', idempotency_key='unauthorized',
                                        request={'patch': {'solve_spec': True}})
        values = final_files(store)
        stage_solution(store, tx['tx_id'])
        with self.assertRaisesRegex(RunStoreError, 'owner_unverified'):
            store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=values)
        self.assertFalse(store.list_artifacts())
        self.assertFalse(store.has_committed_solution())

    def test_pub15_lookalike_snapshot_setup_segment_and_reconciliation_are_not_finals(self):
        for label, patch in (('segment', {'solve_segment': True}), ('manual', {'save_reload': True}),
                             ('regional', {'regional_setup': True}), ('attested', {'solve_spec': True})):
            with self.subTest(label=label):
                store = freeze(self.root / label)
                raw = final_files(store)
                for path in (store.run_dir / 'solve/final').iterdir():
                    role = {'.cas.h5': 'final_case', '.dat.h5': 'final_data'}.get(path.name[5:], 'reload_receipt')
                    store.register_artifact(path=path, role=role, producer='cfd_transaction')
                tx, _ = store.begin_transaction(layer='solve', idempotency_key=label, preview_sha256='P',
                                                request=dict(patch=patch))
                if label == 'attested':
                    store.recover_transaction(tx_id=tx['tx_id'], resolution='reconciled', operator='fixture')
                else:
                    store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=raw)
                summary = ArtifactView(store.run_dir).verify_final_integrity()
                self.assertEqual(summary['verdict'], 'EVIDENCE-COMPLETE')  # This scope means bytes only.
                self.assertFalse(summary['controlled'])
                self.assertFalse(store.has_committed_solution())
                with self.assertRaises(ValueError):
                    verified_solution(store, verify_fields=True)

    def test_pub16_report_failure_preserves_native_staged_solution_and_blocks_recompute(self):
        from omp_platform.post.report import build_offline_report
        from omp_platform.store._publication import solution_origin, solution_stage
        store = freeze(self.root)
        queue(store)
        store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = store.begin_transaction(layer='solve', worker='W', preview_sha256='P', idempotency_key='J',
                                        request={'patch': {'solve_spec': True}})
        values = final_files(store)
        stage = solution_stage(store, tx['tx_id'])
        stage.parent.mkdir(parents=True)
        (store.run_dir / 'solve/final').rename(stage)
        path = stage / 'reload-receipt.json'
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), publication_origin=solution_origin(store, tx['tx_id']))))
        store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=values)
        store.transition_solve_job('J', 'completed', worker='W', detail=tx['tx_id'])
        with store._connect(write=True) as db:
            db.execute("""CREATE TRIGGER abort_report BEFORE INSERT ON artifacts WHEN NEW.role='report'
                          BEGIN SELECT RAISE(ABORT, 'report failed'); END""")
        with self.assertRaisesRegex(RunStoreError, 'report_registration_failed'):
            build_offline_report(store.run_dir)
        reopened = RunStore(store.run_dir)
        snapshot = ArtifactView(store.run_dir).inspect(verify_hashes=True)
        self.assertTrue(snapshot['final_integrity']['controlled'])
        self.assertEqual(snapshot['assessment']['numerical']['state'], 'accepted')
        self.assertNotEqual(snapshot['assessment']['delivery']['state'], 'complete')
        with self.assertRaisesRegex(RunStoreError, 'already_committed'):
            reopened.begin_transaction(layer='solve', idempotency_key='other', preview_sha256='P',
                                       request={'patch': {'solve_spec': True}})
        with reopened._connect(write=True) as db:
            db.execute('DROP TRIGGER abort_report')
        build_offline_report(reopened.run_dir)
        self.assertEqual(assess_run(reopened, depth='full')['delivery']['state'], 'complete')
        self.assertEqual(len(reopened.list_transactions()), 1)

    def test_pub34_bound_legacy_final_and_unattributed_files_have_distinct_uses(self):
        store = freeze(self.root / 'bound')
        raw = final_files(store)
        for name, role in [('final.cas.h5', 'final_case'), ('final.dat.h5', 'final_data'),
                           ('reload-receipt.json', 'reload_receipt')]:
            store.register_artifact(path=store.run_dir / 'solve/final' / name, role=role, producer='cfd_transaction')
        tx, _ = store.begin_transaction(layer='solve', idempotency_key='past', preview_sha256='P',
                                        request={'patch': {'solve_spec': True}})
        legacy_solution(store, tx['tx_id'], raw)
        bound = ArtifactView(store.run_dir).verify_final_integrity()
        self.assertEqual(bound['provenance'], 'legacy_bound')
        self.assertTrue(bound['controlled'])
        self.assertTrue(verified_solution(store, verify_fields=True)[1]['fields_rehashed'])
        self.assertEqual(assess_run(store, depth='full')['numerical']['state'], 'accepted')
        orphan = RunStore(self.root / 'orphan')
        orphan.init_run(decision='retained historical file')
        target = orphan.run_dir / 'solve/final/final.cas.h5'
        target.write_bytes(b'bytes')
        orphan.register_artifact(path=target, role='final_case', producer='cfd_transaction')
        weak = ArtifactView(orphan.run_dir).verify_final_integrity()
        self.assertEqual(weak['provenance'], 'registration_only')
        self.assertFalse(weak['controlled'])
        target.write_bytes(b'other')
        self.assertEqual(ArtifactView(orphan.run_dir).verify_final_integrity()['provenance'], 'invalid')

    def test_pub12_replacing_claim_identity_invalidates_current_origin_not_the_commit(self):
        store = solve(self.root)
        tx, = store.list_transactions()
        with store._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.generation',22) WHERE key=?",
                       ('task_tx:' + tx['tx_id'],))
        result = ArtifactView(store.run_dir).inspect(verify_hashes=True)
        self.assertEqual(result['assessment']['transaction_integrity']['state'], 'committed')
        self.assertFalse(result['final_integrity']['controlled'])
        self.assertEqual(result['assessment']['evidence']['state'], 'invalid')
