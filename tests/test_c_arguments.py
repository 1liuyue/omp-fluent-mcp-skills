"""MCP schema errors must precede access to sessions, Grants, SQLite and output files."""
from __future__ import annotations

from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest

from omp_platform.store import RunStore
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.catalog import CATALOG_BY_NAME
from pyfluent_mcp_compat.server import OmpMcpServer


class DirectContract(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.srv = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        self.store = RunStore(self.root / 'isolated')
        self.store.init_run(decision='offline')
        self.args = dict(run_dir=str(self.store.run_dir))
        self.phase('frame')

    def phase(self, name):
        self.assertEqual(self.srv.call_tool('set_workflow_phase', dict(self.args, layer=name))['active_layer'], name)

    def snapshot(self):
        with closing(sqlite3.connect(self.store.db_path.as_uri() + '?mode=ro', uri=True)) as db:
            return tuple(db.iterdump())

    def rejected(self, tool, args, code='invalid_arguments'):
        res = self.srv.call_tool(tool, args)
        self.assertEqual(res.get('error_code'), code, (tool, res.get('status'), res.get('error_code')))
        self.assertTrue(res['next_step'])
        self.assertNotIn('TOP-SECRET-VALUE', json.dumps(res, allow_nan=False))
        return res

    def test_malformed_calls_do_not_use_defaults_or_change_real_state(self):
        before = self.snapshot()
        for tool, args in [('disconnect', []), ('connect', 'not an object'), ('memory_query', False),
                           ('env_probe', {'auth': 'TOP-SECRET-VALUE'}), ('set_workflow_phase', dict(self.args, layer='all', force=True)),
                           ('case_inspect', dict(self.args, verify_hashes=1)), ('solve_monitor', {'run_dir': None}),
                           ('set_workflow_phase', dict(self.args, layer='all ', session_id='TOP-SECRET-VALUE'))]:
            with self.subTest(tool=tool, args=args):
                self.rejected(tool, args)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.srv.backend.connected)

    def test_readonly_nested_controls_cannot_escalate(self):
        self.phase('solve')
        before = self.snapshot()
        self.rejected('recovery_diagnose', dict(symptom='divergence', commit=True), 'read_only_tool')
        self.rejected('cfd_transaction', dict(self.args, patch={'iterations': 1}, dry_run='true'))
        self.rejected('cfd_transaction', dict(self.args, patch={'iterations': 1}))
        self.rejected('solve_control', dict(self.args, action='interrupt', submit=True))
        self.rejected('solve_control', dict(self.args, action='restart'), 'invalid_action')
        for value in (math.nan, math.inf, -math.inf):
            self.rejected('field_extract', dict(values=[[1, value]]))
            self.rejected('flux_audit', dict(self.args, observed_metrics={'nested': [value]}))
            self.rejected('cfd_transaction', dict(self.args, patch={'iterations': value}, dry_run=True), 'invalid_patch')
        for invalid in (dict(energy_enabled=1), dict(iterations=True), dict(iterations=2.0),
                        dict(recovery={'symptom': 'stagnation', 'current_residual': .1,
                                       'proposed_changes': {'urf_pressure': .2, 'urf_momentum': .3}})):
            self.rejected('cfd_transaction', dict(self.args, patch=invalid, dry_run=True), 'invalid_patch')
        self.assertEqual(self.snapshot(), before)

    def test_explicit_missing_run_is_not_a_standalone_connection(self):
        missing = self.root / 'absent'
        result = self.srv.call_tool('connect', dict(run_dir=str(missing)))
        self.assertEqual(result.get('error_code'), 'run_not_found')
        self.assertFalse(self.srv.backend.connected)
        self.assertFalse(missing.exists())

    def test_mode_requirements_and_closed_records(self):
        self.phase('deliver')
        before = self.snapshot()
        decision = dict(stage='L3', card_id='test', revision='r', decision='adopted', reason='fixture')
        for tool, args in [('api_discover', {'verified': True}), ('memory_query', {'mode': 'l2'}),
                           ('memory_query', {'mode': 'history', 'query': 'text'}), ('memory_query', {'mode': 'l1', 'top_k': -1}),
                           ('field_extract', {'values': [[1, 2], [3]]}), ('field_extract', {'values': [True]}),
                           ('field_extract', {'values': [1, [2]]}), ('validation_audit', {'mode': 'gci', 'phi_fine': 1}),
                           ('validation_audit', dict(mode='yplus', yplus_values=[1], r21=2)),
                           ('validation_audit', dict(mode='field_coverage', planned_ids=['x'],
                                                     observed_records=[dict(id='x', simulated=True, field=2)])),
                           ('figure_audit', {}), ('figure_audit', dict(figure_path='a', manifest_path='b')),
                           ('report_build', dict(self.args, memory_decisions=[dict(decision, ignored=True)])),
                           ('report_build', dict(self.args, memory_decisions=[dict(decision, reason='x'*181)])),
                           ('report_build', dict(self.args, memory_decisions=[decision]*101))]:
            with self.subTest(tool=tool, keys=tuple(args)):
                self.rejected(tool, args)
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.store.run_dir / 'result/report.md').exists())

    def test_no_run_in_immutable_or_ledger_paths(self):
        for parent in (self.root / 'inputs', self.root / 'Inputs', self.store.evidence_dir):
            with self.subTest(parent=parent):
                run = parent / 'bad-run'
                reply = self.srv.call_tool('create_run', dict(run_dir=str(run), decision='invalid location'))
                self.assertEqual(reply.get('error_code'), 'path_security_error')
                self.assertFalse(run.exists())

    def test_ledger_and_solver_diagnostics_do_not_export_connection_credentials(self):
        secret = 'PRIVATE-RPC-VALUE'
        tx, _ = self.store.begin_transaction(idempotency_key='fault', layer='solve', preview_sha256='P', request={})
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted',
                                        error={'stage': 'apply', 'detail': 'password=' + secret})
        original = self.store.list_transactions()
        read = self.srv.call_tool('run_status', self.args)
        self.assertEqual(read['transactions'][0]['status'], 'unknown-interrupted')
        with self.subTest(source='ledger'):
            self.assertNotIn(secret, str(read))
        self.assertEqual(original, self.store.list_transactions())
        self.assertTrue(self.srv.call_tool('connect')['connected'])
        self.addCleanup(self.srv.call_tool, 'disconnect')
        self.srv.backend.state['session'] = {'token': secret, 'port': 123}
        result = self.srv.call_tool('solve_monitor')
        self.assertEqual(result['state']['session']['port'], 123)
        self.assertNotIn(secret, str(result))

    def test_non_finite_and_cross_branch_input_do_not_weaken_a_diagnostic(self):
        for tool, args in [('mesh_audit', {'profile': 'low_re_feedback'}),
                           ('mesh_audit', dict(profile='no-such-policy', min_cell_volume=0.01)),
                           ('mesh_audit', dict(h5_path='missing', declared_unit='typo')),
                           ('mesh_audit', dict(self.args, profile='low_re_feedback', min_cell_volume=1)),
                           ('mesh_audit', dict(declared_unit='m')),
                           ('mesh_audit', dict(self.args, h5_path='x', min_cell_volume=True)),
                           ('physics_check', dict(velocity_m_s=0, length_m=1, density_kg_m3=1, viscosity_pa_s=.2)),
                           ('validation_audit', dict(mode='yplus', yplus_values=[1, None])),
                           ('api_discover', dict(capabilities=True, dimension=2.0)),
                           ('figure_render', dict(self.args, figure_id='a', template='not_a_template'))]:
            with self.subTest(tool=tool):
                self.rejected(tool, args)

    def test_discovery_is_not_a_handle_to_rewrite_the_contract(self):
        spec = CATALOG_BY_NAME['solve_control']
        tools = {r['name']: r for r in self.srv.list_tools()}
        self.assertIsNot(tools['solve_control']['inputSchema']['properties'], spec.parameters['properties'])
        tools['solve_control']['inputSchema']['properties']['action']['enum'].append('approve')
        self.rejected('solve_control', dict(self.args, action='approve'), 'invalid_action')

    def test_failure_payload_does_not_leak_session_secrets_or_raw_arguments(self):
        class Disconnected(FakeFluentBackend):
            def connect(self, **opts):
                raise RuntimeError('server-info.txt password=TOP-SECRET-VALUE')

        server = OmpMcpServer(backend=Disconnected(), allowed_roots=[self.root])
        response = server.call_tool('connect', self.args)
        self.assertEqual(response['status'], 'error')
        self.assertNotIn('TOP-SECRET-VALUE', str(response))
        self.assertTrue(response['next_step'])
        self.assertFalse(server.backend.connected)

    def test_unbound_simulated_connection_cannot_write_two_runs(self):
        other = RunStore(self.root / 'other')
        other.init_run(decision='second')
        self.assertTrue(self.srv.call_tool('connect')['connected'])
        for store in [self.store, other]:
            args = dict(run_dir=str(store.run_dir))
            self.srv.call_tool('set_workflow_phase', dict(args, layer='solve'))
            request = dict(args, patch={'iterations': 1})
            preview = self.srv.call_tool('cfd_transaction', dict(request, dry_run=True))
            if store is self.store:
                response = self.srv.call_tool('cfd_transaction', dict(request, idempotency_key='bind',
                                                                      preview_sha256=preview['preview_sha256']))
                self.assertEqual(response['status'], 'committed')
            else:
                self.assertEqual(preview.get('error_code'), 'session_bound_to_other_run')
                self.assertEqual(store.list_transactions(), [])
