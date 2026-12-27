"""The paired VOF driver cannot start a single unapproved or mismatched sibling."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts import run_vof_pressure_pair as runner
from tests.test_vof_static import stationary
from tests.test_vof import compile_demo


class PressurePair(unittest.TestCase):
    def setUp(self):
        self.runs = {mode: Path(mode) / 'runs' / mode for mode in runner.MODES}
        self.checks = {mode: dict(approved=True, transactions=0, spec_sha256=mode,
                                   budget=dict(would_pass_admission=True, effective_available_ram_gb=5.,
                                               admission_floor_gb=2.3)) for mode in runner.MODES}

    def test_pair_must_only_differ_in_initial_pressure(self):
        specs = {mode: compile_demo(stationary(mode))[0] for mode in runner.MODES}
        for spec in specs.values():
            spec['resource_limits']['max_cores'] = 2
        runner.validate_pair(specs)
        specs['zero']['vof']['static_initialization']['sst_reference_velocity_m_s'] *= 2
        with self.assertRaisesRegex(ValueError, 'differ only'):
            runner.validate_pair(specs)

    def test_both_runs_need_independent_approval_and_shared_budget(self):
        store = Mock()
        for method in (None, 'oob-cli', 'oob-tty', 'oob-hmac-token'):
            grant = dict(approval_method=method, scope='write-approved', allow_actions=['solve', 'qualify'])
            store.get_active_grant.return_value = grant
            self.assertEqual(runner.authorized(store), method in ('oob-tty', 'oob-hmac-token'))
            grant['allow_actions'].remove('qualify')
            self.assertFalse(runner.authorized(store))
        with patch.object(runner, 'inspect_pair', return_value=self.checks), patch.object(runner, 'run_stage') as stage:
            self.assertEqual(runner.run_pair(self.runs)['status'], 'ready')
            self.checks['zero']['approved'] = False
            self.assertIn('independent_grant_required', runner.run_pair(self.runs, True)['blockers'])
            self.checks['zero']['approved'] = True
            self.checks['hydrostatic']['budget']['effective_available_ram_gb'] = 4.
            self.assertIn('paired_host_budget', runner.run_pair(self.runs, True)['blockers'])
            self.checks['zero']['transactions'] = 1
            self.assertIn('nonempty_run_requires_review', runner.run_pair(self.runs, True)['blockers'])
            stage.assert_not_called()

    def test_batch_never_starts_when_one_preparation_fails(self):
        ok = {mode: dict(status='committed') for mode in runner.MODES}
        partial = dict(ok, hydrostatic=dict(status='blocked'))
        with patch.object(runner, 'inspect_pair', return_value=self.checks), \
                patch.object(runner, 'run_stage', side_effect=[ok, partial]) as stage:
            result = runner.run_pair(self.runs, True)
        self.assertEqual(result['blockers'], ['prepare_vof'])
        self.assertEqual([call.args[2] for call in stage.call_args_list], list(runner.STAGES[:2]))

    def test_wait_requires_external_grants_and_idle_host_then_launches_only_once(self):
        from copy import deepcopy
        missing = deepcopy(self.checks)
        missing['zero']['approved'] = False
        with patch.object(runner, 'inspect_pair', side_effect=[missing, self.checks, self.checks]), \
                patch.object(runner, 'solver_occupancy', side_effect=[4, 4, 0]), \
                patch.object(runner, 'request_missing', return_value={'zero': 'pending'}) as request, \
                patch.object(runner.time, 'sleep') as sleep, \
                patch.object(runner, 'run_pair', return_value={'status': 'done'}) as launch:
            states = []
            result = runner.wait_for_pair(self.runs, 60, propose=True, notify=states.append)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(sleep.call_count, 2)
        request.assert_called_once()
        launch.assert_called_once_with(self.runs, execute=True, expected=dict(zero='zero', hydrostatic='hydrostatic'))
        self.assertIn('independent_grant_required', states[0]['blockers'])
        self.assertEqual(states[1]['blockers'], ['workstation_busy'])

    def test_wait_fails_closed_on_timeout_or_spec_change(self):
        from copy import deepcopy
        changed = deepcopy(self.checks)
        changed['hydrostatic']['spec_sha256'] = 'changed'
        with patch.object(runner, 'inspect_pair', side_effect=[self.checks, self.checks, changed]), \
                patch.object(runner, 'solver_occupancy', return_value=4), \
                patch.object(runner.time, 'sleep'), patch.object(runner, 'run_pair') as launch:
            with patch.object(runner.time, 'monotonic', side_effect=[0., 62.]):
                self.assertIn('wait_expired', runner.wait_for_pair(self.runs, 60)['blockers'])
            self.assertIn('changed_pair', runner.wait_for_pair(self.runs, 60)['blockers'])
            launch.assert_not_called()

    def test_proposal_never_activates_or_prints_challenge(self):
        self.checks['hydrostatic']['approved'] = False
        with patch.object(runner, 'OmpMcpServer') as factory:
            call = factory.return_value.call_tool
            call.side_effect = [dict(status='ok'), dict(status='pending-human', grant_id='new', challenge_nonce='private')]
            requested = runner.request_missing(self.runs, self.checks)
            self.assertEqual(requested, dict(hydrostatic='new'))
            self.assertEqual([x.args[0] for x in call.call_args_list], ['set_workflow_phase', 'grant_manage'])
            call.assert_called_with('grant_manage', dict(run_dir=str(self.runs['hydrostatic']),
                                         action='propose', scope='write-approved', allow_actions=['solve', 'qualify']))

    def test_broken_barrier_prevents_commit_and_disconnects_owned_session(self):
        store, server = Mock(), Mock()
        store.list_transactions.return_value = []
        server.backend.connected = True
        server.call_tool.side_effect = [
            dict(status='ok'), dict(status='ok', cores=2, processor_count=2, connected=True),
            dict(status='preview', context=dict(session=dict(cores=2)), preview_sha256='ab'),
            dict(status='ok', exited=True)]
        barrier = Mock()
        barrier.wait.side_effect = RuntimeError('sibling failed')
        with patch.object(runner, 'RunStore', return_value=store), patch.object(runner, 'authorized', return_value=True), \
                patch.object(runner, 'verified_spec', return_value=dict(spec_sha256='zero')), \
                patch.object(runner, 'OmpMcpServer', return_value=server):
            with self.assertRaisesRegex(RuntimeError, 'sibling failed'):
                runner._transaction(self.runs['zero'], self.checks['zero'], 'initialize_vof', barrier)
        self.assertEqual([c.args[0] for c in server.call_tool.call_args_list],
                         ['set_workflow_phase', 'connect', 'cfd_transaction', 'disconnect'])
        self.assertTrue(server.call_tool.call_args_list[2].args[1]['dry_run'])
