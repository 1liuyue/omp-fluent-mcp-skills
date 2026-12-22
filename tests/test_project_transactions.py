"""Project lifecycle and compiler invariants across CLI, MCP, and fresh sessions."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from omp_fluent_mcp.cli import main
from omp_platform.project import init_project, register_input_file
from omp_platform.store import RunStore
from omp_platform.tx import freeze_spec_snapshot
from pyfluent_mcp_compat.backends import UnavailableFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer


class TestProjectTransactions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = Path(init_project(self.root, 'test-project')['project_dir'])
        self.server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        self.run = self.project / 'runs' / 'calculation'
        self.args = {'run_dir': str(self.run)}

    def prepare(self):
        result = self.server.call_tool('create_run', {**self.args, 'decision': 'unit study'})
        self.assertEqual(result['status'], 'ok', result)
        self.server.call_tool('set_workflow_phase', {**self.args, 'layer': 'solve'})
        return result

    def preview(self, patch, **kwargs):
        return self.server.call_tool('cfd_transaction', {**self.args, 'patch': patch, 'dry_run': True, **kwargs})

    def test_cli_mcp_equivalence_and_drift(self):
        other = Path(init_project(self.root, 'different-name')['project_dir'])
        cli_run = other / 'runs' / 'alternative'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(['init-run', str(cli_run), '--decision', 'cli']), 0)
        cli = RunStore(cli_run).verify_spec_snapshot_integrity()
        created = self.prepare()
        self.assertEqual(created['physical_sha256'], cli['physical_sha256'])
        self.assertNotEqual(created['run_meta']['spec_sha256'], cli['spec_sha256'])
        spec = self.project / 'project.json'
        spec.write_text('{}', encoding='utf-8')
        self.assertEqual(self.preview({'iterations': 4})['error_code'], 'spec_drift')
        with self.assertRaises(ValueError):
            freeze_spec_snapshot(other / 'project.json', self.run)
        self.assertTrue(RunStore(self.run).verify_spec_snapshot_integrity()['ok'])

    def test_input_drift_before_and_after_creation(self):
        source = self.root / 'drawing.txt'
        source.write_text('original', encoding='utf-8')
        entry = register_input_file(self.project, source, category='drawings')
        self.prepare()
        (self.project / entry['rel_path']).write_text('different', encoding='utf-8')
        self.assertEqual(self.preview({'iterations': 1})['error_code'], 'input_drift')
        target = self.project / 'runs' / 'next'
        err = self.server.call_tool('create_run', {'run_dir': str(target), 'decision': 'another'})
        self.assertEqual(err['error_code'], 'input_drift')
        self.assertFalse(RunStore(target).db_path.exists())

    def test_incomplete_run_and_unbound_history_cannot_submit(self):
        (self.project / 'project.json').unlink()
        err = self.server.call_tool('create_run', {**self.args, 'decision': 'missing'})
        self.assertEqual(err['error_code'], 'project_spec_missing')
        self.assertFalse(RunStore(self.run).db_path.exists())
        self.server = OmpMcpServer(backend=UnavailableFluentBackend(), allowed_roots=[self.root])
        self.args = {'run_dir': str(self.root / 'standalone')}
        self.prepare()
        self.assertEqual(self.server.call_tool('case_inspect', self.args)['status'], 'ok')
        self.assertEqual(self.preview({'iterations': 1})['error_code'], 'project_spec_required')

    def test_bad_requests_never_get_a_commit_digest(self):
        self.prepare()
        for patch in ({}, {'unknown': 3, 'iterations': 2}, {'energy_enabled': 'false'},
                      {'boundary': 'not-used'}, {'velocity_m_s': 4}, {'boundary': 5, 'velocity_m_s': 4},
                      {'turbulence_model': 'unknown'}, {'boundary': 'A', 'mass_flow_kg_s': float('inf')},
                      *({'iterations': v} for v in (True, 0, -1, 1.2, '2'))):
            with self.subTest(patch=patch):
                response = self.preview(patch)
                self.assertEqual(response['error_code'], 'invalid_patch')
                self.assertNotIn('preview_sha256', response)
        self.assertEqual(self.preview({'iterations': 1}, expected_readback={'iterations': 0})['error_code'],
                         'invalid_readback')
        self.assertEqual(RunStore(self.run).list_transactions(), [])

    def test_equivalent_aliases_required_readback_and_area_binding(self):
        self.prepare()
        store = RunStore(self.run)
        grant = store.propose_grant(scope='write-approved', allow_actions=['solve'])
        store.approve_grant_oob(nonce=grant['challenge_nonce'], grantor='test')
        self.server.call_tool('connect', self.args)
        patch = {'turbulence_model': 'k-omega-sst', 'boundary': 'port-17', 'velocity_m_s': 2}
        areas = {'port-17': .2}
        first = self.preview(patch, expected_readback={}, boundary_areas=areas)
        canonical = {'velocity_m_s': 2.0, 'boundary': 'port-17', 'turbulence_model': 'sst-k-omega'}
        self.assertEqual(first['expected_readback'], canonical)
        self.assertEqual(first['preview_sha256'], self.preview(canonical, boundary_areas=areas)['preview_sha256'])
        self.assertIsNone(store.get_boundary_areas())
        args = {**self.args, 'patch': canonical, 'idempotency_key': 'case-1', 'preview_sha256': first['preview_sha256']}
        stale = self.server.call_tool('cfd_transaction', {**args, 'boundary_areas': {'port-17': .3}})
        self.assertEqual(stale['error_code'], 'stale_preview')
        self.assertEqual(store.list_transactions(), [])
        committed = self.server.call_tool('cfd_transaction', {**args, 'boundary_areas': areas})
        self.assertEqual(committed['readback'], canonical)
        self.assertEqual(json.loads(store.list_transactions()[0]['request_json'])['compiled_ops'], first['compiled_ops'])
