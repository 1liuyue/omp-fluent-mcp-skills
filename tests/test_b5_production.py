"""B5: real RunStore/Saga/CLI + native observations supplied by isolated endpoints."""
import json
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omp_platform.post.solve_evidence import verified_solution
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore
from omp_platform.tx import compute_preview_sha256
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._assessment_run import solve
from tests.test_mesh_route_review import _features
from tests.test_signoff_assessment import PROFILE
from tests.test_step_routing import source_case
from tests.test_task_admission import TaskProject


class BoundProduction(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=40 * 10**9)))

    def step_project(self):
        project = init_project(self.root, 'audit')['project_dir']
        project = Path(project)
        step = self.root / 'input.step'
        step.write_text('ISO-10303-21;\n#1=SI_UNIT(.MILLI.,.METRE.);\nEND-ISO-10303-21;\n')
        entry = register_input_file(project, step, category='geometry')
        spec = source_case({k: entry[k] for k in ('rel_path', 'sha256')})
        spec['project_slug'] = project.name
        (project / 'project.json').write_text(json.dumps(spec))
        return project, step, spec

    def test_study_passive_proposal_does_not_launch_cad_but_real_mesh_prepares_once(self):
        from omp_fluent_mcp.study import dispatch
        from omp_platform.studies.study import create, load, materialize

        project, step, spec = self.step_project()
        design = dict(name='grid', schema_version=1, max_core_seconds=100000, variables={},
                      objectives={'flow': dict(metric='mass_flow', role='outflow', weighting='mass',
                                               iteration_abs_tol=.01, gci_limit_pct=1.)},
                      points=[dict(name='coarse', scale=1., values={})])
        control = RunStore(create(project, design)['control'])
        point = load(control)['points']['coarse']
        child = materialize(control, point)
        with (patch('omp_platform.meshing.binding.inspect_fluid', return_value=_features(step, spec['mesh_intent']['recipe'])) as inspect,
              patch('shutil.which', return_value=sys.executable)):
            # Stop at the SDK boundary after observing real admission, preview and Saga creation.
            calls = []
            def fail(**kwargs):
                calls.append(kwargs['mode'])
                raise RuntimeError('isolated_launcher_failure')
            from tests.test_b5_mesh import meshing_sdk
            with meshing_sdk(fail):
                with self.assertRaisesRegex(ValueError, 'mesh_launch_unconfirmed:RuntimeError'):
                    dispatch(control, point, 'run', False)
            inspect.assert_called_once()
        self.assertEqual(calls, ['meshing'])
        self.assertFalse(child.get_kv('solve_job'))
        row, = child.list_transactions()
        self.assertEqual(row['layer'], 'mesh')
        self.assertNotEqual(row['status'], 'committed')

    def test_cli_mesh_preview_is_pure_even_before_step_audit(self):
        project, step, spec = self.step_project()
        store = self.freeze(project)
        def ledger():
            with store._connect() as db:
                return tuple(db.iterdump())
        before = ledger()
        with patch('omp_platform.meshing.binding.inspect_fluid', side_effect=AssertionError('preview launched CAD')):
            unavailable = self.cli('mesh-build', store.run_dir, expected=2)
        self.assertEqual(before, ledger())
        self.assertIn('cad_preparation_required', str(unavailable))
        with patch('omp_platform.meshing.binding.inspect_fluid', return_value=_features(step, spec['mesh_intent']['recipe'])) as inspect, \
                patch('omp_fluent_mcp.cli_handlers.shutil.which', return_value=sys.executable):
            self.cli('mesh-build', store.run_dir, '--prepare-cad')
            prepared = ledger()
            first = self.cli('mesh-build', store.run_dir)
            second = self.cli('mesh-build', store.run_dir)
            self.assertEqual(inspect.call_count, 1)
            self.assertEqual(prepared, ledger())
        self.assertEqual(first['preview_sha256'], second['preview_sha256'])
        self.assertGreater(first['spec_precheck']['mesh_sizing']['volume_m3'], 0)
        self.assertFalse(store.has_activated_grant())
        self.assertEqual(store.task_usage()['attempts'], 0)

    def test_legacy_reopen_reads_original_envelope_without_compiler_or_new_authority(self):
        store = solve(self.root, profile=PROFILE)
        job = store.get_kv('solve_job')
        tx, = store.list_transactions()
        request = json.loads(tx['request_json'])
        self.assertNotIn('preview_version', request['context'])
        self.assertEqual(job['preview_sha256'], tx['preview_sha256'])
        self.assertEqual(compute_preview_sha256(dict(request, layer='solve', run_id=store.run_dir.name,
                                                       spec_sha256=store.get_run_meta()['spec_sha256'])), tx['preview_sha256'])
        reopened = RunStore(store.run_dir)
        with patch('omp_platform.tx.binding.compile_transaction_plan', side_effect=AssertionError('recompiled archive')):
            receipt, source = verified_solution(reopened, verify_fields=True)
            reply = OmpMcpServer(backend=self.backend, allowed_roots=[self.root]).call_tool(
                'run_status', dict(run_dir=str(store.run_dir)))
        self.assertEqual(source['tx_id'], tx['tx_id'])
        self.assertTrue(receipt['reloaded'])
        self.assertEqual(reply['assessment']['transaction_integrity']['state'], 'committed')
        self.assertEqual(store.list_transactions(), [tx])
        self.assertEqual(reopened.get_kv('solve_job'), job)

    def test_mesh_paid_by_existing_trial_then_solve_preview_binds_selected_publication(self):
        store = self.freeze(self.mesh_project())
        self.accepted_mesh(store)
        job = self.cli('solve', 'submit', store.run_dir)['job']
        server = OmpMcpServer(backend=self.backend, allowed_roots=[self.root])
        args = dict(run_dir=str(store.run_dir))
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        options = dict(args, dry_run=True, patch={'solve_spec': True})
        first = server.call_tool('cfd_transaction', options)
        self.assertEqual(job['preview_sha256'], first['preview_sha256'])
        self.assertEqual(first['compiled_ops'][0]['op_type'], 'load_case')
        selected = Path(first['compiled_ops'][0]['params']['source_path'])
        self.assertTrue(selected.is_relative_to(store.run_dir))
        selected.write_bytes(b'corrupted volume')
        self.assertNotIn('preview_sha256', server.call_tool('cfd_transaction', options))
        self.assertEqual(store.get_kv('solve_job'), job)

    def test_warm_start_uses_actual_parent_pair_not_child_mesh_or_initialization(self):
        from omp_platform.studies.study import create, load, materialize
        from tests._assessment_run import freeze
        from tests.test_pub_checkpoints import segmented

        project = freeze(self.root).run_dir.parent.parent
        definition = dict(name='study', schema_version=1, max_core_seconds=100000,
                          variables={'speed': dict(role='inlet', field='velocity_m_s', minimum=.1, maximum=1.)},
                          objectives={'flow': dict(metric='mass_flow', role='outlet', weighting='mass',
                                                   iteration_abs_tol=.01, gci_limit_pct=1.)},
                          points=[dict(name='low', scale=1., values={'speed': .2}),
                                  dict(name='high', scale=1., values={'speed': .8}, warm_from='low')])
        control = RunStore(create(project, definition)['control'])
        points = load(control)['points']
        parent = materialize(control, points['low'])
        segmented(self.root, store=parent, restartable=True)
        child = materialize(control, points['high'])
        server = OmpMcpServer(backend=self.backend, allowed_roots=[self.root])
        args = dict(run_dir=str(child.run_dir))
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        options = dict(args, dry_run=True, patch={'solve_spec': True})
        preview = server.call_tool('cfd_transaction', options)
        self.assertEqual(preview['status'], 'preview', preview)
        load_case, *remaining = preview['compiled_ops']
        self.assertEqual(load_case['op_type'], 'load_case_data')
        case = parent.run_dir / 'solve/final/final.cas.h5'
        self.assertEqual(Path(load_case['params']['source_path']), case)
        self.assertNotIn('initialize', [op['op_type'] for op in remaining])
        self.assertFalse(child.has_activated_grant())
        data = case.with_name('final.dat.h5')
        data.write_bytes(data.read_bytes() + b'changed')
        self.assertNotIn('preview_sha256', server.call_tool('cfd_transaction', options))
        self.assertFalse(child.list_transactions())
        self.assertFalse(child.get_kv('solve_job'))
    def live_sdk(self):
        from types import SimpleNamespace
        from tests.test_b5_backend import SolverSDK
        from tests.test_execution_closure import LocalEndpoint
        from tests._demo_fixtures import sdk_flow_spec
        from pyfluent_mcp_compat.backends import PyFluentBackend

        project = Path(init_project(self.root, 'bound')['project_dir'])
        mesh = self.root / 'cells.msh.h5'
        mesh.write_bytes(b'isolated SDK mesh')
        entry = register_input_file(project, mesh, category='geometry')
        raw = sdk_flow_spec()
        raw["project_slug"] = project.name
        raw["source"].update(sha256=entry["sha256"], rel_path=entry["rel_path"])
        (project / 'project.json').write_text(json.dumps(raw))
        store = self.freeze(project)
        sdk, endpoint = SolverSDK(), LocalEndpoint()
        endpoint.exit_error, endpoint.finished = False, True
        self.addCleanup(endpoint.close)
        sdk.scheme = SimpleNamespace(eval=lambda expression: False)
        sdk.settings.file.read_data = SimpleNamespace(is_active=lambda: False)
        sdk.wait_process_finished, sdk.exit = endpoint.wait_process_finished, endpoint.exit

        def launch(**kwargs):
            session = sdk if not endpoint.calls else sdk.cold_session()
            session.connection_properties = endpoint.launch(**kwargs).connection_properties
            session.wait_process_finished, session.exit = endpoint.wait_process_finished, endpoint.exit
            return session

        self.backend = PyFluentBackend(launcher=launch)
        self.enterContext(patch('pyfluent_mcp_compat.server.create_backend', return_value=self.backend))
        return store, sdk, endpoint

    def test_revocation_during_source_probe_prevents_first_checkpoint_write(self):
        from omp_fluent_mcp.worker import process_job
        store, sdk, endpoint = self.live_sdk()
        self.cli('solve', 'submit', store.run_dir)

        def probe(_):
            store.revoke_active_grant(reason='stopped during case probe')
            return True

        sdk.scheme.eval = probe
        result = process_job(store.run_dir)
        self.assertNotEqual(result['state'], 'completed')
        self.assertNotIn('save', sdk.writes)
        self.assertNotIn(('iterate', 1), sdk.writes)
        self.assertEqual(endpoint.calls, 1)
        tx, = store.list_transactions()
        self.assertEqual(tx['outcome'], 'rollback_unverified')
        self.assertFalse(store.list_artifacts())
    def test_cold_restart_cannot_borrow_another_transaction(self):
        from omp_fluent_mcp.worker import process_job
        from omp_platform.store._external import cold_reload_scope

        store, sdk, endpoint = self.live_sdk()
        self.cli('solve', 'submit', store.run_dir)
        with patch("omp_platform.store._external.cold_reload_scope",
                   side_effect=lambda tx: cold_reload_scope(tx + "-unrelated")) as scope:
            result = process_job(store.run_dir)
        scope.assert_called_once()
        self.assertIn('save', sdk.writes)
        self.assertEqual(endpoint.calls, 1)
        self.assertNotEqual(result['state'], 'completed')
        tx, = store.list_transactions()
        self.assertNotEqual(tx['outcome'], 'committed')

    def test_worker_replays_actual_sdk_into_terminal_b4_group_once(self):
        from omp_fluent_mcp.worker import process_job
        from omp_platform.store import RunStoreError

        store, sdk, endpoint = self.live_sdk()
        job = self.cli('solve', 'submit', store.run_dir)['job']
        result = process_job(store.run_dir)
        self.assertEqual(result['state'], 'completed', result)
        reopened = RunStore(store.run_dir)
        tx, = reopened.list_transactions()
        self.assertEqual(tx['preview_sha256'], job['preview_sha256'])
        self.assertEqual(tx['outcome'], 'committed')
        receipt, evidence = verified_solution(reopened, verify_fields=True)
        self.assertEqual(receipt['publication_origin']['tx_id'], evidence['tx_id'])
        self.assertEqual(receipt['reload_receipt']['tier1_readback']['setup.materials.fluid.["air"].density.value'], 1.2)
        self.assertEqual(receipt['fluxes']['mass']['fluxes']['inlet'], 2.42)
        self.assertEqual(len(json.loads(tx['readback_json'])['final_artifacts']), 3)
        with self.assertRaisesRegex(RunStoreError, 'No queued solve'):
            process_job(store.run_dir)
        self.assertEqual(sdk.writes.count(('iterate', 1)), 1)
        self.assertEqual(endpoint.calls, 2)
        self.assertEqual(endpoint.proc.returncode, 0)
        self.assertFalse(store.external_holds())
        # Same files, mutated readback demand: a v2 final cannot replay against this plan.
        with reopened._connect(write=True) as db:
            req = json.loads(tx['request_json'])
            del req['expected_readback']['final_verified']
            db.execute('UPDATE transactions SET request_json=?', (json.dumps(req),))
        with self.assertRaisesRegex(ValueError, 'publication_binding_invalid'):
            verified_solution(reopened, verify_fields=True)

    def test_admission_cannot_use_binding_owned_by_another_run_or_session(self):
        from omp_platform.tx.binding import prepare_execution
        from omp_platform.tx import SagaExecutor, SagaError
        from pyfluent_mcp_compat.backends import PyFluentBackend

        store = self.freeze(self.project())
        other = self.freeze(store.run_dir.parent.parent, 'second')
        active = dict(layer='solve', patch={'solve_spec': True})
        bound = prepare_execution(store, **active, backend=self.backend, probe=self.host_matrix, session=lambda: {})
        for target, backend in ((other, self.backend), (store, PyFluentBackend(launcher=self.fail))):
            with self.subTest(target=target.run_dir.name), self.assertRaisesRegex(SagaError, 'bound'):
                SagaExecutor(target, backend, binding=bound).dry_run(layer='solve', plan=bound.plan)
            self.assertFalse(target.list_transactions())

    def test_worker_must_revalidate_at_last_boundary_before_connect(self):
        from omp_fluent_mcp.worker import process_job
        store, sdk, endpoint = self.live_sdk()
        self.cli('solve', 'submit', store.run_dir)
        reserve = RunStore.reserve_execution
        def reserve_then_revoke(ledger, *args, **kwargs):
            meter = reserve(ledger, *args, **kwargs)
            store.revoke_active_grant(reason='stop_after_preview')
            return meter
        with patch.object(RunStore, 'reserve_execution', reserve_then_revoke):
            response = process_job(store.run_dir)
        self.assertNotEqual(response['state'], 'completed')
        self.assertEqual(endpoint.calls, 0)
        self.assertFalse(sdk.writes)
        self.assertFalse(store.list_transactions())

    def test_host_evidence_change_after_reservation_blocks_worker_launch(self):
        from omp_fluent_mcp.worker import process_job
        store, sdk, endpoint = self.live_sdk()
        self.cli('solve', 'submit', store.run_dir)
        reserve = RunStore.reserve_execution

        def reserve_then_change(ledger, *args, **kwargs):
            meter = reserve(ledger, *args, **kwargs)
            self.operations['load_mesh']['evidence'] = 'different-qualification'
            return meter

        with patch.object(RunStore, 'reserve_execution', reserve_then_change):
            result = process_job(store.run_dir)
        self.assertEqual(endpoint.calls, 0)
        self.assertFalse(sdk.writes)
        self.assertEqual(result['detail'], 'stale_job_preview')
        self.assertFalse(store.list_transactions())

    def test_postcommit_failure_never_compensates_or_iterates_again(self):
        from omp_fluent_mcp.worker import process_job
        store, sdk, endpoint = self.live_sdk()
        job = self.cli('solve', 'submit', store.run_dir)['job']
        commit = RunStore.finalize_transaction
        acks = []

        def dropped_ack(ledger, *args, **kwargs):
            result = commit(ledger, *args, **kwargs)
            if result['status'] == 'committed':
                acks.append(result['tx_id'])
                raise OSError('lost SQL receipt')
            return result

        with patch.object(RunStore, 'finalize_transaction', dropped_ack):
            output = process_job(store.run_dir)
        self.assertEqual(output['state'], 'completed', output)
        tx, = store.list_transactions()
        self.assertEqual(tx['idempotency_key'], job['job_id'])
        self.assertEqual(acks, [tx['tx_id']])
        self.assertEqual(tx['outcome'], 'committed')
        self.assertEqual(verified_solution(store, verify_fields=True)[1]['tx_id'], tx['tx_id'])
        self.assertEqual(sdk.writes.count(('iterate', 1)), 1)
        self.assertEqual(endpoint.calls, 2)
        self.assertFalse(store.external_holds())

    def test_replaced_plan_cannot_drop_initialization_or_required_readback(self):
        from dataclasses import replace
        from omp_platform.tx.binding import prepare_execution
        from omp_platform.tx import CompiledTransactionPlan, SagaExecutor, SagaError
        store = self.freeze(self.project())
        bound = prepare_execution(store, layer='solve', patch={'solve_spec': True}, backend=self.backend,
                                  probe=self.host_matrix, session=dict)
        plan = bound.plan
        without_init = [op for op in plan.ops if op.op_type != 'initialize']
        self.assertLess(len(without_init), len(plan.ops))
        for ops, expected in [(without_init, plan.expected_readback), (plan.ops, {})]:
            replacement = CompiledTransactionPlan(plan.spec_ir, plan.normalized_patch, ops, expected,
                                                  plan.precheck, plan.boundary_areas)
            with self.subTest(expected=bool(expected)), self.assertRaisesRegex(SagaError, 'bound'):
                SagaExecutor(store, self.backend, binding=replace(bound, plan=replacement)).dry_run(
                    layer='solve', plan=replacement)
        self.assertFalse(store.list_transactions())
