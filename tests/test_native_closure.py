"""Real CLI, RunStore, workstation and OS children; only the Fluent SDK is substituted."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil

from omp_platform.jobs.supervision import reserved_workstation_resources
from omp_platform.store import RunStore, RunStoreError
from omp_platform.store._external import local_host
from tests.test_execution_closure import LocalEndpoint
from tests.test_task_admission import TaskProject


class NativeClosure(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.root)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS='2', OMP_FLUENT_MIN_AVAILABLE_RAM_GB='1'))
        self.enterContext(patch('psutil.cpu_count', return_value=8))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)))
        self.children = []
        self.finished = False
        self.launch_error = False
        self.sdk = ModuleType('ansys.fluent.core')
        self.sdk.launch_fluent = self.launch
        fluent = ModuleType('ansys.fluent')
        fluent.core = self.sdk
        ansys = ModuleType('ansys')
        ansys.fluent = fluent
        self.enterContext(patch.dict(sys.modules, {'ansys': ansys, 'ansys.fluent': fluent, 'ansys.fluent.core': self.sdk}))

    def launch(self, **kwargs):
        endpoint = LocalEndpoint()
        self.addCleanup(endpoint.close)
        endpoint.launch(**kwargs)
        self.children.append(endpoint)
        if self.launch_error:
            raise RuntimeError('sensitive-launch-command')
        endpoint.finished = self.finished
        endpoint.exit_error = False
        endpoint.settings = Mock()
        endpoint.transcript = Mock()
        endpoint.transcript.start.side_effect = lambda file_name: Path(file_name).write_text('')
        endpoint.health_check = SimpleNamespace(is_serving=False)
        return endpoint

    def build(self, store):
        cmd = ('mesh-build', store.run_dir)
        digest = self.cli(*cmd)['preview_sha256']
        return self.cli(*cmd, '--task-scope', 'mesh', '--key', 'build', '--preview-sha256', digest, expected=2)

    def test_mesh_failure_cannot_claim_rollback_while_sdk_child_is_alive(self):
        store = self.freeze(self.mesh_project())
        result = self.build(store)
        self.assertEqual(len(self.children), 1)
        self.assertIsNone(self.children[0].proc.poll())
        self.assertEqual(result['status'], 'unknown-interrupted')
        self.assertEqual(result['error']['detail'], 'owned_mesh_exit_unconfirmed')
        reopened = RunStore(store.run_dir)
        self.assertTrue(reopened.has_unresolved_transactions())
        self.assertEqual(reopened.task_usage()['attempts'], 1)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        self.children[0].close()
        reopened.reconcile_execution(reopened.task_usage()['uncertain_attempts'][0])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertTrue(reopened.has_unresolved_transactions())
        self.assertEqual(reopened.native_check_usage()['checks'], 0)

    def test_mesh_launch_exception_keeps_unknown_capacity_and_redacts_command(self):
        store = self.freeze(self.mesh_project())
        self.launch_error = True
        result = self.build(store)
        self.assertEqual(len(self.children), 1)
        self.assertNotIn('sensitive-launch-command', json.dumps(result))
        self.assertEqual(result['status'], 'unknown-interrupted')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        self.assertEqual(RunStore(store.run_dir).task_usage()['state'], 'unproven')

    def test_mesh_rpc_failure_cannot_publish_sdk_credentials(self):
        store = self.freeze(self.mesh_project())
        self.finished = True

        def fail_version(**kwargs):
            endpoint = self.launch(**kwargs)
            endpoint.health_check.is_serving = True
            endpoint.get_fluent_version = Mock(side_effect=RuntimeError('sensitive-server-info'))
            return endpoint

        self.sdk.launch_fluent = fail_version
        result = self.build(store)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertNotIn('sensitive-server-info', json.dumps(result))
        self.assertNotIn('sensitive-server-info', store.list_transactions()[0]['error_json'])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_mesh_failure_with_proven_exit_can_release_capacity(self):
        store = self.freeze(self.mesh_project())
        self.finished = True
        result = self.build(store)
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.children[0].proc.poll(), 0)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertEqual(result['error']['detail'], 'mesh_build_mismatch')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(RunStore(store.run_dir).task_usage()['state'], 'measured')

    def test_bound_doctor_rechecks_worker_claim_against_live_pid_before_reuse(self):
        store = self.freeze(self.project())
        cmd = ('doctor', '--check-license', '--run-dir', store.run_dir)

        def worker(**kwargs):
            child = self.launch()
            pid = child.proc.pid
            proof = dict(local_host(), processes=[dict(pid=pid, process_start=psutil.Process(pid).create_time())])
            return SimpleNamespace(status='completed', elapsed_s=.1, result=dict(status='PROBE_PASS', exit_proof=proof))

        with (patch('omp_fluent_mcp.cli.run_doctor', return_value={'overall': 'OK'}),
              patch('omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch', side_effect=worker)):
            result = self.cli(*cmd, expected=1)['license_probe']
            self.assertEqual(result['status'], 'UNKNOWN')
            self.assertEqual(result['stage'], 'exit')
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
            second = self.cli(*cmd, expected=1)['license_probe']
            self.assertFalse(second['resource_usage']['charged'])
            self.assertEqual(len(self.children), 1)
            reopened = RunStore(store.run_dir)
            self.assertEqual(reopened.task_usage()['uncertain_attempts'], [result['resource_usage']['attempt_id']])
            self.assertEqual(reopened.native_check_usage()['checks'], 1)
            self.children[0].close()
            proof = reopened.reconcile_execution(result['resource_usage']['attempt_id'])
            self.assertEqual(proof['usage'], 'unproven')
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
            self.assertEqual(len(self.children), 1)

    def test_mesh_check_keeps_capacity_until_os_exit_and_reconciliation(self):
        store = self.freeze(self.project())
        mesh = store.run_dir.parent.parent / store.verify_spec_snapshot_integrity()['spec']['source']['rel_path']
        cmd = ('mesh-check', mesh, '--run-dir', store.run_dir)
        with (patch('pyfluent_mcp_compat.universal.capture_mesh_check', return_value={'minimum_volume': 1.}),
              patch('pyfluent_mcp_compat.universal.quality_reports',
                    return_value=dict(min_orthogonal_quality=.8, max_skewness=.2, max_aspect_ratio=2.))):
            result = self.cli(*cmd, expected=1)
            self.assertEqual(result['reason'], 'external_exit_unverified')
            self.assertIsNone(self.children[0].proc.poll())
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
            reopened = RunStore(store.run_dir)
            self.assertEqual(reopened.task_usage()['state'], 'unproven')
            attempt = result['resource_usage']['attempt_id']
            with self.assertRaisesRegex(RunStoreError, 'external_process_alive'):
                reopened.reconcile_execution(attempt)
            self.cli(*cmd, expected=1)
            self.assertEqual(len(self.children), 1)
            self.children[0].close()
            reopened.reconcile_execution(attempt)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
            self.finished = True
            self.assertTrue(self.cli(*cmd)['command_outcome']['met'])
            self.assertEqual(len(self.children), 2)
            self.assertEqual(reopened.task_usage()['attempts'], 2)
            self.assertEqual(reopened.task_usage()['uncertain_attempts'], [attempt])
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_reopen_partial_launch_is_redacted_and_blocks_later_launch(self):
        store = self.freeze(self.project())
        case, data = (store.run_dir / 'setup' / name for name in ('trial.cas.h5', 'trial.dat.h5'))
        case.write_bytes(b'case')
        data.write_bytes(b'data')
        cmd = ('reopen-check', case, data, '--run-dir', store.run_dir)
        self.launch_error = True
        result = self.cli(*cmd, expected=1)
        self.assertNotIn('sensitive-launch-command', json.dumps(result))
        self.assertIsNone(self.children[0].proc.poll())
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        self.cli(*cmd, expected=1)
        self.assertEqual(len(self.children), 1)
        reopened = RunStore(store.run_dir)
        self.assertEqual(reopened.task_usage()['attempts'], 1)
        with self.assertRaisesRegex(RunStoreError, 'external_identity_unverified'):
            reopened.reconcile_execution(result['resource_usage']['attempt_id'])

    def test_standalone_reopen_does_not_release_a_live_process(self):
        case, data = self.root / 'trial.cas.h5', self.root / 'trial.dat.h5'
        case.write_bytes(b'case')
        data.write_bytes(b'data')
        with patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS='1'):
            result = self.cli('reopen-check', case, data, expected=1)
            self.assertEqual(result['reason'], 'external_exit_unverified')
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
            self.assertEqual(self.cli('reopen-check', case, data, expected=1)['reason'], 'workstation_busy')
            self.assertEqual(len(self.children), 1)
            self.children[0].close()
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
            self.finished = True
            self.assertTrue(self.cli('reopen-check', case, data)['reloaded'])
            self.assertEqual(len(self.children), 2)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
