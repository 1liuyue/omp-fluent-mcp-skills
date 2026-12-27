"""External meshing and independent score evidence must belong to the original input."""
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from omp_platform.post.stack_reference import _completed_job, assess_stack, compare_stack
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

    def test_evidence_must_belong_to_same_job_before_opening_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)/'runs/verify'
            (run/'.evidence').mkdir(parents=True)
            (run/'.evidence/state.db').touch()
            self.anchor['spec'] = {'execution': 'regional_solve'}
            self.store.verify_spec_snapshot_integrity.return_value = self.anchor
            target = 'omp_platform.post.stack_reference.'
            with (patch(target+'RunStore', return_value=self.store), patch(target+'verify_live_project'),
                  patch(target+'_verify_stack_inputs'), patch(target+'evidence_check') as check,
                  patch.object(Path, 'read_bytes', side_effect=AssertionError('early disclosure'))):
                pins = dict(answer_sha256='a'*64, step_sha256='b'*64, request_sha256='c'*64)
                check.return_value = {'verdict': 'UNKNOWN'}
                self.assertFalse(assess_stack(run, None, **pins)['answer_opened'])
                check.return_value = {'verdict': 'EVIDENCE-COMPLETE', 'balance': {'source': {'tx_id': 'other'}}}
                with self.assertRaisesRegex(ValueError, 'stack_solution_changed'):
                    assess_stack(run, None, **pins)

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


class PublishedReceipt(unittest.TestCase):
    """Replay the published numerical records, without access to the held-out files."""

    def test_pinned_samples_and_independent_heat_balance(self):
        from tests.test_thermal_stack import contract

        path = Path(__file__).resolve().parents[1]/'docs/rebuild/phase4-blind-receipt.json'
        record = json.loads(path.read_bytes())
        registration, predictions = record['registration'], record['predictions']

        def digest(payload, *, windows=False):
            # The operator wrote CRLF with no trailing newline. The custodian used a final LF.
            raw = json.dumps(payload, indent=2)
            data = raw.replace('\n', '\r\n') if windows else raw+'\n'
            return hashlib.sha256(data.encode()).hexdigest()

        self.assertEqual(digest(registration, windows=True), record['registration_sha256'])
        self.assertEqual(digest(predictions, windows=True), record['predictions_sha256'])
        self.assertEqual(predictions['registered_sha256'], record['registration_sha256'])
        self.assertEqual(predictions['implementation_sha256'], registration['implementation_sha256'])
        self.assertFalse(record['physical_pass_issued'])
        self.assertFalse(record['qualification_promoted'])
        self.assertEqual([r['sample'] for r in predictions['runs']], list(registration['samples']))
        self.assertEqual(len(predictions['runs']), 2)
        # Only the roles and reductions are needed for comparing the published two-layer balances.
        spec, _ = contract()
        for run, request, answer, score in zip(predictions['runs'], record['requests'],
                                               record['public_references'], record['scores'], strict=True):
            with self.subTest(sample=run['sample']):
                pins = registration['samples'][run['sample']]
                self.assertEqual(run['geometry']['input_step'], pins['step'])
                self.assertEqual(run['geometry']['input_request'], pins['request'])
                self.assertEqual(digest(request), pins['request'])
                self.assertEqual(digest(answer), pins['answer'])
                self.assertEqual(score['answer_sha256'], pins['answer'])
                self.assertEqual(score['sample'], run['sample'])
                self.assertEqual(score['registration_sha256'], record['registration_sha256'])
                self.assertEqual(score['snapshot_sha256'], run['snapshot_sha256'])
                self.assertEqual(score['job'], run['meta'])
                self.assertEqual(run['balance']['source']['tx_id'], score['job']['tx_id'])
                self.assertEqual(run['balance']['source']['receipt_sha256'], run['files']['reload-receipt.json'])
                self.assertEqual(run['unresolved'], 0)
                self.assertEqual(run['history'][-1]['decision'], 'converged')
                self.assertEqual(score['verdict'], 'EVIDENCE-COMPLETE')
                resistances = [volume / (answer['area_m2']**2 * material['conductivity_w_m_k'])
                               for volume, material in zip(answer['volumes_m3'], request['materials'], strict=True)]
                heat = (request['hot_k'] - request['cold_k']) / math.fsum(resistances)
                self.assertAlmostEqual(heat, answer['heat_flow_w'], places=10)
                interface = request['hot_k'] - heat * resistances[0]
                self.assertAlmostEqual(interface, answer['interface_temperature_k'], places=10)
                for end, mean in zip(('hot_k', 'cold_k'), answer['mean_temperatures_k'], strict=True):
                    self.assertAlmostEqual((request[end]+interface)/2, mean, places=10)
                checks = compare_stack(spec, run['balance'], answer)
                self.assertEqual(checks, score['checks'])
                self.assertEqual(len(checks), 13)
                self.assertTrue(all(c['ok'] for c in checks.values()))
