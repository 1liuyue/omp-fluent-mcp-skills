"""Ordered SDK v2 / CLI / SQLite traces for autonomous execution within hard guardrails."""
from __future__ import annotations

from contextlib import closing, contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import anyio
from mcp.client import Client

from omp_platform.store import RunStore
from scripts.check_tool_surface import isolated_stdio
from tests._demo_fixtures import prepare_synthetic_project
from tests.workstation import isolated_workstation


def scenario(test):
    @wraps(test)
    def run(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as tmp, isolated_workstation(tmp), anyio.fail_after(65):
                self.root = Path(tmp).resolve()
                self.transport = isolated_stdio(self.root)
                self.store = RunStore(self.root / 'primary')
                async with Client(self.transport) as self.client:
                    env = await self.call('env_probe')
                    self.assertEqual(env['backend_status'], 'simulated')
                    self.assertFalse(env['backend_connected'])
                    await test(self)

        self.steps = []
        anyio.run(exercise)
    return run


def ledger(store):
    return closing(sqlite3.connect(store.db_path.as_uri() + '?mode=ro', uri=True))


class RuntimeTraces(unittest.TestCase):
    @contextmanager
    def unchanged(self, store=None):
        with ledger(store or self.store) as db:
            before = db.execute('PRAGMA data_version').fetchone()
            yield
            self.assertEqual(db.execute('PRAGMA data_version').fetchone(), before)

    async def call(self, tool, *, store=None, status='ok', error=None, **args):
        if tool != 'env_probe':
            store = store or self.store
            args['run_dir'] = str(store.run_dir)
        response = await self.client.call_tool(tool, args)
        result = response.structured_content
        self.assertIsInstance(result, dict, tool)
        expected = 'error' if error else status
        self.assertEqual(result.get('status'), expected, (tool, result))
        if error:
            self.assertEqual(result.get('error_code'), error, (tool, result))
        self.assertEqual(response.is_error, bool(error) or status == 'unknown-interrupted', tool)
        self.assertTrue(json.loads(response.content[0].text) == result, tool)
        return result

    async def stop_cli(self, scope):
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH') if k in os.environ}
        proc = await anyio.run_process(
            [sys.executable, '-B', '-m', 'omp_fluent_mcp.cli', 'stop-task', str(self.store.run_dir),
             '--scope', scope, '--reason', 'stop here'],
            cwd=self.root, env={**env, **self.transport.env}, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', 'replace'))
        return json.loads(proc.stdout)

    async def phase(self, layer, store=None):
        result = await self.call('set_workflow_phase', store=store, layer=layer)
        self.assertEqual(result['active_layer'], layer)

    async def preview(self, iterations, key):
        patch = {'iterations': iterations}
        result = await self.call('cfd_transaction', patch=patch, dry_run=True, status='preview')
        self.assertEqual(result['patch'], patch)
        return dict(patch=patch, preview_sha256=result['preview_sha256'], idempotency_key=key)

    async def connected_fixture(self):
        await self.call('create_run', decision='isolated simulator')
        await self.phase('solve')
        status = await self.call('run_status')
        self.assertEqual(status['active_grant']['grant_id'], 'autonomous')
        self.assertTrue((await self.call('connect'))['connected'])

    @scenario
    async def test_preview_stays_readonly_and_objective_pass_gate_blocks(self):
        await self.call('create_run', decision='preview only')
        await self.phase('solve')
        with self.unchanged():
            request = await self.preview(3, 'preview-only')
            self.assertFalse((await self.call('solve_monitor'))['connected'])
            await self.call('cfd_transaction', **request, error='not_connected')
        await self.phase('deliver')
        with self.unchanged():
            await self.call('approve_gate', gate_id='delivery', verdict='PASS', reason='missing evidence',
                            error='gate_blocked')
            status = await self.call('run_status')
            self.assertEqual(status['transactions'], [])
            delivery = next(gate for gate in status['gates'] if gate['gate_id'] == 'delivery')
            self.assertEqual(delivery['verdict'], 'UNKNOWN')
            self.assertFalse((await self.call('env_probe'))['backend_connected'])

    @scenario
    async def test_invalid_commit_replay_and_cross_run(self):
        await self.connected_fixture()
        first = await self.preview(3, 'first')
        with self.unchanged():
            rejected = await self.call('cfd_transaction', **first, dry_run=0, error='invalid_arguments')
            self.assertEqual(rejected['field'], 'dry_run')
            self.assertEqual((await self.call('solve_monitor'))['state']['iterations'], 0)
        original = await self.call('cfd_transaction', **first, status='committed')
        self.assertFalse(original['duplicate'])
        second = await self.preview(7, 'second')
        with self.unchanged():
            await self.call('cfd_transaction', **dict(second, preview_sha256=first['preview_sha256']), error='stale_preview')
        latest = await self.call('cfd_transaction', **second, status='committed')
        self.assertNotEqual(original['tx_id'], latest['tx_id'])
        other = RunStore(self.root / 'other')
        await self.call('create_run', store=other, decision='independent')
        await self.phase('solve', other)
        with self.unchanged(), self.unchanged(other):
            replay = await self.call('cfd_transaction', **first, status='committed')
            self.assertTrue(replay['duplicate'])
            self.assertEqual(replay['tx_id'], original['tx_id'])
            self.assertEqual(replay['readback']['iterations'], 3)
            await self.call('cfd_transaction', **dict(second, idempotency_key='first'), error='idempotency_conflict')
            await self.call('solve_control', store=other, action='interrupt', error='session_bound_to_other_run')
            await self.call('cfd_transaction', store=other, **first, error='session_bound_to_other_run')
            foreign = await self.call('run_status', store=other)
            self.assertEqual(foreign['transactions'], [])
            state = (await self.call('solve_monitor'))['state']
            self.assertEqual(state['iterations'], 7)
            self.assertFalse(state.get('interrupted'))

    @scenario
    async def test_unknown_freeze_autonomous_recover_and_owned_interrupt(self):
        await self.connected_fixture()
        request = await self.preview(5, 'interrupted')
        crash = await self.call('cfd_transaction', **request, simulate_crash_after_apply=True, status='unknown-interrupted')
        self.assertFalse(crash['command_outcome']['met'])
        with self.unchanged():
            self.assertEqual((await self.call('solve_monitor'))['state']['iterations'], 5)
            await self.call('cfd_transaction', **request, error='writes_frozen_interrupted')
            await self.call('solve_control', action='checkpoint', error='writes_frozen_interrupted')
        recovered = await self.call('recover_tx', tx_id=crash['tx_id'], resolution='mark-aborted', operator='autonomous')
        self.assertEqual(recovered['resolution'], 'mark-aborted')
        self.assertTrue((await self.call('solve_control', action='interrupt'))['interrupted'])
        with self.unchanged():
            self.assertTrue((await self.call('solve_monitor'))['state']['interrupted'])
            status = await self.call('run_status')
            self.assertIsNone(status['active_grant'])
            self.assertIs(status['task']['executable'], False)
            await self.call('cfd_transaction', **dict(request, idempotency_key='new'), error='permission_denied')

    @scenario
    async def test_durable_task_stop_fences_autonomous_connect(self):
        with patch.object(tempfile, 'tempdir', str(self.root)):
            project = prepare_synthetic_project(self.root, '04-species-transport')
        self.store = RunStore(project / 'runs' / 'current')
        await self.call('create_run', decision='stop fence check')
        stopped = await self.stop_cli('task')
        self.assertEqual(stopped['stop']['state'], 'requested')
        with self.unchanged():
            refused = await self.call('connect', error='task_stopped')
            self.assertIn('Do not retry', refused['next_step'])
            status = await self.call('run_status')
            self.assertEqual(status['task']['stop'], stopped['stop'])
            self.assertFalse(status['task']['executable'])
            self.assertIsNone(status['solve_job'])
            self.assertFalse((await self.call('env_probe'))['backend_connected'])
