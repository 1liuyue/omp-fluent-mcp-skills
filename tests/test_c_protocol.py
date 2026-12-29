"""Wire-level contract: SDK 2 client, stock stdio launcher and an isolated simulator."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import anyio
from mcp.client import Client

from omp_platform.store import RunStore
from pyfluent_mcp_compat.catalog import TOOL_CATALOG
from pyfluent_mcp_compat.server import OmpMcpServer

from scripts.check_tool_surface import isolated_stdio as transport
from tests.workstation import isolated_workstation

def facts(store):
    with closing(sqlite3.connect(store.db_path.as_uri() + '?mode=ro', uri=True)) as db:
        return tuple(db.iterdump())


class StdioContract(unittest.TestCase):
    def exercise(self, scenario):
        async def run():
            with tempfile.TemporaryDirectory() as temp, anyio.fail_after(65):
                root = Path(temp)
                with isolated_workstation(root):
                    async with Client(transport(root)) as client:
                        await scenario(root, client)
        anyio.run(run)

    async def invoke(self, client, name, args, *, error=None):
        result = await client.call_tool(name, args)
        self.assertIsInstance(result.structured_content, dict, (name, result.content))
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload, result.structured_content, name)
        if error:
            self.assertTrue(result.is_error, name)
            self.assertEqual(payload.get('error_code'), error, (name, payload))
        else:
            self.assertFalse(result.is_error, (name, payload.get('error_code')))
        return payload

    def test_list_matches_all_catalog_schemas_annotations_and_descriptions(self):
        async def inspect(root, client):
            listed = (await client.list_tools()).tools
            self.assertEqual(len(listed), 31)
            expected = {tool['name']: tool for tool in OmpMcpServer.list_tools()}
            self.assertEqual({tool.name for tool in listed}, set(expected))
            for tool in listed:
                with self.subTest(tool=tool.name):
                    item = expected[tool.name]
                    self.assertEqual(tool.input_schema, item['inputSchema'])
                    self.assertEqual(tool.description, item['description'])
                    self.assertEqual(tool.annotations.model_dump(by_alias=True, exclude_none=True), item['annotations'])
        self.exercise(inspect)

    def test_bad_wire_input_never_opens_session_creates_run_or_changes_layer(self):
        async def reject(root, client):
            run = root / 'forbidden'
            sent = 'private-secret-marker'
            cases = [('create_run', {'run_dir': str(run), 'decision': 'test', 'force': sent}),
                     ('connect', {'cores': None}), ('connect', {'cores': True}), ('connect', {'cores': 1.0}),
                     ('connect', {'dimension': 4}), ('connect', {'cores': '1'}), ('connect', {'cores': 0}),
                     ('field_extract', {}), ('field_extract', {'values': '[1,2]'}),
                     ('field_extract', {'values': [float('nan')]}), ('field_extract', {'values': [float('inf')]}),
                     ('field_extract', {'values': [True]}), ('field_extract', {'values': ['1']}),
                     ('memory_query', {'mode': None}),
                     ('set_workflow_phase', {'run_dir': str(run), 'layer': 'solve '}),
                     ('cfd_transaction', {'run_dir': str(run), 'patch': {'iterations': 2.0}, 'dry_run': True}),
                     ('field_extract', {'values': [1], 'sample_limit': '1'}),
                     ('memory_query', {'mode': 'l0', 'cores': 2}), ('memory_query', {'mode': 'l2'}),
                     ('run_status', {'run_dir': '  '}), ('api_discover', {'capabilities': 'true'}),
                     ('solve_control', {'run_dir': str(run), 'action': 'launch'}),
                     ('cfd_transaction', {'run_dir': str(run), 'patch': {'iterations': 3}, 'dry_run': 'false'}),
                     ('cleanup_run', {'run_dir': str(run), 'dry_run': 0}),
                     ('report_build', {'run_dir': str(run), 'memory_decisions': [{'unexpected': sent}]})]
            direct = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
            for name, args in cases:
                with self.subTest(name=name, keys=tuple(args)):
                    result = await client.call_tool(name, args)
                    self.assertTrue(result.is_error, name)
                    self.assertNotIn(sent, str(result.content))
                    self.assertIsInstance(result.structured_content, dict)
                    err = result.structured_content
                    self.assertEqual(err['status'], 'error')
                    self.assertTrue(err['next_step'])
                    self.assertEqual(err['error_code'], direct.call_tool(name, args)['error_code'])
            self.assertFalse((await self.invoke(client, 'env_probe', {}))['backend_connected'])
            self.assertFalse(run.exists())
            unknown = await client.call_tool('nonexistent_tool', {})
            self.assertTrue(unknown.is_error)
            self.assertIsNone(unknown.structured_content)
            run = root / 'existing'
            store = RunStore(run)
            store.init_run(decision='isolation')
            before = facts(store)
            for spec in TOOL_CATALOG:
                with self.subTest(name=spec.name):
                    args = {'unknown_parameter': sent}
                    if 'run_dir' in spec.parameters['properties']:
                        args['run_dir'] = str(run)
                    if spec.name == 'set_workflow_phase':
                        args['layer'] = 'all'
                    result = await client.call_tool(spec.name, args)
                    self.assertTrue(result.is_error)
                    self.assertNotIn(sent, str(result.content))
                    self.assertIn('error_code', result.structured_content)
            self.assertEqual(facts(store), before)
        self.exercise(reject)

    def test_dirty_views_inputs_report_and_ledger_unchanged_by_reads_and_refusals(self):
        async def observe(root, client):
            store = RunStore(root / 'dirty')
            store.init_run(decision='readonly')
            args = dict(run_dir=str(store.run_dir))
            await self.invoke(client, 'set_workflow_phase', dict(args, layer='solve'))
            store.export_projections()
            with store._connect(write=True) as db:
                db.execute('UPDATE run_meta SET projection_dirty=1')
            stale = store.run_dir / 'manifest.json'
            stale.write_text('{}', encoding='utf-8')
            for rel in ('input/input.txt', 'result/report.md'):
                path = store.run_dir / rel
                path.parent.mkdir(exist_ok=True)
                path.write_text('existing business file', encoding='utf-8')

            def files():
                return {str(p.relative_to(store.run_dir)): (p.stat().st_mtime_ns, p.read_bytes())
                        for p in store.run_dir.rglob('*') if p.is_file() and not p.name.startswith('state.db')}

            before = facts(store), files()
            self.assertTrue(store.get_run_meta()['projection_dirty'])
            for name, params in [('env_probe', {}), ('run_status', args), ('case_inspect', args),
                                 ('case_inspect', dict(args, verify_hashes=True)), ('mesh_audit', args),
                                 ('solve_monitor', args), ('memory_query', dict(args, mode='history'))]:
                with self.subTest(tool=name):
                    await self.invoke(client, name, params)
            preview = await self.invoke(client, 'cfd_transaction', dict(args, dry_run=True, patch={'iterations': 1}))
            self.assertEqual(preview['status'], 'preview')
            await self.invoke(client, 'connect', dict(args, cores=True), error='invalid_session_config')
            await self.invoke(client, 'report_build', args, error='layer_blocked')
            self.assertFalse((await self.invoke(client, 'env_probe', {}))['backend_connected'])
            self.assertEqual((facts(store), files()), before)
        self.exercise(observe)
    def test_unknown_transaction_freezes_connect_until_autonomous_recover_tx(self):
        async def observe(root, client):
            store = RunStore(root / 'unknown')
            store.init_run(decision='recovery')
            args = dict(run_dir=str(store.run_dir))
            await self.invoke(client, 'set_workflow_phase', dict(args, layer='solve'))
            tx, _ = store.begin_transaction(idempotency_key='crash', layer='solve', preview_sha256='P', request={})
            store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted')
            await self.invoke(client, 'connect', args, error='writes_frozen_interrupted')
            self.assertFalse((await self.invoke(client, 'env_probe', {}))['backend_connected'])
            recovered = await self.invoke(client, 'recover_tx', dict(args, tx_id=tx['tx_id'], operator='autonomous',
                                          resolution='rollback-verified'))
            self.assertEqual(recovered['status'], 'ok')
            self.assertEqual(recovered['resolution'], 'rollback-verified')
            self.assertFalse(store.has_unresolved_transactions())
            self.assertTrue((await self.invoke(client, 'connect', args))['connected'])
            await self.invoke(client, 'disconnect', {})
        self.exercise(observe)

    def test_closing_sdk_client_disconnects_only_its_active_session(self):
        from pyfluent_mcp_compat.server import build_mcp_app

        async def run():
            with tempfile.TemporaryDirectory() as temp:
                owned = OmpMcpServer(backend_mode='fake', allowed_roots=[temp])
                peer = OmpMcpServer(backend_mode='fake', allowed_roots=[temp])
                self.assertTrue(peer.call_tool('connect')['connected'])
                try:
                    async with Client(build_mcp_app(owned)) as client:
                        await self.invoke(client, 'connect', {})
                        self.assertTrue(owned.backend.connected)
                    self.assertFalse(owned.backend.connected)
                    self.assertTrue(peer.backend.connected)
                finally:
                    peer.call_tool('disconnect')
        anyio.run(run)

    def test_stdio_and_controller_use_the_same_isolated_account(self):
        async def check(root, client):
            # Only this child's commit may create the lock. Provision the SQL
            # fixture before the sentinel, in a separate controller namespace.
            store = RunStore(root / 'run')
            run = dict(run_dir=str(store.run_dir))
            controller = root / 'setup'
            controller.mkdir()
            with isolated_workstation(controller):
                store.init_run(decision='offline child')
            await self.invoke(client, 'set_workflow_phase', dict(run, layer='solve'))
            await self.invoke(client, 'connect', run)
            request = dict(run, patch={'iterations': 2})
            preview = await self.invoke(client, 'cfd_transaction', dict(request, dry_run=True))
            result = await self.invoke(client, 'cfd_transaction',
                                       dict(request, preview_sha256=preview['preview_sha256'], idempotency_key='owned'))
            self.assertEqual(result['status'], 'committed')
            self.assertEqual(store.transaction_for_key('owned')['tx_id'], result['tx_id'])
            self.assertTrue((root / '.omp-fluent-workstation' / 'omp-fluent-execution.lock').is_file())
        self.exercise(check)

    def test_all_31_real_calls_preview_commit_and_second_session(self):
        async def exercise(root, client):
            called = set()
            store = RunStore(root / 'simulation')
            run = {'run_dir': str(store.run_dir)}
            step = root / 'part.step'
            step.write_text("ISO-10303-21;\n#1=MANIFOLD_SOLID_BREP('流道',#2);\nEND-ISO-10303-21;\n", encoding='utf-8')
            geometry = {'step_path': str(step)}
            image = root / 'invalid.png'
            image.write_bytes(b'')

            async def call(name, args=None, *, error=None):
                called.add(name)
                return await self.invoke(client, name, args or {}, error=error)

            async def phase(layer):
                response = await call('set_workflow_phase', dict(run, layer=layer))
                self.assertEqual(response['active_layer'], layer)

            env = await call('env_probe')
            self.assertEqual(env['backend_status'], 'simulated')
            self.assertEqual((await call('create_run', dict(run, decision='offline protocol')))['status'], 'ok')
            await phase('frame')
            await call('case_discover', dict(input_path=str(step)))
            await call('spec_compose', dict(run, input_path=str(step)))
            header = root / 'sample.h'
            header.write_text('/* source */', encoding='ascii')
            await call('udf_audit', dict(source_path=str(header)))
            before = facts(store)
            self.assertEqual((await call('memory_query', dict(run, mode='history')))['mode'], 'history')
            self.assertEqual((await call('api_discover'))['count'], 31)
            scales = await call('physics_check', dict(velocity_m_s=2, length_m=1, density_kg_m3=1, viscosity_pa_s=0.01))
            self.assertAlmostEqual(scales['scales']['reynolds'], 200)
            self.assertEqual((await call('geometry_audit', geometry))['verdict'], 'FAIL')
            self.assertFalse((await call('mesh_audit', dict(min_cell_volume=1.0)))['persisted'])
            self.assertFalse((await call('recovery_diagnose', dict(run, symptom='oscillation')))['persisted'])
            self.assertEqual((await call('solve_monitor', run))['command_outcome']['met'], True)
            self.assertEqual((await call('flux_audit', dict(run, observed_metrics={})))['overall_verdict'], 'UNKNOWN')
            sample = await call('field_extract', dict(values=[[1, 2], [3, 4]], sample_limit=1))
            self.assertEqual(sample['sample']['sample'], [[1, 2]])
            audit = await call('validation_audit', dict(mode='yplus', yplus_values=[0.4, 0.7, 0.9]))
            self.assertEqual(audit['finite_count'], 3)
            self.assertEqual((await call('figure_audit', dict(figure_path=str(image))))['reason'], 'empty_figure_file')
            for name, depth in [('run_status', 'summary'), ('case_inspect', 'full')]:
                out = await call(name, run if name == 'run_status' else dict(run, verify_hashes=True))
                self.assertEqual(out['assessment']['verification_depth'], depth)
                for axis in ('execution', 'transaction_integrity', 'numerical', 'evidence', 'delivery', 'physical_signoff'):
                    self.assertIn(axis, out['assessment'])
            self.assertEqual(facts(store), before)
            await call('geometry_prepare', {**run, **geometry}, error='layer_blocked')
            await phase('mesh')
            self.assertGreater((await call('geometry_prepare', {**run, **geometry}))['replaced_bytes'], 0)
            await call('switch_to_solver', run, error='not_connected')
            await phase('solve')
            patch = dict(run, patch={'iterations': 2})
            before = facts(store)
            preview = await call('cfd_transaction', dict(patch, dry_run=True))
            self.assertEqual(preview['status'], 'preview')
            self.assertEqual(facts(store), before)
            commit = dict(patch, preview_sha256=preview['preview_sha256'], idempotency_key='wire')
            await call('cfd_transaction', commit, error='not_connected')
            self.assertTrue((await call('connect', run))['connected'])
            await call('solve_control', dict(run, action='submit'), error='idle_live_backend_required')
            await call('recover_tx', dict(run, tx_id='no-such', resolution='mark-aborted', operator='cli'),
                       error='recover_tx_rejected')
            result = await call('cfd_transaction', commit)
            self.assertEqual(result['status'], 'committed')
            self.assertEqual((await call('cfd_transaction', commit))['tx_id'], result['tx_id'])
            self.assertEqual(len(store.list_transactions()), 1)
            self.assertFalse((await call('disconnect'))['connected'])
            await phase('deliver')
            await call('approve_gate', dict(run, gate_id='delivery', verdict='PASS', reason='missing evidence'),
                       error='gate_blocked')
            self.assertEqual((await call('report_build', run))['status'], 'ok')
            await call('figure_render', dict(run, figure_id='contract', template='geometry_locator_sections'))
            await call('cleanup_run', dict(run, dry_run=True), error='final_artifact_missing')
            entry = dict(run, title='Fixture', solver_type='pressure-based', turbulence='sst-k-omega',
                         error_code='FIXTURE', symptom_pattern='test', minimal_fix='Verify input.',
                         verified_result='Isolated test.', evidence_ref=result['tx_id'], candidates_dir=str(root / 'candidates'))
            self.assertEqual((await call('distill_pitfall', entry))['status'], 'quarantined')
            async with Client(transport(root)) as other:
                existing = await self.invoke(other, 'run_status', run)
                self.assertNotEqual(env['session_id'], existing['session_id'])
                self.assertNotEqual('deliver', existing['active_layer'])
                await self.invoke(other, 'report_build', run, error='layer_blocked')
            self.assertEqual((await call('run_status', run))['active_layer'], 'deliver')
            self.assertEqual(called, {spec.name for spec in TOOL_CATALOG})
        self.exercise(exercise)
