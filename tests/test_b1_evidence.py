"""Offline tests for official solve artifacts, reconciliation and replay."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.post.report import build_offline_report
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.project import ProjectError, init_project_run, prepare_continuation_run
from omp_platform.store import RunStore, RunStoreError, ingest_external_run, sha256_file
from omp_platform.verdicts import Verdict
from omp_platform.post.solve_evidence import terminal_observation
from tests._demo_fixtures import prepare_synthetic_project


class SolutionBinding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        project = prepare_synthetic_project(self.root, '04-species-transport')
        self.store = RunStore(init_project_run(project, decision='evidence isolation')['run_dir'])
        self.run = self.store.run_dir
        self.case, self.data, self.receipt = (self.run / 'solve/final' / name for name in (
            'final.cas.h5', 'final.dat.h5', 'reload-receipt.json'))
        self.case.write_bytes(b'saved case')
        self.data.write_bytes(b'saved fields')
        self.receipt.write_text(json.dumps(dict(cas_sha256=sha256_file(self.case), dat_sha256=sha256_file(self.data),
                                                finite_ok=True, reloaded=True, final_verified=True,
                                                setup_verified=True, stages=[{}], fluxes={})))
        self.readback = dict(source_sha256=self.store.verify_spec_snapshot_integrity()['spec']['source']['sha256'],
                             final_verified=True, stages_verified=1)

    def begin(self, *, legacy=False):
        grant = self.store.get_active_grant()
        self.store.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256='P')
        self.store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = self.store.begin_transaction(layer='solve', worker='W', preview_sha256='P', idempotency_key='J',
                                             request={'patch': {'solve_spec': True}})
        if not legacy:
            from tests._assessment_run import stage_solution
            self.candidate = stage_solution(self.store, tx['tx_id'])
        return tx['tx_id']

    def commit(self, *, legacy=False):
        tx = self.begin(legacy=legacy)
        if legacy:
            from tests._assessment_run import legacy_solution
            legacy_solution(self.store, tx, self.readback)
        else:
            self.store.finalize_transaction(tx_id=tx, status='committed', readback=self.readback)
        self.store.transition_solve_job('J', 'completed', worker='W', detail=tx)
        # Simulate historical recorded passes: no new approval may use this incomplete fixture.
        with self.assertRaisesRegex(RunStoreError, 'insufficient_evidence'):
            self.store.set_gate(gate_id='solve_integrity', verdict=Verdict.EVIDENCE_COMPLETE, reason='baseline')
        with self.store._connect(write=True) as db:
            db.execute("UPDATE gates SET verdict='EVIDENCE-COMPLETE', reason='baseline'")

    def legacy(self):
        for path, role in ((self.case, 'final_case'), (self.data, 'final_data'), (self.receipt, 'reload_receipt')):
            self.store.register_artifact(path=path, role=role, producer='cfd_transaction')
        self.commit(legacy=True)
        self.assertEqual(verified_solution(self.store, verify_fields=True)[0]['cas_sha256'], sha256_file(self.case))

    def test_ingest_never_copies_over_a_controlled_solution_or_spoofs_its_producer(self):
        self.legacy()
        before = self.store.list_artifacts()
        external = self.root / 'other.cas.h5'
        external.write_bytes(b'untrusted')
        with self.assertRaisesRegex(RunStoreError, 'controlled'):
            ingest_external_run(self.run, cas_path=external)
        self.assertEqual(self.case.read_bytes(), b'saved case')
        self.assertEqual(before, self.store.list_artifacts())
        with self.assertRaisesRegex(RunStoreError, 'reserved_producer'):
            ingest_external_run(self.root / 'import', cas_path=external, producer='cfd_transaction')
        imported = ingest_external_run(self.root / 'import', cas_path=external)
        self.assertTrue(imported['ok'])
        self.assertEqual(imported['origin'], 'external')
        external_store = RunStore(imported['run_dir'])
        for gate in external_store.list_gates():
            external_store.set_gate(gate_id=gate['gate_id'], verdict=Verdict.EVIDENCE_COMPLETE, reason='old gate')
        self.assertEqual(build_offline_report(external_store.run_dir)['overall_verdict'], 'UNKNOWN')
        with self.assertRaisesRegex(ValueError, 'no_committed_solve'):
            verified_solution(RunStore(imported['run_dir']), verify_fields=True)

    def test_ingest_rejects_immutable_input_tree_before_creating_a_store(self):
        target = self.run.parent.parent / 'inputs' / 'geometry' / 'external'
        with self.assertRaisesRegex(RunStoreError, 'immutable_inputs'):
            ingest_external_run(target, cas_path=self.case)
        self.assertFalse(target.exists())

    def test_manual_operation_cannot_substitute_for_the_committed_solve(self):
        self.commit()
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET request_json=?", (json.dumps(dict(patch={'save_reload': True})),))
        with self.assertRaisesRegex(ValueError, 'latest_solve_has_no_verified_final'):
            verified_solution(self.store, verify_fields=True)
        self.assertNotEqual(build_offline_report(self.run)['overall_verdict'], 'EVIDENCE-COMPLETE')

    def test_upsert_cannot_change_role_producer_hash_or_shadow_a_final_role(self):
        self.legacy()
        original = self.store.list_artifacts()
        rogue = self.run / 'result' / 'shadow.json'
        rogue.write_bytes(self.receipt.read_bytes())
        for path, role, producer in ((self.case, 'final_case', 'external'), (self.case, 'other', 'cfd_transaction'),
                                     (rogue, 'reload_receipt', 'cfd_transaction')):
            with self.subTest(role=role, producer=producer), self.assertRaisesRegex(RunStoreError, 'protected_final'):
                self.store.register_artifact(path=path, role=role, producer=producer)
        self.data.write_bytes(b'other fields')
        with self.assertRaisesRegex(RunStoreError, 'protected_final'):
            self.store.register_artifact(path=self.data, role='final_data', producer='cfd_transaction')
        self.assertEqual(original, self.store.list_artifacts())
        with self.assertRaisesRegex(ValueError, 'changed_or_unbound'):
            verified_solution(self.store, verify_fields=True)
        self.assertNotEqual(build_offline_report(self.run)['overall_verdict'], 'EVIDENCE-COMPLETE')

    def test_receipt_only_read_still_rejects_wrong_producer_and_qualification_replay(self):
        self.legacy()
        with self.store._connect(write=True) as db:
            db.execute("UPDATE artifacts SET producer='external' WHERE role='final_case'")
        for rehash in (True, False):
            with self.subTest(rehash=rehash), self.assertRaisesRegex(ValueError, 'changed_or_unbound'):
                verified_solution(self.store, verify_fields=rehash)
        observation = terminal_observation(self.store)
        self.assertEqual(observation["verdict"], Verdict.UNKNOWN.value)
        self.assertRegex(observation["reason"], "changed_or_unbound")
        self.assertNotIn("source", observation)
        self.assertNotEqual(build_offline_report(self.run)['overall_verdict'], 'EVIDENCE-COMPLETE')

    def test_only_atomic_commit_can_publish_the_complete_final_triad(self):
        tx = self.begin()
        with self.store._connect(write=True) as db:
            db.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON artifacts WHEN NEW.role='final_data'
                          BEGIN SELECT RAISE(ABORT, 'second file'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'second file'):
            self.store.finalize_transaction(tx_id=tx, status='committed', readback=self.readback)
        self.assertFalse(self.store.list_artifacts())
        self.assertEqual(self.store.has_unresolved_transactions()[0]['tx_id'], tx)
        with self.store._connect(write=True) as db:
            db.execute('DROP TRIGGER reject_second')
        self.store.finalize_transaction(tx_id=tx, status='committed', readback=self.readback)
        self.assertEqual(verified_solution(self.store, verify_fields=True)[1]['tx_id'], tx)
        # Changing both the receipt and the registration still violates the committed digest.
        self.receipt.write_bytes(self.receipt.read_bytes() + b' ')
        with self.store._connect(write=True) as db:
            db.execute("UPDATE artifacts SET sha256=?,size_bytes=? WHERE role='reload_receipt'",
                       (sha256_file(self.receipt), self.receipt.stat().st_size))
        with self.assertRaisesRegex(ValueError, 'changed_or_unbound'):
            verified_solution(self.store, verify_fields=True)

    def test_projection_failure_after_sql_commit_cannot_start_compensation(self):
        tx = self.begin()
        with patch.object(self.store, 'export_projections', side_effect=PermissionError('locked projection')):
            result = self.store.finalize_transaction(tx_id=tx, status='committed', readback=self.readback)
        self.assertEqual(result['status'], 'committed')
        self.assertEqual(result['projection_error'], 'PermissionError')
        self.assertTrue(self.store.get_run_meta(flush_projections=False)['projection_dirty'])
        self.assertEqual(verified_solution(self.store, verify_fields=True)[1]['tx_id'], tx)
        self.store.export_projections()
        self.assertFalse(self.store.get_run_meta(flush_projections=False)['projection_dirty'])

    def test_replay_rejects_operator_abortion_even_if_an_older_solution_is_complete(self):
        self.legacy()
        with self.store._connect(write=True) as db:
            db.execute("""INSERT INTO transactions
                (tx_id,idempotency_key,layer,status,request_json,checkpoint_ref,preview_sha256,resolution,
                 created_utc,updated_utc) VALUES ('later','later','solve','rolled_back','{}','old','P',
                'mark-aborted','now','now')""")
        with self.assertRaisesRegex(ValueError, 'operator_aborted'):
            verified_solution(self.store, verify_fields=True)
        observation = terminal_observation(self.store)
        self.assertEqual(observation["verdict"], Verdict.UNKNOWN.value)
        self.assertRegex(observation["reason"], "operator_aborted")
        self.assertNotIn("source", observation)

    def test_continuation_cannot_launder_changed_committed_fields_into_new_inputs(self):
        self.commit()
        self.data.write_bytes(b'other fields')
        target = self.root / 'continuation'
        with self.assertRaisesRegex(ProjectError, 'changed_or_unbound'):
            prepare_continuation_run(self.run, extra_iterations=10, out_project_dir=target)
        self.assertFalse(target.exists())

    def test_continuation_cannot_revive_a_cancelled_job_from_leftover_files(self):
        self.begin()
        self.store.revoke_active_grant(reason='stop before save')
        target = self.root / 'continuation'
        with self.assertRaisesRegex((ProjectError, RunStoreError), 'task_stopped'):
            prepare_continuation_run(self.run, extra_iterations=10, out_project_dir=target)
        self.assertFalse(target.exists())

    def test_bad_pair_cannot_be_committed_or_registered(self):
        tx = self.begin()
        (self.candidate / self.data.name).write_bytes(b'tampered')
        with self.assertRaisesRegex(RunStoreError, 'artifact_pair_mismatch'):
            self.store.finalize_transaction(tx_id=tx, status='committed', readback=self.readback)
        self.assertFalse(self.store.list_artifacts())
        self.assertTrue(self.store.has_unresolved_transactions())
