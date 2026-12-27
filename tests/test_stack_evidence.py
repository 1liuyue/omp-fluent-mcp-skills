"""External meshing and independent score evidence must belong to the original input."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from omp_platform.post.stack_reference import _completed_job
from omp_platform.tx import compute_preview_sha256
from pyfluent_mcp_compat import universal
from scripts.assess_thermal_stack import assess


class WorkerEvidence(unittest.TestCase):
    def setUp(self):
        self.anchor = dict(spec_sha256='spec', snapshot_file_sha256='snapshot')
        self.request = dict(context=dict(regional_setup=True, capabilities=dict(mode='solver', dimension=3,
                                                                               product_version='24.2.0')),
                            patch=dict(solve_spec=True))
        preview = compute_preview_sha256(dict(self.request, layer='solve', run_id='verify',
                                             backend='pyfluent-24.2.0', spec_sha256='spec', snapshot_sha256='snapshot'))
        self.job = dict(job_id='job', detail='final', preview_sha256=preview, state='completed')
        self.tx = dict(tx_id='final', preview_sha256=preview, request_json=json.dumps(self.request),
                       status='committed', layer='solve', idempotency_key='job')
        self.store = Mock(run_dir=Path('verify'))
        self.store.get_kv.return_value = self.job
        self.store.get_run_meta.return_value = dict(run_id='verify')
        self.store.has_unresolved_transactions.return_value = []
        self.store.qualification_method.return_value = 'oob-cli'
        self.store.has_qualification_approval.return_value = False
        self.store.list_transactions.return_value = [
            dict(status='committed', layer='solve', request_json='{"operation":"setup"}'), self.tx]

    def test_noninteractive_execution_is_not_independent_human_qualification(self):
        info = _completed_job(self.store, self.anchor)
        self.assertEqual(info['approval_method'], 'oob-cli')
        self.assertFalse(info['independent_approval'])

    def test_no_score_from_uncommitted_worker_or_stale_grant(self):
        for state in ('queued', 'running', 'unknown-interrupted', 'failed'):
            self.job['state'] = state
            with self.assertRaisesRegex(ValueError, 'completed_stack_worker'):
                _completed_job(self.store, self.anchor)
        self.job['state'] = 'completed'
        self.store.qualification_method.return_value = None
        with self.assertRaisesRegex(ValueError, 'missing_stack_grant'):
            _completed_job(self.store, self.anchor)

    def test_no_rebinding_across_runs_transactions_and_snapshots(self):
        for key in ('tx_id', 'preview_sha256', 'idempotency_key'):
            old = self.tx[key]
            self.tx[key] = 'different'
            with self.assertRaisesRegex(ValueError, 'stack_job_binding'):
                _completed_job(self.store, self.anchor)
            self.tx[key] = old
        self.anchor['snapshot_file_sha256'] = 'replaced'
        with self.assertRaisesRegex(ValueError, 'stack_job_binding'):
            _completed_job(self.store, self.anchor)

    def test_modified_registration_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'register.json'
            path.write_bytes(b'{"samples":{},"samples":{}}')
            with self.assertRaisesRegex(ValueError, 'registration_changed'):
                assess(Path(tmp), path, 'invalid', 'x', None)
            with self.assertRaises(ValueError):
                assess(Path(tmp), path, hashlib.sha256(path.read_bytes()).hexdigest(), 'x', None)


class MeshProbe(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.mesh = Path(temp.name)/'input.msh'
        self.mesh.write_bytes(b'original')
        self.launch = Mock()
        modules = {name: ModuleType(name) for name in ('ansys', 'ansys.fluent', 'ansys.fluent.core')}
        modules['ansys'].fluent = modules['ansys.fluent']
        modules['ansys.fluent'].core = modules['ansys.fluent.core']
        modules['ansys.fluent.core'].launch_fluent = self.launch
        patches = patch.dict(sys.modules, modules)
        patches.start()
        self.addCleanup(patches.stop)

    def test_launch_error_is_not_a_credentials_or_command_dump(self):
        self.launch.side_effect = RuntimeError('sensitive-session-input')
        result = universal.native_mesh_check(self.mesh)
        self.assertEqual(result['overall_verdict'], 'UNKNOWN')
        self.assertEqual(result['reason'], 'fluent_launch_failed')
        self.assertNotIn('sensitive-session-input', json.dumps(result))

    def test_changed_mesh_never_receives_old_quality_receipt(self):
        def replace(*args):
            self.mesh.write_bytes(b'replaced')
            return dict(min_orthogonal_quality=.8, max_skewness=.2, max_aspect_ratio=2.)
        with patch.object(universal, 'capture_mesh_check', return_value={'minimum_volume': 1.}), \
                patch.object(universal, 'quality_reports', side_effect=replace):
            result = universal.native_mesh_check(self.mesh)
        self.assertEqual(result['overall_verdict'], 'UNKNOWN')
        self.assertNotIn('mesh_sha256', result)
        self.launch.return_value.exit.assert_called_once()
