"""L2/L3 MCP behavior at the public dispatcher, backed by isolated Run ledgers."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from omp_platform.project import init_project_run
from omp_platform.store import RunStore
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project
from tests._host_receipts import host_matrix
from tests.test_execution_closure import Endpoint


class _McpCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        from tests.workstation import isolated_workstation
        self.enterContext(isolated_workstation(self.root))

    def call(self, tool, **args):
        return self.server.call_tool(tool, dict(args, run_dir=str(self.store.run_dir)))

    def grant(self, *actions):
        return self.store.get_active_grant()


class SolveContract(_McpCase):
    def setUp(self):
        super().setUp()
        self.store = RunStore(self.root)
        self.store.init_run(decision='solve contract')
        self.server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        self.call('set_workflow_phase', layer='solve')

    def test_manual_actions_are_solve_control_previews_not_executions(self):
        self.grant('solve')
        for action, patch in (('initialize', {'initialize': 'hybrid'}), ('hybrid_initialize', {'initialize': 'hybrid'}),
                              ('standard_initialize', {'initialize': 'standard'}), ('save_reload', {'save_reload': True})):
            with self.subTest(action=action):
                result = self.call('solve_control', action=action)
                self.assertEqual((result['status'], result['patch']), ('preview', patch))
                self.assertEqual(result['command_outcome']['contract'], 'solve_control')
                self.assertIn('cfd_transaction', result['next_step'])
                self.assertEqual(result['preview_sha256'],
                                 self.call('cfd_transaction', patch=patch, dry_run=True)['preview_sha256'])
        self.assertFalse(self.server.backend.connected)
        self.assertFalse(self.store.list_transactions())
        self.assertFalse(self.store.list_artifacts())

    def test_disconnected_writes_never_create_failed_transactions_or_stop_receipts(self):
        patch = {'iterations': 4}
        preview = self.call('cfd_transaction', dry_run=True, patch=patch)
        request = dict(patch=patch, idempotency_key='write', preview_sha256=preview['preview_sha256'])
        for tool, args, code in (('cfd_transaction', request, 'not_connected'),
                                 ('solve_control', dict(action='checkpoint'), 'not_connected'),
                                 ('solve_control', dict(action='interrupt'), 'no_owned_session')):
            with self.subTest(tool=tool, args=args):
                denied = self.call(tool, **args)
                self.assertEqual(denied.get('error_code'), code, denied.get('status'))
                self.assertTrue(denied['next_step'])
        self.assertFalse(self.store.list_transactions())
        self.assertIsNone(self.store.task_status()['stop'])
        self.assertEqual(self.call('connect')['status'], 'ok')
        committed = self.call('cfd_transaction', **request)
        self.assertEqual(committed['status'], 'committed')
        self.assertEqual(self.server.backend.read_state()['iterations'], 4)
        self.assertTrue(self.call('cfd_transaction', **request)['duplicate'])
        changed = self.call('cfd_transaction', dry_run=True, patch={'iterations': 5})
        conflict = self.call('cfd_transaction', idempotency_key='write', patch=changed['patch'],
                             preview_sha256=changed['preview_sha256'])
        self.assertEqual(conflict['error_code'], 'idempotency_conflict')
        self.assertIn('run_status', conflict['next_step'])
        self.assertEqual(len(self.store.list_transactions()), 1)
        self.assertEqual(self.server.backend.read_state()['iterations'], 4)

    def test_interrupt_stops_new_writes_without_rewriting_previous_commit(self):
        self.grant('solve')
        self.call('connect')
        preview = self.call('cfd_transaction', dry_run=True, patch={'iterations': 2})
        request = dict(patch=preview['patch'], preview_sha256=preview['preview_sha256'])
        first = self.call('cfd_transaction', idempotency_key='first', **request)
        self.assertEqual(first['status'], 'committed')
        self.assertTrue(self.call('solve_control', action='checkpoint')['checkpoint_ref'])
        self.assertTrue(self.call('solve_control', action='interrupt')['interrupted'])
        self.assertTrue(self.store.task_status()['stop'])
        replay = self.call('cfd_transaction', idempotency_key='first', **request)
        self.assertEqual((replay['tx_id'], replay['duplicate']), (first['tx_id'], True))
        for tool, args in (('solve_control', dict(action='checkpoint')),
                           ('cfd_transaction', dict(request, idempotency_key='second'))):
            with self.subTest(tool=tool):
                denied = self.call(tool, **args)
                self.assertIn(denied.get('error_code'), ('task_stopped', 'permission_denied'), denied)
        self.assertEqual(len(self.store.list_transactions()), 1)

    def test_unbound_simulator_cannot_interrupt_an_arbitrary_run(self):
        self.grant('solve')
        self.assertEqual(self.server.call_tool('connect', {})['status'], 'ok')
        result = self.call('solve_control', action='interrupt')
        self.assertEqual(result['error_code'], 'no_owned_session')
        self.assertNotIn('interrupted', self.server.backend.read_state())
        self.assertIsNone(self.store.task_status()['stop'])

    def test_area_registration_requires_mesh_layer_but_no_connection(self):
        request = dict(patch={'register_boundary_areas': True}, boundary_areas={'inlet': .125})
        self.assertEqual(self.call('cfd_transaction', dry_run=True, **request)['suggested_layer'], 'mesh')
        self.call('set_workflow_phase', layer='mesh')
        preview = self.call('cfd_transaction', dry_run=True, **request)
        self.assertEqual(preview['status'], 'preview')
        self.assertIsNone(self.store.get_boundary_areas())
        request.update(preview_sha256=preview['preview_sha256'], idempotency_key='areas')
        self.assertEqual(self.call('cfd_transaction', **request)['status'], 'committed')
        self.assertEqual(self.store.get_boundary_areas(), {'inlet': .125})
        self.assertFalse(self.server.backend.connected)

    def test_diagnosis_uses_ledger_not_advisory_availability_for_unresolved_work(self):
        self.call('set_workflow_phase', layer='post')
        tx, _ = self.store.begin_transaction(idempotency_key='busy', layer='solve', preview_sha256='P', request={})
        args = dict(symptom='stagnation', current_residual=.1, proposed_changes={'urf_pressure': .25},
                    has_valid_checkpoint=True)
        for state, route in (('pending', 'monitor_pending'), ('unknown-interrupted', 'reconcile_out_of_band')):
            if state != 'pending':
                self.store.finalize_transaction(tx_id=tx['tx_id'], status=state)
            before = self.store.list_transactions()
            with self.subTest(state=state):
                result = self.call('recovery_diagnose', **args)
                self.assertEqual(result['memory']['next_step'], route)
                self.assertEqual(result['reason'], 'unresolved_transaction')
            with self.subTest(state=state, memory='unavailable'), patch(
                    'omp_platform.memory.incidents.open_memory', side_effect=OSError('unavailable')):
                result = self.call('recovery_diagnose', **args)
                self.assertEqual(result['memory']['status'], 'unavailable')
                self.assertEqual(result['action'], 'review_only')
                self.assertEqual(result['memory']['next_step'], route)
                self.assertFalse(result['persisted'])
            self.assertEqual(self.store.list_transactions(), before)
            self.assertIsNone(self.store.get_recovery_state())

    def test_diagnosis_never_spends_attempts_or_changes_halt_state(self):
        self.call('set_workflow_phase', layer='mesh')
        for symptom in ('negative_cell_volume', 'nan_or_inf', 'license_lost',
                        'mesh_topology_corrupt', 'physics_assumption_change'):
            result = self.call('recovery_diagnose', symptom=symptom)
            self.assertEqual((result['action'], result['verdict']), ('halt_hard_boundary', 'BLOCKED'))
            self.assertFalse(result['persisted'])
        proposal = dict(symptom='slow_convergence', current_residual=.01, proposed_changes={'urf_pressure': .25})
        for change, action in ((dict(current_residual=-.1), 'halt_hard_boundary'),
                               (dict(has_valid_checkpoint=False), 'halt_no_checkpoint'),
                               (dict(proposed_action='relax_acceptance_criteria'), 'reject_forbidden_action'),
                               (dict(proposed_changes={'urf_pressure': .2, 'urf_momentum': .3}),
                                'reject_multi_variable_change'),
                               ({}, 'apply_single_variable_recovery')):
            result = self.call('recovery_diagnose', **dict(proposal, **change))
            self.assertEqual(result['action'], action)
            self.assertEqual(result['remaining_attempts'], 3)
            self.assertFalse(result['persisted'])
        self.assertIsNone(self.store.get_recovery_state())
        self.assertFalse(self.store.list_transactions())

    def test_owned_interrupt_after_revocation_cannot_unfreeze_unknown_writes(self):
        self.grant('solve')
        self.call('connect')
        preview = self.call('cfd_transaction', dry_run=True, patch={'iterations': 6})
        request = dict(patch=preview['patch'], idempotency_key='interrupted', preview_sha256=preview['preview_sha256'])
        crashed = self.call('cfd_transaction', **request, simulate_crash_after_apply=True)
        self.assertEqual(crashed['status'], 'unknown-interrupted')
        self.assertEqual(self.call('cfd_transaction', **request)['error_code'], 'writes_frozen_interrupted')
        self.store.revoke_active_grant()
        before = self.store.list_transactions()
        self.assertEqual(self.call('solve_control', action='checkpoint')['error_code'], 'permission_denied')
        self.assertTrue(self.call('solve_control', action='interrupt')['interrupted'])
        self.assertIsNone(self.store.get_active_grant())
        self.assertEqual(self.store.list_transactions(), before)
        self.assertEqual(self.store.has_unresolved_transactions()[0]['tx_id'], crashed['tx_id'])

    def test_autonomous_recover_tx_unfreezes_unknown_interrupted(self):
        tx, _ = self.store.begin_transaction(idempotency_key='uncertain', layer='solve',
                                             preview_sha256='P', request={})
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted')
        res = self.call('recover_tx', tx_id=tx['tx_id'], resolution='mark-aborted', operator='autonomous-agent')
        self.assertEqual(res['status'], 'ok', res)
        self.assertEqual(res['resolution'], 'mark-aborted')
        self.assertFalse(self.store.has_unresolved_transactions())


class JobControls(_McpCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))
        project = prepare_synthetic_project(self.root, '01-mixing-elbow')
        self.store = RunStore(init_project_run(project, decision='queue contract')['run_dir'])
        self.enterContext(patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', side_effect=host_matrix))
        self.endpoint = Endpoint()
        self.server = OmpMcpServer(backend=PyFluentBackend(launcher=self.endpoint.launch), allowed_roots=[self.root])
        self.call('set_workflow_phase', layer='solve')
        self.grant('solve', 'deliver', 'qualify')

    def control(self, action):
        return self.call('solve_control', action=action)

    def test_connected_backend_is_not_an_idle_queue(self):
        self.addCleanup(self.server.call_tool, 'disconnect')
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)))
        self.enterContext(patch('psutil.cpu_count', return_value=8))
        self.assertEqual(self.call('connect')['status'], 'ok')
        for action in ('submit', 'retry'):
            denied = self.control(action)
            self.assertEqual(denied.get('error_code'), 'idle_live_backend_required', denied.get('message'))
            self.assertIn('idle', denied['next_step'])
            self.assertTrue(self.server.backend.connected)
        self.assertEqual(self.server.call_tool('disconnect')['error_code'], 'session_exit_not_verified')
        held = self.store.external_holds()
        self.assertEqual(held[0]['state'], 'unverified')
        self.assertEqual(self.control('submit')['error_code'], 'external_exit_unverified')
        self.assertEqual(self.store.external_holds(), held)
        self.assertEqual(self.endpoint.calls, 1)
        self.assertIsNone(self.store.get_kv('solve_job'))
        self.assertFalse(self.store.list_transactions())

    def test_client_cannot_commit_in_place_of_a_queued_worker(self):
        preview = self.call('cfd_transaction', dry_run=True, patch={'solve_spec': True})
        request = dict(patch=preview['patch'], idempotency_key='direct', preview_sha256=preview['preview_sha256'])
        self.assertEqual(self.call('cfd_transaction', **request)['error_code'], 'not_connected')
        queued = self.control('submit')['job']
        denied = self.call('cfd_transaction', **request)
        self.assertEqual(denied['error_code'], 'run_reserved_for_job')
        self.assertIn('solve_monitor', denied['next_step'])
        self.assertEqual(self.store.get_kv('solve_job'), queued)
        self.assertFalse(self.store.list_transactions())
        self.assertFalse(self.server.backend.connected)

    def test_idle_submission_reuses_job_and_retry_waits_for_exited_owner(self):
        preview = self.call('cfd_transaction', dry_run=True, patch={'solve_spec': True})
        submitted = self.control('submit')
        self.assertEqual(submitted['job']['preview_sha256'], preview['preview_sha256'])
        self.assertEqual(submitted['job']['state'], 'queued')
        self.assertEqual(self.control('submit')['job'], submitted['job'])
        key = submitted['job']['job_id']
        self.store.transition_solve_job(key, 'claim', worker='worker')
        blocked = self.store.transition_solve_job(key, 'blocked', worker='worker', detail='preflight')
        retry = self.control('retry')
        self.assertEqual(retry['error_code'], 'previous_worker_alive')
        self.assertIn('solve_monitor', retry['next_step'])
        self.assertFalse(retry['command_outcome']['met'])
        self.assertEqual(self.store.get_kv('solve_job'), blocked)
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(blocked['pid'])):
            requeued = self.control('retry')
        self.assertTrue(requeued['command_outcome']['met'], requeued.get('error_code'))
        self.assertEqual((requeued['job']['job_id'], requeued['job']['state']), (key, 'queued'))
        self.assertFalse(self.server.backend.connected)
        self.assertEqual(self.endpoint.calls, 0)
        self.assertEqual(self.store.task_usage()['attempts'], 0)
        self.assertFalse(self.store.list_transactions())

    def test_control_refusals_identify_missing_job_and_invalid_transition(self):
        for action in ('pause', 'resume', 'retry'):
            with self.subTest(action=action):
                result = self.control(action)
                self.assertEqual(result['error_code'], 'job_required')
                self.assertIn('solve_monitor', result['next_step'])
        queued = self.control('submit')['job']
        denied = self.control('resume')
        self.assertEqual(denied['error_code'], 'invalid_job_transition')
        self.assertIn('solve_monitor', denied['next_step'])
        self.assertEqual(self.store.get_kv('solve_job'), queued)
        self.assertEqual(self.control('pause')['job']['state'], 'paused')
        self.assertEqual(self.control('resume')['job']['state'], 'queued')
        self.store.revoke_active_grant()
        self.assertEqual(self.control('interrupt')['job']['state'], 'blocked')
        self.assertIsNone(self.store.get_active_grant())
        self.assertFalse(self.server.backend.connected)

    def test_pending_allows_lease_pause_not_new_writes_unknown_allows_only_stop(self):
        queued = self.control('submit')['job']
        key = queued['job_id']
        owner = self.store.transition_solve_job(key, 'claim', worker='worker')
        tx, _ = self.store.begin_transaction(idempotency_key=key, layer='solve', request={}, worker='worker',
                                             preview_sha256=queued['preview_sha256'])
        self.assertEqual(self.control('pause')['job']['state'], 'paused')
        self.assertEqual(self.control('resume')['job']['state'], 'running')
        for action in ('checkpoint', 'submit', 'retry'):
            self.assertEqual(self.control(action)['error_code'], 'writes_frozen_interrupted')
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted')
        self.assertEqual(self.control('pause')['error_code'], 'writes_frozen_interrupted')
        self.store.revoke_active_grant()
        for action in ('checkpoint', 'submit', 'retry', 'resume', 'initialize'):
            self.assertEqual(self.control(action)['error_code'], 'permission_denied')
        stopped = self.control('interrupt')['job']
        self.assertEqual(stopped['state'], 'interrupting')
        for field in ('grant_id', 'worker', 'generation', 'lease_until'):
            self.assertEqual(stopped[field], owner[field])
        self.assertEqual(self.store.has_unresolved_transactions()[0]['status'], 'unknown-interrupted')
        self.assertFalse(self.server.backend.connected)
