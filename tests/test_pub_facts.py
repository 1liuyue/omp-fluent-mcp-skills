"""Dependency boundaries seen by offline evidence, delivery and physical-review consumers."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import h5py

from omp_platform.post.assessment import assess_facts, assess_run
from omp_platform.post.facts import read_assessment_facts
from omp_platform.post.report import build_offline_report
from omp_platform.post.study_metrics import measure_window
from omp_platform.project.artifact_view import ArtifactView
from omp_platform.project.cleanup import cleanup_run
from omp_platform.store import sha256_file
from omp_platform.studies.study import Objective
from omp_platform.verdicts import Verdict
from tests._assessment_run import solve
from tests.test_pub_checkpoints import CheckpointWriter, segmented
from tests.test_pub_figures import render
from tests.test_signoff_assessment import PROFILE


class PublicationFacts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.root)))
        self.secret = secrets.token_hex(32)
        self.actor = 'independent.engineer'
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(self.root),
                                     OMP_FLUENT_APPROVAL_SECRET=self.secret, OMP_FLUENT_STRICT_OOB='',
                                     OMP_FLUENT_PHYSICAL_REVIEWERS=self.actor))

    def sign(self, store):
        before = assess_run(store, depth='full')
        self.assertTrue(before['physical_signoff']['eligible'], before)
        store.set_gate(gate_id='delivery', verdict=Verdict.PASS, reason='independent review',
                       approver=self.actor, current_profile=PROFILE)
        signed = assess_run(store, depth='full')
        self.assertEqual(signed['physical_signoff']['state'], 'signed')
        for key in ('basis', 'numerical', 'evidence', 'delivery'):
            self.assertEqual(signed[key], before[key], key)
        return signed

    def test_pub33_unrelated_diagnostics_are_not_solution_or_figure_evidence(self):
        store = solve(self.root)
        before = assess_run(store, depth='full')
        snapshot = read_assessment_facts(store, depth='full', include_history=True)
        for directory in ('solve', 'setup', 'result/figures'):
            note = store.run_dir / directory / 'diagnostic.txt'
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_bytes(b'unrelated observation')
            store.register_artifact(path=note, role='diagnostic', producer='observer')
        current = assess_run(store, depth='full')
        self.assertEqual(current['basis'], before['basis'])
        replay = assess_facts(snapshot)
        self.assertEqual(replay['validity'], 'current')
        self.assertEqual(replay['numerical']['state'], 'accepted')

    def test_pub33_report_race_invalidates_delivery_not_transaction_or_numerics(self):
        store = solve(self.root)
        path = Path(build_offline_report(store.run_dir)['report_path'])
        before = assess_run(store, depth='full')
        self.assertEqual(before['delivery']['state'], 'complete')
        snapshot = read_assessment_facts(store, depth='full', include_history=True)
        path.write_bytes(path.read_bytes() + b'\nEngineering note')
        replay = assess_facts(snapshot)
        self.assertEqual(replay['validity'], 'stale')
        self.assertEqual(replay['delivery']['state'], 'stale')
        self.assertFalse(replay['physical_signoff']['eligible'])
        for key in ('execution', 'transaction_integrity', 'numerical', 'evidence'):
            self.assertEqual(replay[key], before[key], key)
        self.assertEqual(replay['gates']['solve_integrity']['finding'], 'met')
        self.assertIsNone(snapshot.recheck(scope='report_content'))

    def test_pub33_gate_change_only_invalidates_concurrent_signoff_review(self):
        store = solve(self.root)
        build_offline_report(store.run_dir)
        before = assess_run(store, depth='full')
        snapshot = read_assessment_facts(store, depth='full', include_history=True)
        store.set_gate(gate_id='inputs', verdict=Verdict.FAIL, reason='operator dispute')
        replay = assess_facts(snapshot)
        self.assertEqual(replay['physical_signoff']['validity'], 'stale')
        for key in ('numerical', 'evidence', 'delivery', 'gates'):
            self.assertEqual(replay[key], before[key], key)
        self.assertIsNone(snapshot.recheck(scope='report_content'))
        self.assertEqual(snapshot.recheck(), 'basis_changed')
        current = assess_run(store, depth='full')
        self.assertIn('adverse_gate_record', current['physical_signoff']['reason_codes'])
        self.assertEqual(current['basis'], before['basis'])

    def test_pub13_inspect_reuses_one_real_hash_per_field_only_in_the_current_snapshot(self):
        store = solve(self.root)
        build_offline_report(store.run_dir)
        final = store.run_dir / 'solve/final'
        case, data = final / 'final.cas.h5', final / 'final.dat.h5'
        hashed = Counter()
        file_digest = hashlib.file_digest

        def record(stream, *args, **kwargs):
            name = Path(stream.name)
            if name in (case, data):
                hashed[name] += 1
            return file_digest(stream, *args, **kwargs)

        view = ArtifactView(store.run_dir)
        with patch.object(hashlib, 'file_digest', record):
            summary = view.inspect()['assessment']
            self.assertEqual(summary['evidence']['state'], 'not_checked')
            self.assertFalse(hashed)
            full = view.inspect(verify_hashes=True)['assessment']
            self.assertEqual(full['numerical']['state'], 'accepted')
            self.assertEqual(full['delivery']['state'], 'complete')
            self.assertEqual(hashed, {case: 1, data: 1})
            stamp = data.stat()
            data.write_bytes(data.read_bytes()[::-1])
            os.utime(data, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            damaged = view.inspect(verify_hashes=True)
            self.assertEqual(damaged['assessment']['evidence']['state'], 'invalid')
            self.assertNotEqual(damaged['assessment']['delivery']['state'], 'complete')
            self.assertEqual(hashed, {case: 2, data: 2})

    def test_pub13_signed_terminal_replay_rejects_missing_changed_and_unbound_evidence(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        for rel in ('solve/final/final.cas.h5', 'solve/final/final.dat.h5', 'solve/final/reload-receipt.json',
                    'solve/batch-1.trn', 'input/spec-snapshot.json'):
            path = store.run_dir / rel
            data = path.read_bytes()
            stamp = path.stat()
            with self.subTest(rel=rel):
                try:
                    path.write_bytes(data[::-1])
                    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    changed = assess_run(store, depth='full')
                    self.assertNotEqual(changed['numerical']['state'], 'accepted')
                    self.assertEqual(changed['evidence']['state'], 'invalid')
                    self.assertEqual(changed['physical_signoff']['historical_verdict'], 'PASS')
                    self.assertNotEqual(changed['physical_signoff']['validity'], 'current')
                    path.unlink()
                    missing = assess_run(store, depth='full')
                    self.assertNotEqual(missing['numerical']['state'], 'accepted')
                    self.assertFalse(missing['physical_signoff']['eligible'])
                    for review in (changed, missing):
                        self.assertEqual(review['execution'], signed['execution'])
                        self.assertEqual(review['transaction_integrity'], signed['transaction_integrity'])
                finally:
                    path.write_bytes(data)
        self.assertEqual(assess_run(store, depth='full')['physical_signoff']['validity'], 'current')
        with store._connect(write=True) as db:
            db.execute("UPDATE artifacts SET producer='ingest-run' WHERE role='final_data'")
        conflict = assess_run(store, depth='full')
        self.assertEqual(conflict['evidence']['state'], 'invalid')
        self.assertEqual(conflict['physical_signoff']['validity'], 'stale')

    def test_pub33_project_input_drift_blocks_current_signoff_not_frozen_observations(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        source = store.run_dir.parent.parent / store.verify_spec_snapshot_integrity()['spec']['source']['rel_path']
        source.write_bytes(source.read_bytes() + b'drift')
        result = assess_run(store, depth='full')
        self.assertEqual(result['gates']['inputs']['finding'], 'blocked')
        self.assertEqual(result['physical_signoff']['validity'], 'stale')
        self.assertEqual(result['transaction_integrity'], signed['transaction_integrity'])
        self.assertEqual(result['numerical'], signed['numerical'])

    def test_pub33_plots_and_manual_or_automatic_report_edits_only_break_delivery_and_signoff(self):
        store = solve(self.root, profile=PROFILE, figures=True)
        self.assertTrue(render(store)['image_rendered'])
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        paths = {a['role']: store.run_dir / a['rel_path'] for a in store.list_artifacts()}
        for role in ('figure_manifest', 'figure_recipe', 'figure_image', 'figure_pdf', 'report', 'manual'):
            with self.subTest(role=role):
                path = paths['report' if role == 'manual' else role]
                data = path.read_bytes()
                try:
                    if role == 'manual':
                        path.write_bytes(data + b'\nIndependent reviewer notes')
                    elif role == 'report':
                        path.write_bytes(data.replace(b'Mechanical Overall Verdict', b'Overridden Overall Verdict'))
                    elif role == 'figure_recipe':
                        path.write_bytes(data.replace(next(a['sha256'] for a in store.list_artifacts()
                                                            if a['role'] == 'final_data').encode(), b'0' * 64))
                    elif role == 'figure_pdf':
                        path.unlink()
                    else:
                        path.write_bytes(data[::-1])
                    result = assess_run(store, depth='full')
                    self.assertEqual(result['physical_signoff']['validity'], 'stale')
                    self.assertNotEqual(result['delivery']['state'], 'complete')
                    self.assertEqual(result['gates']['solve_integrity']['finding'], 'met')
                    for key in ('numerical', 'evidence', 'transaction_integrity'):
                        self.assertEqual(result[key], signed[key], key)
                finally:
                    path.write_bytes(data)
        self.assertEqual(assess_run(store, depth='full')['physical_signoff']['validity'], 'current')

    def test_pub33_memory_and_projection_rebuild_do_not_renew_or_void_attestation(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        store.set_session_layer('user', 'deliver', memory={'stage': 'L5', 'status': 'ok'})
        for name in ('run.json', 'manifest.json', '.evidence/events.jsonl'):
            (store.run_dir / name).unlink()
        store.export_projections()
        current = assess_run(store, depth='full')
        for key in ('basis', 'numerical', 'delivery', 'physical_signoff'):
            self.assertEqual(current[key], signed[key], key)

    def test_pub33_valid_reissue_does_not_transfer_the_previous_human_signature(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        store.set_session_layer('reader', 'deliver', memory={'stage': 'L5', 'status': 'ok'})
        build_offline_report(store.run_dir)
        current = assess_run(store, depth='full')
        self.assertEqual(current['delivery']['state'], 'complete')
        self.assertEqual(current['numerical'], signed['numerical'])
        self.assertEqual(current['basis']['report_content'], signed['basis']['report_content'])
        self.assertNotEqual(current['basis']['signoff'], signed['basis']['signoff'])
        decision = current['physical_signoff']
        self.assertEqual(decision['historical_verdict'], 'PASS')
        self.assertEqual(decision['validity'], 'stale')
        self.assertTrue(decision['eligible'])
        self.assertIn('basis_changed', decision['reason_codes'])

    def test_pub33_corrupt_receipt_cannot_hide_unchanged_numerical_evidence(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        for key, value in (('approver', 'tampered.actor'), ('signoff', 'invalid')):
            with self.subTest(key=key):
                with store._connect(write=True) as db:
                    db.execute("UPDATE events SET detail_json=json_set(detail_json,?,?) WHERE action='set_gate'",
                               ('$.' + key, value))
                result = assess_run(store, depth='full')
                self.assertEqual(result['physical_signoff']['historical_verdict'], 'PASS')
                self.assertEqual(result['physical_signoff']['validity'], 'invalid')
                self.assertEqual(result['numerical'], signed['numerical'])
                self.assertEqual(result['delivery']['state'], 'complete')

    def test_pub33_registered_report_bytes_do_not_hide_a_lost_publication(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        signed = self.sign(store)
        snapshot = read_assessment_facts(store, depth='full', include_history=True)
        with store._connect(write=True) as db:
            self.assertEqual(db.execute("DELETE FROM run_kv WHERE key='artifact_group:report'").rowcount, 1)
        self.assertEqual(snapshot.recheck(), 'basis_changed')
        self.assertIsNone(snapshot.recheck(scope='report_content'))
        stale = assess_facts(snapshot)
        self.assertEqual(stale['validity'], 'stale')
        current = assess_run(store, depth='full')
        for result in (stale, current):
            self.assertNotEqual(result['delivery']['state'], 'complete')
            self.assertEqual(result['physical_signoff']['validity'], 'stale')
            self.assertEqual(result['numerical'], signed['numerical'])
        self.assertEqual(current['basis']['report_content'], signed['basis']['report_content'])
        self.assertNotEqual(current['basis']['delivery'], signed['basis']['delivery'])

    def test_pub33_misdirected_publication_event_cannot_mask_the_committed_solve(self):
        store = solve(self.root)
        build_offline_report(store.run_dir)
        before = assess_run(store, depth='full')
        self.assertEqual(before['delivery']['state'], 'complete')
        with store._connect(write=True) as db:
            db.execute("UPDATE events SET target='other' WHERE phase='publication' AND target='artifact_group:report'")
        result = assess_run(store, depth='full')
        self.assertEqual(result['delivery']['state'], 'stale')
        self.assertEqual(result['numerical'], before['numerical'])
        self.assertEqual(result['transaction_integrity'], before['transaction_integrity'])

    def test_pub33_solve_source_conflict_invalidates_replay_not_commit(self):
        store = solve(self.root)
        before = assess_run(store, depth='full')
        with store._connect(write=True) as db:
            db.execute("UPDATE transactions SET readback_json=json_set(readback_json,'$.source_sha256',?)",
                       ('0' * 64,))
        changed = assess_run(store, depth='full')
        self.assertEqual(changed['evidence']['state'], 'invalid')
        self.assertNotEqual(changed['numerical']['state'], 'accepted')
        self.assertNotEqual(changed['basis']['numerical'], before['basis']['numerical'])
        self.assertEqual(changed['transaction_integrity'], before['transaction_integrity'])

    def test_pub33_only_checkpoints_used_by_the_objective_window_invalidate_review(self):
        def write_observation(writer, label):
            # The offline solver boundary saves the same two-port flow at each iteration.
            case, data, meta = (writer.folder / (label + ext) for ext in ('.cas.h5', '.dat.h5', '.ckpt.json'))
            for path, suffix in ((case, 'cas.h5'), (data, 'dat.h5')):
                shutil.copyfile(writer.folder.parent / 'final' / ('final.' + suffix), path)
            with h5py.File(data, 'a') as handle:
                handle['settings/Case File'] = [case.name.encode()]
                handle['settings/Data Variables'] = [
                    f'({writer.iteration} (unsteady? . #f) (data-file . \"{data.name}\"))'.encode()]
            ref = 'pyfluent-ckpt-' + label
            meta.write_text(json.dumps(dict(schema_version=1, checkpoint_ref=ref, shadow_state={},
                                            cas_name=case.name, dat_name=data.name,
                                            cas_sha256=sha256_file(case), dat_sha256=sha256_file(data))))
            return ref

        with patch.object(CheckpointWriter, 'checkpoint', write_observation):
            store, (_, old, measured, _) = segmented(self.root)
        design = SimpleNamespace(iteration_window=2, objectives=dict(flow=Objective(
            metric='mass_flow', role='outlet', weighting='mass', iteration_abs_tol=.01, gci_limit_pct=1.)))
        receipt = json.loads((store.run_dir / 'solve/final/reload-receipt.json').read_bytes())
        directory = store.run_dir / 'solve/checkpoints'
        initial = read_assessment_facts(store, depth='full', include_history=True)
        self.assertTrue(measure_window(initial, initial.spec, design, receipt, None)['objectives']['flow']['iteration_ok'])
        cleaned = cleanup_run(store.run_dir, dry_run=False, keep_latest_checkpoints=2)
        self.assertIn('solve/checkpoints/' + old + '.dat.h5', cleaned['deleted'])
        self.assertIsNone(initial.recheck())
        self.assertEqual(assess_facts(initial)['numerical']['state'], 'accepted')
        for suffix in ('.cas.h5', '.dat.h5', '.ckpt.json'):
            with self.subTest(suffix=suffix):
                facts = read_assessment_facts(store, depth='full', include_history=True)
                history = measure_window(facts, facts.spec, design, receipt, None)
                self.assertTrue(history['objectives']['flow']['iteration_ok'], history)
                self.assertEqual(history['objectives']['flow']['value'], -1.)
                self.assertIsNone(facts.recheck(scope='report_content'))
                path = directory / (measured + suffix)
                data = path.read_bytes()
                try:
                    path.unlink()
                    self.assertEqual(facts.recheck(scope='report_content'), 'basis_changed')
                    result = assess_facts(facts)
                    self.assertEqual(result['numerical']['state'], 'blocked')
                    self.assertEqual(result['transaction_integrity']['state'], 'committed')
                finally:
                    path.write_bytes(data)

        # An on-demand study of a non-study run may race retirement before the first unlink.
        pending = read_assessment_facts(store, depth='full')
        measure_window(pending, pending.spec, design, receipt, None)
        unlink = Path.unlink

        def interrupt(target, *args, **kwargs):
            if target.parent == directory:
                raise PermissionError('interrupt retirement')
            return unlink(target, *args, **kwargs)

        with patch.object(Path, 'unlink', interrupt), self.assertRaisesRegex(PermissionError, 'interrupt retirement'):
            cleanup_run(store.run_dir, dry_run=False, keep_latest_checkpoints=1)
        self.assertTrue((directory / (measured + '.dat.h5')).is_file())
        self.assertEqual(pending.recheck(), 'basis_changed')
        reopened = read_assessment_facts(store, depth='full')
        retry = measure_window(reopened, reopened.spec, design, receipt, None)
        self.assertEqual(retry['window_reason'], 'checkpoint_unavailable:checkpoint_retired')
        self.assertFalse(retry['objectives']['flow']['iteration_ok'])
