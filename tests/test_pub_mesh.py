"""Mesh publication through CLI/Saga, substituting only the Fluent mesh build."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import h5py
import numpy as np

from omp_platform.meshing.binding import audit_mesh_receipt
from omp_platform.meshing.quality import native_mesh_check
from omp_platform.post.assessment import assess_run
from omp_platform.project import init_project, register_input_file
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx.binding import solver_source
from tests.test_task_admission import TaskProject


class MeshPublication(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.root)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS='1', OMP_FLUENT_MIN_AVAILABLE_RAM_GB='1'))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)))
        self.enterContext(patch.object(self.backend, 'build_mesh', self.generate))
        project = Path(init_project(self.root, 'import-study')['project_dir'])
        source = self.root / 'volume.msh'
        source.write_bytes(b'registered mesh')
        entry = register_input_file(project, source)
        prompt = self.root / 'task.txt'
        prompt.write_text('Build and audit the imported mesh.')
        register_input_file(project, prompt, category='prompts')
        raw = dict(schema_version=2, confirmed=True, origin='test',
                   resources=dict(max_cores=1, max_ram_gb=8., max_wall_seconds=60, min_free_disk_gb=.01),
                   physics=dict(time_mode='steady', solver='pressure-based', turbulence='laminar', energy=False),
                   regions={'flow': 'gas'}, materials={'gas': dict(name='air', density_kg_m3=1., viscosity_pa_s=.001)},
                   characteristic_length=dict(value=1., unit='m', confirmed=True, origin='test'),
                   acceptance=dict(mass_balance_rel_tol=.001), boundaries={'shell': dict(kind='wall', zone='skin')},
                   mesh=dict(method='external-mesh-import', profile='laminar-channel', max_cells=1000,
                             producer_tool='test', topology='tet'),
                   source=dict(kind='mesh', dimension=3, rel_path=entry['rel_path'], coord_unit='m',
                               sha256=entry['sha256'], cell_count=1))
        (project / 'project.json').write_text(json.dumps(raw))
        self.source = project / entry['rel_path']
        self.store = self.freeze(project)
        self.spec = self.store.verify_spec_snapshot_integrity()['spec']
        self.generated = []

    def generate(self, plan, root, guard):
        self.generated.append(root)
        # A single positively oriented tetrahedron. Production reads the real CFF and native checks.
        with h5py.File(root / 'volume.cas.h5', 'w') as handle:
            mesh = handle.create_group('meshes/1')
            mesh.attrs.update(dimension=3, faceCount=4, cellCount=1, nodeCount=4)
            mesh['nodes/coords/1'] = np.vstack([np.zeros(3), np.eye(3)])
            mesh['cells/zoneTopology/cellType'] = [2]
            for key, value in dict(name=b'skin', id=1, minId=1, maxId=4, c1=0).items():
                mesh['faces/zoneTopology/' + key] = [value]
            mesh.create_dataset('faces/c0/1', data=[1] * 4).attrs.update(minId=1, maxId=4)
            faces = mesh.create_group('faces/nodes/1')
            faces.attrs.update(minId=1, maxId=4)
            faces['nnodes'] = [3] * 4
            faces['nodes'] = [1, 2, 3, 1, 4, 2, 2, 4, 3, 3, 4, 1]
        (root / 'native-quality.trn').write_text('Minimum Orthogonal Quality = 0.5\nMaximum Aspect Ratio = 2')
        (root / 'ranges.json').write_text('{"orthogonal-quality":[0.5,1],"aspect-ratio":[1,2],"cell-equiangle-skew":[0,0.4]}')
        check = root / 'native-check.trn'
        check.write_text('minimum volume (m3): 1.66667e-1\nminimum face area (m2): 0.5\n Checking mesh.......\nDone.\n')
        return dict(host=dict(guard.host), native_check=native_mesh_check(check),
                    native_quality=dict(min_orthogonal_quality=.5, max_skewness=.4, max_aspect_ratio=2),
                    topology=dict(cell_zones=['flow'], boundary_zones={'skin': 'wall'}))

    def build(self, *, key='publish', expected=0):
        command = ('mesh-build', self.store.run_dir)
        preview = self.cli(*command)
        return self.cli(*command, '--task-scope', 'mesh', '--key', key,
                        '--preview-sha256', preview['preview_sha256'], expected=expected)

    def assert_not_selected(self, store):
        self.assertNotEqual(audit_mesh_receipt(store, self.spec)['verdict'], 'EVIDENCE-COMPLETE')
        with self.assertRaises(ValueError):
            solver_source(store, self.spec, self.source)

    def assert_diagnostics_only(self, failure):
        self.assertEqual(failure['status'], 'rolled_back', failure)
        reopened = RunStore(self.store.run_dir)
        self.assertEqual(reopened.list_transactions()[-1]['status'], 'rolled_back')
        self.assertTrue((self.generated[-1] / 'selected.json').is_file())
        self.assert_not_selected(reopened)
        self.assertFalse(reopened.get_boundary_areas())
        self.assertFalse([art for art in reopened.list_artifacts() if art['rel_path'].startswith('setup/mesh/')])
        self.assertIsNone(reopened.get_kv('artifact_group:mesh:' + failure['tx_id']))

    def test_mesh_preview_neither_launches_nor_reserves_an_interval(self):
        command = ('mesh-build', self.store.run_dir)
        before = self.store.task_usage()
        first, second = self.cli(*command), self.cli(*command)
        self.assertEqual(first['preview_sha256'], second['preview_sha256'])
        self.assertEqual(self.generated, [])
        self.assertEqual(self.store.list_transactions(), [])
        self.assertFalse(self.store.has_activated_grant())
        self.assertEqual(self.store.task_usage(), before)

    def test_mesh_control_is_attempt_local_and_cannot_rewrite_the_bound_host(self):
        controls = []

        def observe(plan, root, guard):
            controls.append(guard)
            with self.assertRaises(TypeError):
                guard.host['build_id'] = 'tampered'
            guard()
            return self.generate(plan, root, guard)

        with patch.object(self.backend, 'build_mesh', observe):
            result = self.build()
        self.assertEqual(result['status'], 'committed', result)
        control, = controls
        self.assertFalse({'grant', 'store', 'journal', 'lease', 'meter', 'capabilities'} & set(dir(control)))
        with self.assertRaisesRegex(RunStoreError, 'execution_interval_closed'):
            control()
        row, = self.store.list_transactions()
        context = json.loads(row['request_json'])['context']
        self.assertEqual(context['session'], dict(mode='meshing', dimension=3, cores=1))
        self.assertEqual(context['host'], dict(control.host))
        self.assertEqual(json.loads(row['readback_json'])['host'], context['host'])

    def test_mesh_binding_is_rechecked_before_next_sdk_write(self):
        calls = []

        def changed(plan, root, guard):
            guard()
            calls.append('first')
            self.source.write_bytes(b'replaced after launch')
            guard()
            calls.append('second')
            return self.generate(plan, root, guard)

        with patch.object(self.backend, 'build_mesh', changed):
            result = self.build(expected=2)
        self.assertEqual(result['status'], 'rolled_back', result)
        self.assertEqual(calls, ['first'])
        self.assert_not_selected(RunStore(self.store.run_dir))

    def test_stop_between_sdk_calls_cannot_issue_next_mesh_write(self):
        calls = []

        def interrupted(plan, root, guard):
            guard()
            calls.append('first')
            RunStore(self.store.run_dir).revoke_active_grant(reason='operator stop', stop_scope='task')
            guard()
            calls.append('second')
            return self.generate(plan, root, guard)

        with patch.object(self.backend, 'build_mesh', interrupted):
            result = self.build(expected=2)
        self.assertEqual(result['status'], 'rolled_back', result)
        self.assertEqual(calls, ['first'])
        self.assert_not_selected(RunStore(self.store.run_dir))

    def test_pub17_second_registration_failure_leaves_only_diagnostics(self):
        with self.store._connect(write=True) as db:
            db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON artifacts
                          WHEN NEW.rel_path LIKE 'setup/mesh/%' AND
                          (SELECT count(*) FROM artifacts WHERE rel_path LIKE 'setup/mesh/%')=1
                          BEGIN SELECT RAISE(ABORT,'second_mesh_registration'); END""")
        failure = self.build(expected=2)
        self.assert_diagnostics_only(failure)
        self.assertIn('second_mesh_registration', failure['error']['detail'])
        with self.store._connect(write=True) as db:
            db.execute('DROP TRIGGER fail_second')
        replay = self.build(expected=2)
        self.assertNotEqual(replay['status'], 'committed')
        self.assertEqual(len(self.generated), 1)
        self.assertEqual(self.build(key='fresh')['status'], 'committed')
        (self.generated[0] / 'volume.cas.h5').unlink()
        path, _ = solver_source(RunStore(self.store.run_dir), self.spec, self.source)
        self.assertEqual(path.parent, self.generated[1])

    def test_pub17_partial_quality_and_terminal_event_rollback(self):
        for key, trigger in (
            ('partial', """BEFORE INSERT ON artifacts WHEN NEW.rel_path LIKE 'setup/mesh/%' AND
                         (SELECT count(*) FROM artifacts WHERE rel_path LIKE 'setup/mesh/%')=4"""),
            ('last', """BEFORE INSERT ON events WHEN NEW.action='tx_finalize' AND NEW.status='committed'
                      AND (SELECT count(*) FROM artifacts WHERE rel_path LIKE 'setup/mesh/%')=6"""),
        ):
            with self.subTest(key=key):
                with self.store._connect(write=True) as db:
                    db.execute(f"CREATE TRIGGER fail_{key} {trigger} BEGIN SELECT RAISE(ABORT,'fault_{key}'); END")
                failure = self.build(key=key, expected=2)
                self.assert_diagnostics_only(failure)
                self.assertIn('fault_' + key, failure['error']['detail'])
                with self.store._connect(write=True) as db:
                    db.execute('DROP TRIGGER fail_' + key)

    def test_pub17_stop_after_preparation_invalidates_candidate(self):
        finalize = RunStore.finalize_transaction

        def stop_then_finalize(store, **kwargs):
            if kwargs['status'] == 'committed':
                RunStore(store.run_dir).revoke_active_grant(reason='operator stop', stop_scope='task')
            return finalize(store, **kwargs)

        with patch.object(RunStore, 'finalize_transaction', stop_then_finalize):
            self.assert_diagnostics_only(self.build(expected=2))
        self.assertIsNone(self.store.get_active_grant())
        self.assertEqual(len(self.generated), 1)

    def test_pub17_source_replacement_before_finalization_invalidates_candidate(self):
        finalize = RunStore.finalize_transaction

        def change_input(store, **kwargs):
            if kwargs['status'] == 'committed':
                self.source.write_bytes(b'incompatible replacement')
            return finalize(store, **kwargs)

        with patch.object(RunStore, 'finalize_transaction', change_input):
            self.assert_diagnostics_only(self.build(expected=2))
        self.assertEqual(self.source.read_bytes(), b'incompatible replacement')

    def test_pub17_uncertain_mesh_exit_freezes_new_work_even_after_manual_reconciliation(self):
        def interrupted(plan, root, guard):
            self.generate(plan, root, guard)
            raise SystemError('owned_mesh_exit_unconfirmed')

        with patch.object(self.backend, 'build_mesh', interrupted):
            failure = self.build(expected=2)
        self.assertEqual(failure['status'], 'unknown-interrupted', failure)
        reopened = RunStore(self.store.run_dir)
        self.assertTrue(reopened.has_unresolved_transactions())
        self.assert_not_selected(reopened)
        reopened.recover_transaction(tx_id=failure['tx_id'], resolution='reconciled', operator='operator')
        self.assert_not_selected(RunStore(reopened.run_dir))
        self.assertNotEqual(self.build(key='rival', expected=2)['status'], 'committed')
        self.assertEqual(len(self.generated), 1)

    def test_pub17_overlapping_attempt_cannot_publish_another_selection(self):
        rival = {}

        def overlap(plan, root, guard):
            result = self.generate(plan, root, guard)
            with patch.object(self.backend, 'build_mesh', self.generate):
                rival.update(self.build(key='competing-mesh', expected=2))
            return result

        with patch.object(self.backend, 'build_mesh', overlap):
            winner = self.build()
        self.assertNotEqual(rival['status'], 'committed')
        reopened = RunStore(self.store.run_dir)
        self.assertEqual(len(self.generated), 1)
        self.assertEqual([row['tx_id'] for row in reopened.list_transactions()], [winner['tx_id']])
        self.assertEqual(solver_source(reopened, self.spec, self.source)[0].parent, self.generated[0])

    def test_pub17_acknowledgement_loss_and_late_attempt_preserve_selection(self):
        finalize = RunStore.finalize_transaction

        def lose_ack(store, **kwargs):
            result = finalize(store, **kwargs)
            if kwargs['status'] == 'committed':
                raise OSError('acknowledgement lost')
            return result

        with patch.object(RunStore, 'finalize_transaction', lose_ack):
            first = self.build()
        self.assertEqual(first['status'], 'committed', first)
        replay = self.build()
        self.assertEqual(replay['tx_id'], first['tx_id'])
        self.assertTrue(replay['duplicate'])
        captured = self.store.list_artifacts()
        rival = self.build(key='rival', expected=2)
        self.assertIn('mesh_already_committed', json.dumps(rival))
        reopened = RunStore(self.store.run_dir)
        self.assertEqual(len(self.generated), 1)
        self.assertEqual([tx['tx_id'] for tx in reopened.list_transactions()], [first['tx_id']])
        assessment = assess_run(reopened, depth='full', scope='mesh')
        self.assertEqual(assessment['transaction_integrity']['state'], 'committed')
        self.assertEqual(assessment['numerical']['state'], 'accepted')
        self.assertEqual(reopened.list_artifacts(), captured)
        self.assertEqual(audit_mesh_receipt(reopened, self.spec)['tx_id'], first['tx_id'])
        self.assertEqual(solver_source(reopened, self.spec, self.source)[0].parent, self.generated[0])

    def test_pub18_solver_replays_frozen_input_and_every_selected_file(self):
        committed = self.build()
        self.assertEqual(committed['status'], 'committed', committed)
        folder, = self.generated
        volume = folder / 'volume.cas.h5'
        for path in (self.source, volume, folder / 'quality.json', folder / 'selected.json',
                     folder / 'native-check.trn', folder / 'ranges.json', folder / 'native-quality.trn'):
            with self.subTest(file=path.name):
                before, stat = path.read_bytes(), path.stat()
                # Equal size and restored mtime: even a whitespace-only JSON edit needs a real digest.
                changed = (before.replace(b' ', b'\\t', 1) if b' ' in before
                           else before[:-1] + bytes([before[-1] ^ 1]))
                try:
                    path.write_bytes(changed)
                    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                    reopened = RunStore(self.store.run_dir)
                    with self.assertRaises(ValueError):
                        solver_source(reopened, self.spec, self.source)
                    self.assertEqual(audit_mesh_receipt(reopened, self.spec)['verdict'], 'BLOCKED')
                    assessment = assess_run(reopened, depth='full', scope='mesh')
                    self.assertNotEqual(assessment['numerical']['state'], 'accepted')
                    self.assertEqual(assessment['transaction_integrity']['state'], 'committed')
                    self.assertEqual(path.read_bytes(), changed)
                finally:
                    path.write_bytes(before)
                self.assertEqual(solver_source(RunStore(self.store.run_dir), self.spec, self.source)[0], volume)
                self.assertEqual(assess_run(reopened, depth='full', scope='mesh')['numerical']['state'], 'accepted')

    def test_pub18_mismatched_native_or_topology_receipt_never_reaches_solver(self):
        for key in ('native_quality', 'topology'):
            def inconsistent(plan, root, guard):
                report = self.generate(plan, root, guard)
                if key == 'native_quality':
                    report[key]['min_orthogonal_quality'] = .6
                else:
                    report[key]['cell_zones'] = ['other']
                return report

            with self.subTest(key=key), patch.object(self.backend, 'build_mesh', inconsistent):
                failure = self.build(key=key, expected=2)
                self.assertEqual(failure['status'], 'rolled_back', failure)
                self.assertIn(key + '_mismatch', failure['error']['detail'])
                self.assert_not_selected(RunStore(self.store.run_dir))

    def test_pub18_replay_cannot_reissue_or_endorse_a_broken_selection(self):
        first = self.build()
        selected = self.generated[0] / 'selected.json'
        selected.unlink()
        self.assertNotEqual(self.build(expected=2)['status'], 'committed')
        self.assertFalse(selected.exists())
        self.assertEqual(len(self.generated), 1)
        reopened = RunStore(self.store.run_dir)
        row, = reopened.list_transactions()
        self.assertEqual((row['tx_id'], row['status']), (first['tx_id'], 'committed'))
        self.assert_not_selected(reopened)

    def test_pub18_database_binding_and_publication_must_agree(self):
        first = self.build()
        before = self.store.get_boundary_areas()
        with self.assertRaisesRegex(RunStoreError, 'protected_mesh_binding'):
            self.store.set_boundary_areas({'wrong': 42.})
        self.assertEqual(self.store.get_boundary_areas(), before)
        tx_id = first['tx_id']
        original = self.store.list_transactions()[0]['readback_json']
        with self.store._connect(write=True) as db:
            db.execute("UPDATE transactions SET readback_json=json_set(readback_json, '$.cell_count', 2) WHERE tx_id=?",
                       (tx_id,))
        self.assert_not_selected(RunStore(self.store.run_dir))
        with self.store._connect(write=True) as db:
            db.execute('UPDATE transactions SET readback_json=? WHERE tx_id=?', (original, tx_id))
        self.assertEqual(audit_mesh_receipt(self.store, self.spec)['verdict'], 'EVIDENCE-COMPLETE')
        with self.store._connect(write=True) as db:
            db.execute("DELETE FROM run_kv WHERE key=?", ('artifact_group:mesh:' + tx_id,))
        self.assert_not_selected(RunStore(self.store.run_dir))
        self.assertIsNone(self.store.get_kv('artifact_group:mesh:' + tx_id))
