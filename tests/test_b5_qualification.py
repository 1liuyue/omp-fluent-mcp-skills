"""Plan qualifications using host files, isolated SDK discovery and real task admission."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.qualification import evaluate_operations, verify_profile
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.profile import capability_matrix, generate_profile
from tests._demo_fixtures import load_synthetic_spec, prepare_synthetic_project


class OperationQualification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, AWP_ROOT242=str(self.root),
                                     OMP_FLUENT_ALLOWED_ROOTS=str(self.root),
                                     OMP_FLUENT_CONFIG=str(self.root / 'config.toml'),
                                     OMP_FLUENT_REQUIRE_TTY='', OMP_FLUENT_STRICT_OOB='',
                                     OMP_FLUENT_APPROVAL_SECRET='', OMP_FLUENT_REQUIRE_HMAC_TTL=''))
        self.enterContext(patch('pyfluent_mcp_compat.profile._detect_pyfluent_version', return_value='0.44.0'))
        self.lock = self.root / 'profile-lock.json'
        self.enterContext(patch('omp_fluent_mcp.cli_ops.DEFAULT_PROFILE', self.lock))
        self.tools = self.root / 'expected-tools.json'
        self.tools.write_text('{}')
        self.profile()

    def profile(self, service_pack=0):
        generate_profile(self.root, expected_tools_path=self.tools, build_id='offline', service_pack=service_pack)

    def evidence(self, rows, **changes):
        receipt = dict(profile_sha256=sha256_file(self.lock), build_id='offline', pyfluent_version='0.44.0',
                       operations=rows)
        receipt.update(changes)
        (self.root / 'operation-evidence.json').write_text(json.dumps(receipt))

    def matrix(self, mode='solver'):
        return capability_matrix(self.lock, dimension=3, mode=mode, backend_status='available')

    @staticmethod
    def verified(name, **kwargs):
        return dict(operation=name, dimension=3, mode='solver', live_solve=True, readback_verified=True,
                    tested_utc='2026-01-01', run_id='qualification-run', **kwargs)

    @staticmethod
    def plan(*, patch=None, initial=None, recovery=None):
        raw = load_synthetic_spec('04-species-transport')
        if initial:
            raw['solution']['initial_relaxation'] = initial
        if recovery:
            raw['solution']['stages'][0]['monitor']['recovery'] = recovery
        spec, _ = normalize_project(raw)
        return compile_transaction_plan(spec, patch or {'solve_spec': True}, registered_source='test.msh')

    def cli(self, store, expected):
        from omp_fluent_mcp.cli_ops import admit_task
        try:
            res = admit_task(store.run_dir, operation='solve')
            self.assertEqual(0, expected, res)
            return res
        except RunStoreError as exc:
            self.assertEqual(1, expected, str(exc))
            return {'status': 'error', 'message': str(exc)}

    def test_cli_rejects_non_sp0_or_mismatched_receipt_before_authorization(self):
        project = prepare_synthetic_project(self.root, '04-species-transport')
        store = RunStore(init_project_run(project, decision='solve offline')['run_dir'])
        for reason in ('service_pack', 'profile_sha256_mismatch', 'operation_evidence_invalid'):
            with self.subTest(reason=reason):
                self.profile(5 if reason == 'service_pack' else 0)
                if reason == 'profile_sha256_mismatch':
                    self.evidence([], profile_sha256='1' * 64)
                elif reason == 'operation_evidence_invalid':
                    self.evidence([{}])
                result = self.cli(store, 1)
                self.assertIn('operation_not_verified:' + reason, result['message'])
                self.assertIsNone(store.get_kv('solve_job'))

    def test_solver_and_mesh_require_matching_explicit_host_identity(self):
        for mode in ('solver', 'meshing'):
            matrix = self.matrix(mode)
            for key, value in (('dimension', 2), ('dimension', 3.0), ('mode', 'invalid'), ('service_pack', False),
                               ('product_version', '25.1.0'), ('build_id', 'unknown'), ('profile_sha256', 'x' * 64),
                               ('pyfluent_version', 'unavailable'), ('profile_status', 'profile_lock_missing')):
                with self.subTest(mode=mode, key=key), self.assertRaisesRegex(RunStoreError, 'operation_not_verified:'):
                    verify_profile(dict(matrix, **{key: value}), dimension=3, mode=mode)

    def test_required_receipts_bind_preview_but_not_clocks_or_unrelated_rows(self):
        self.evidence([self.verified('load_mesh', tx_id='tx-A', receipt_sha256='a' * 64),
                       self.verified('setup_energy'), self.verified('save_verify')])
        matrix = self.matrix()
        plan = self.plan()
        decision = evaluate_operations(plan, matrix, dimension=3)
        self.assertTrue(decision.trial)
        self.assertEqual(decision.missing, ('configure_flow', 'initialize', 'setup_numerics', 'solve_stage', 'verify_species'))
        bound = decision.capabilities
        rows = {row['operation']: row for row in bound['operations']}
        self.assertEqual(rows['load_mesh']['tx_id'], 'tx-A')
        self.assertEqual(rows['load_mesh']['receipt_sha256'], 'a' * 64)
        self.assertNotIn('tx_id', rows['save_verify'])
        self.assertNotIn('setup_energy', rows)
        self.assertNotIn('last_tested_utc', rows['load_mesh'])
        rows['load_mesh']['evidence'] = 'mutated'
        self.assertNotEqual(bound, decision.capabilities)
        matrix['operations'].reverse()
        for row in matrix['operations']:
            row['last_tested_utc'] = '2026-12-03'
            if row['operation'] == 'setup_energy':
                row['evidence'] = 'another-run'
        self.assertEqual(decision, evaluate_operations(plan, matrix, dimension=3))
        load = next(row for row in matrix['operations'] if row['operation'] == 'load_mesh')
        load['receipt_sha256'] = 'b' * 64
        self.assertNotEqual(decision.capabilities, evaluate_operations(plan, matrix, dimension=3).capabilities)
        with self.assertRaises(AttributeError):
            decision.missing = ()

    def test_only_declared_not_absent_unavailable_or_contradictory_can_be_tried(self):
        plan = self.plan()
        self.evidence([self.verified('load_mesh')])
        matrix = self.matrix()
        load = next(row for row in matrix['operations'] if row['operation'] == 'load_mesh')
        others = [row for row in matrix['operations'] if row is not load]
        unavailable = dict(load, state='unavailable', available=False, evidence=None)
        for rows, error in (([], 'not_verified'), ([load, load], 'not_verified'), ([unavailable], 'unavailable'),
                            ([dict(load, state='declared_offline')], 'not_verified'),
                            ([dict(load, dimension=2)], 'not_verified'), ([dict(load, mode='meshing')], 'not_verified'),
                            ([dict(load, evidence='')], 'not_verified'), ([dict(load, available=False)], 'not_verified'),
                            ([dict(load, last_tested_version='old')], 'not_verified'),
                            ([dict(load, service_pack=False)], 'not_verified'),
                            ([dict(load, readback_verified=False)], 'not_verified'),
                            ([dict(load, live_solve=False)], 'not_verified')):
            with self.subTest(rows=rows), self.assertRaisesRegex(RunStoreError, 'operation_' + error + ':load_mesh'):
                evaluate_operations(plan, dict(matrix, operations=others + rows), dimension=3)
        with self.assertRaisesRegex(RunStoreError, 'operation_not_verified:dimension'):
            evaluate_operations(plan, dict(matrix, dimension=2), dimension=2)
        manual = self.plan(patch={'initialize': 'hybrid'})
        with self.assertRaisesRegex(RunStoreError, 'operation_not_verified:initialize'):
            evaluate_operations(manual, matrix, dimension=3)

    def test_capability_snapshot_cannot_pollute_subsequent_profile_reads(self):
        def supported_inputs():
            return next(r['values'] for r in self.matrix()['operations'] if r['operation'] == 'load_mesh')

        values = supported_inputs()
        self.addCleanup(values.__setitem__, slice(None), list(values))
        values.clear()
        self.assertEqual(supported_inputs(), ['.msh', '.msh.h5'])

    def test_regional_setup_trials_cover_only_load_and_setup(self):
        raw = load_synthetic_spec('02-conjugate-heat-transfer')
        raw['execution'] = 'regional_setup'
        del raw['solution']
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {'regional_setup': True}, registered_source='test.msh')
        decision = evaluate_operations(plan, self.matrix(), dimension=3)
        self.assertEqual(decision.missing, ('load_mesh', 'regional_setup'))
        self.evidence([dict(self.verified('regional_setup'), readback_verified=False)])
        with self.assertRaisesRegex(RunStoreError, 'operation_unavailable:regional_setup'):
            evaluate_operations(plan, self.matrix(), dimension=3)

    def test_only_initial_setting_can_trial_an_unverified_factor(self):
        change = {'urf_pressure': .2}
        initial = self.plan(initial=change)
        manual = self.plan(patch={'recovery': dict(symptom='stagnation', current_residual=.1, proposed_changes=change)})
        base = [self.verified(op.op_type) for op in self.plan().ops]
        for coupling, parameters in ((None, None), ('SIMPLEC', change), ('SIMPLE', {'urf_pressure': .3}),
                                     ('SIMPLE', {'urf_momentum': .2})):
            with self.subTest(coupling=coupling, parameters=parameters):
                rows = [self.verified('set_relaxation', coupling=coupling, parameters=parameters)] if coupling else []
                self.evidence(base + rows)
                matrix = self.matrix()
                self.assertEqual(evaluate_operations(initial, matrix, dimension=3).missing, ('set_relaxation',))
                with self.assertRaisesRegex(RunStoreError, 'operation_not_verified:set_relaxation'):
                    evaluate_operations(manual, matrix, dimension=3)
        self.evidence(base + [self.verified('set_relaxation', coupling='SIMPLE', parameters=change)])
        for plan in (initial, manual):
            self.assertFalse(evaluate_operations(plan, self.matrix(), dimension=3).trial)

    def test_every_monitor_step_requires_live_exact_receipts_outside_trial(self):
        change = {'urf_pressure': .2}
        monitored = self.plan(recovery=[change])
        with self.assertRaisesRegex(RunStoreError, 'recovery_operation_not_verified'):
            evaluate_operations(monitored, self.matrix(), dimension=3)
        self.evidence([self.verified('set_relaxation', coupling='SIMPLE', parameters=change)])
        matrix = self.matrix()
        decision = evaluate_operations(monitored, matrix, dimension=3)
        self.assertTrue(decision.trial)
        self.assertNotIn('set_relaxation', decision.missing)
        rows = {row['operation']: row for row in decision.capabilities['operations']}
        self.assertEqual(rows['set_relaxation']['values']['parameters'], change)
        for plan in (self.plan(recovery=[change, {'urf_pressure': .3}]),
                     self.plan(initial=change, recovery=[{'urf_momentum': .2}])):
            with self.assertRaisesRegex(RunStoreError, 'recovery_operation_not_verified'):
                evaluate_operations(plan, matrix, dimension=3)
        adjustment = next(r for r in matrix['operations'] if r['operation'] == 'set_relaxation')
        adjustment.update(available=False, state='declared_offline', evidence=None)
        with self.assertRaisesRegex(RunStoreError, 'recovery_operation_not_verified'):
            evaluate_operations(monitored, matrix, dimension=3)

    def test_a_verified_factor_does_not_override_the_actual_planned_coupling(self):
        from omp_platform.tx.ir_types import CompiledTransactionPlan, PatchOp

        change = {'urf_pressure': .2}
        plan = self.plan(recovery=[change])
        self.evidence([self.verified('set_relaxation', coupling='SIMPLE', parameters=change)])
        altered = tuple(PatchOp(op.op_type, op.order, dict(op.params, coupling='SIMPLEC'))
                        if op.op_type == 'setup_numerics' else op for op in plan.ops)
        conflict = CompiledTransactionPlan(plan.spec_ir, plan.normalized_patch, altered, plan.expected_readback,
                                           plan.precheck, plan.boundary_areas)
        with self.assertRaisesRegex(RunStoreError, 'recovery_operation_not_verified'):
            evaluate_operations(conflict, self.matrix(), dimension=3)

    def test_cli_initial_factor_is_not_itself_a_recovery_grant(self):
        project = prepare_synthetic_project(self.root, '04-species-transport')
        path = project / 'project.json'
        raw = json.loads(path.read_bytes())
        change = {'urf_pressure': .2}
        raw['solution']['initial_relaxation'] = change
        path.write_text(json.dumps(raw), encoding='utf-8')
        base = [self.verified(op.op_type) for op in self.plan().ops]
        self.evidence(base)
        trial = RunStore(init_project_run(project, run_id='trial', decision='initialize')['run_dir'])
        self.assertEqual(set(self.cli(trial, 0)['allow_actions']), {'solve', 'qualify', 'deliver'})
        self.evidence(base + [self.verified('set_relaxation', coupling='SIMPLE', parameters=change)])
        proven = RunStore(init_project_run(project, run_id='proven', decision='initialize')['run_dir'])
        self.assertEqual(set(self.cli(proven, 0)['allow_actions']), {'solve', 'deliver'})

    def test_cli_cannot_grant_recovery_on_unmatched_parameters_even_for_a_trial(self):
        project = prepare_synthetic_project(self.root, '04-species-transport')
        path = project / 'project.json'
        raw = json.loads(path.read_bytes())
        raw['solution']['stages'][0]['monitor']['recovery'] = [{'urf_pressure': 1.0}]
        path.write_text(json.dumps(raw), encoding='utf-8')
        store = RunStore(init_project_run(project, decision='monitored solve')['run_dir'])
        for coupling, value in (('SIMPLEC', 1.0), ('SIMPLE', True), ('SIMPLE', .3)):
            with self.subTest(coupling=coupling, value=value):
                self.evidence([self.verified('set_relaxation', coupling=coupling, parameters={'urf_pressure': value})])
                self.assertEqual(self.cli(store, 1)['message'], 'recovery_operation_not_verified')
                self.assertFalse(store.has_activated_grant())
        self.evidence([self.verified('set_relaxation', coupling='SIMPLE', parameters={'urf_pressure': 1.0})])
        self.assertEqual(set(self.cli(store, 0)['allow_actions']), {'solve', 'qualify', 'recover', 'deliver'})
        self.assertIsNone(store.get_kv('solve_job'))
