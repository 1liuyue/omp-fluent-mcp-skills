"""Preview basis and mid-transaction boundary tests through real MCP handlers."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.project import init_project_run
from omp_platform.store import RunStore
from omp_platform.tx import compute_preview_sha256
from omp_platform.tx.segments import transaction_request
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project
from tests._host_receipts import host_matrix


class ManualBoundary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = RunStore(self.root)
        self.store.init_run(decision='execution boundary')
        self.backend = FakeFluentBackend()
        self.server = OmpMcpServer(backend=self.backend, allowed_roots=[self.root])
        self.call('connect')
        self.call('set_workflow_phase', layer='solve')

    def call(self, tool, **args):
        return self.server.call_tool(tool, dict(args, run_dir=str(self.root)))

    def submit(self, action):
        preview = self.call('solve_control', action=action)
        self.assertEqual(preview['status'], 'preview', preview)
        return self.call('cfd_transaction', patch=preview['patch'], preview_sha256=preview['preview_sha256'],
                         idempotency_key=action)

    def test_revoke_after_manual_save_stops_the_load_rpc(self):
        writes = []
        original = self.backend.save_case_data

        def save(path):
            files = original(path)
            writes.append('saved')
            self.store.revoke_active_grant(reason='stop now')
            return files

        self.backend.save_case_data = save
        self.backend.reload_case_data = lambda *_: writes.append('reloaded')
        result = self.submit('save_reload')
        self.assertEqual(writes, ['saved'])
        self.assertEqual(result['status'], 'rolled_back', result)
        self.assertEqual(self.store.list_transactions()[0]['status'], 'rolled_back')
        self.assertFalse(self.store.list_artifacts())

    def test_nonfinite_extra_readback_cannot_enter_a_commit(self):
        original = self.backend.readback
        self.backend.readback = lambda keys: dict(original(keys), diagnostics={'mass': [float('nan')]})
        result = self.submit('initialize')
        self.assertEqual(self.store.list_transactions()[0]['status'], 'rolled_back', result)
        self.assertNotIn('initialized', self.backend.read_state())

    def test_area_binding_cannot_change_between_checkpoint_and_first_write(self):
        original = self.backend.checkpoint

        def checkpoint(tx_id):
            ref = original(tx_id)
            self.store.set_boundary_areas({'inlet': 9.0})
            return ref

        self.backend.checkpoint = checkpoint
        writes = []
        self.backend.initialize = lambda **kw: writes.append(kw)
        result = self.submit('initialize')
        self.assertEqual(writes, [])
        self.assertEqual(result['status'], 'rolled_back', result)


class HostPreview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = prepare_synthetic_project(self.root, '01-mixing-elbow')
        self.store = RunStore(init_project_run(self.project, decision='bind')['run_dir'])
        self.spec = self.store.verify_spec_snapshot_integrity()['spec']
        self.matrix = host_matrix(dimension=self.spec['source']['dimension'])
        self.host = self.enterContext(patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', return_value=self.matrix))
        self.server = OmpMcpServer(backend=PyFluentBackend(launcher=self.fail), allowed_roots=[self.root])
        self.call('set_workflow_phase', layer='solve')

    def call(self, tool, **args):
        return self.server.call_tool(tool, dict(args, run_dir=str(self.store.run_dir)))

    def preview(self):
        result = self.call('cfd_transaction', patch={'solve_spec': True}, dry_run=True)
        self.assertEqual(result['status'], 'preview', result.get('message', result.get('error_code')))
        return result

    def test_probe_timestamp_and_unrelated_rows_are_not_execution_basis(self):
        first = self.preview()
        rows = self.matrix['operations']
        for row in rows:
            row['last_tested_utc'] = '2026-01-01T11:34:01Z'
        rows.reverse()
        self.assertEqual(self.preview()['preview_sha256'], first['preview_sha256'])
        next(r for r in rows if r['operation'] == 'load_mesh')['evidence'] = 'different-proof'
        different_proof = self.preview()['preview_sha256']
        self.assertNotEqual(different_proof, first['preview_sha256'])
        self.matrix['build_id'] = 'different-host'
        self.assertNotEqual(self.preview()['preview_sha256'], different_proof)
        self.assertEqual(self.store.get_active_grant()['grant_id'], 'autonomous')
        self.assertIsNone(self.store.get_kv('solve_job'))
        self.assertEqual(self.store.task_usage()['attempts'], 0)

    def test_preview_result_cannot_mutate_the_next_host_decision(self):
        first = self.preview()
        first['context']['capabilities']['operations'].clear()
        self.assertEqual(self.preview()['preview_sha256'], first['preview_sha256'])

    def test_changed_input_during_host_probe_never_queues(self):
        grant = self.store.get_active_grant()
        source = self.project / self.spec['source']['rel_path']

        def change_input(*args, **kwargs):
            source.write_bytes(b'wrong-while-compiling')
            return self.matrix

        self.host.side_effect = change_input
        response = self.call('solve_control', action='submit')
        self.assertIsNone(self.store.get_kv('solve_job'), response.get('error_code'))
        self.assertIn(response['error_code'], ('input_drift', 'stale_preview'))
        self.assertEqual(grant['grant_id'], self.store.get_active_grant()['grant_id'])
        self.assertFalse(self.store.list_transactions())

    def test_v1_observation_stays_readable_but_cannot_authorize_new_work(self):
        current = self.preview()
        legacy = transaction_request(current)
        legacy['context'] = {k: legacy['context'][k] for k in ('session', 'required_actions', 'required_stage_qualifications')}
        legacy['context']['capabilities'] = self.matrix
        payload = dict(legacy, layer='solve', run_id=current['run_id'], spec_sha256=current['spec_sha256'])
        old = compute_preview_sha256(payload)
        self.assertNotEqual(old, current['preview_sha256'])
        self.assertEqual(current['context']['preview_version'], 2)
        self.assertEqual(compute_preview_sha256(json.loads(json.dumps(payload))), old)
        result = self.call('cfd_transaction', patch=legacy['patch'], idempotency_key='old-v1', preview_sha256=old)
        self.assertEqual(result.get('error_code'), 'stale_preview', result)
        self.assertFalse(self.store.list_transactions())
