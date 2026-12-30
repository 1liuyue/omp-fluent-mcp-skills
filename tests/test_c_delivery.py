"""Offline MCP mesh, diagnostic and delivery contracts on isolated Run ledgers."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from omp_platform.store import RunStore
from omp_platform.tx import freeze_spec_snapshot
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._assessment_run import freeze
from tests.test_pub_checkpoints import segmented


class DeliveryContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.root / 'config.toml')))
        self.enterContext(patch.object(tempfile, 'tempdir', tmp.name))
        from tests.workstation import isolated_workstation
        self.enterContext(isolated_workstation(self.root))
        self.server = self.session('primary')

    def session(self, session_id):
        return OmpMcpServer(session_id=session_id, allowed_roots=[self.root],
                            memory_root=self.root / 'memory', backend_mode='fake')

    def run_store(self, name='run'):
        store = RunStore(self.root / name)
        store.init_run(decision='offline MCP contract')
        return store

    def activate(self, store, *actions):
        return store.get_active_grant()

    def phase(self, store, layer, server=None):
        args = dict(run_dir=str(store.run_dir))
        result = (server or self.server).call_tool('set_workflow_phase', dict(args, layer=layer))
        self.assertEqual(result['status'], 'ok', result)
        return args

    def pitfall(self, args):
        return dict(args, title='Offline recovery', solver_type='pressure-based', turbulence='laminar',
                    error_code='CHECK', symptom_pattern='stagnation', minimal_fix='Check inlet.',
                    verified_result='Readback matched.', evidence_ref='tx-1')

    def test_frozen_writes_do_not_suppress_cross_layer_diagnostics(self):
        store = self.run_store()
        self.activate(store, 'mesh', 'deliver', 'solve')
        args = self.phase(store, 'all')
        self.server.call_tool('connect', args)
        step = self.root / 'model.step'
        step.write_bytes(b"ISO-10303-21;\n#1=MANIFOLD_SOLID_BREP('p',#2);\nEND-ISO-10303-21;\n")
        tx, _ = store.begin_transaction(idempotency_key='request', layer='solve', preview_sha256='P', request={})
        for state in ('pending', 'unknown-interrupted'):
            if state == 'unknown-interrupted':
                store.finalize_transaction(tx_id=tx['tx_id'], status=state, error={'code': 'power_loss'})
            gates = store.list_gates()
            for name, extra in (
                ('geometry_prepare', dict(step_path=str(step))), ('switch_to_solver', {}),
                ('figure_render', dict(figure_id='explore-unsafe')), ('report_build', {}),
                ('approve_gate', dict(gate_id='inputs', verdict='FAIL', reason='audit')),
                ('cleanup_run', dict(dry_run=False)), ('distill_pitfall', self.pitfall({})),
            ):
                with self.subTest(state=state, name=name):
                    blocked = self.server.call_tool(name, dict(args, **extra))
                    self.assertEqual(blocked.get('error_code'), 'writes_frozen_interrupted', blocked)
                    self.assertIn('run_status', blocked['next_step'])
                    self.assertEqual('recover-tx' in blocked['next_step'], state == 'unknown-interrupted')
            self.assertEqual(store.list_gates(), gates)
            self.assertEqual(store.has_unresolved_transactions()[0]['status'], state)
            self.assertEqual(self.server.call_tool('cleanup_run', args)['error_code'], 'run_interrupted')
        reader = self.session('other')
        self.assertEqual(reader.call_tool('geometry_audit', dict(step_path=str(step)))['status'], 'ok')
        for query, expected in (
            (dict(mode='field_coverage', planned_ids=['a'], observed_records=[]), 'FAIL'),
            (dict(mode='yplus', yplus_values=[0.1, 0.2]), 'EVIDENCE-COMPLETE'),
            (dict(mode='gci', phi_coarse=1, phi_medium=1, phi_fine=2, r21=2, r32=2), 'UNKNOWN'),
        ):
            result = reader.call_tool('validation_audit', query)
            self.assertEqual(result['verdict'], expected)
            self.assertTrue(result['command_outcome']['met'])
        self.assertEqual(store.list_gates(), gates)
        self.assertFalse(store.list_artifacts())
        self.assertIsNone(store.get_kv('solver_mode'))
        self.assertFalse((store.run_dir / 'work/exploratory_figures').exists())
        self.assertFalse((self.root / 'memory/candidates').exists())

    def test_explicit_paths_cannot_escape_the_allowed_root(self):
        store = self.run_store()
        args = self.phase(store, 'all')
        server = OmpMcpServer(session_id=self.server.session_id, backend_mode='fake', allowed_roots=[store.run_dir])
        outside = self.root / 'outside'
        outside.write_bytes(b'outside')
        for name, options in (
            ('geometry_audit', dict(step_path=str(outside))),
            ('geometry_prepare', dict(args, step_path=str(outside))),
            ('mesh_audit', dict(h5_path=str(outside))),
            ('figure_audit', dict(figure_path=str(outside))),
            ('figure_audit', dict(manifest_path=str(outside))),
            ('distill_pitfall', dict(self.pitfall(args), candidates_dir=str(self.root / 'candidates'))),
        ):
            with self.subTest(name=name, options=tuple(options)):
                result = server.call_tool(name, options)
                self.assertEqual(result.get('error_code'), 'path_security_error', result)
        self.assertEqual(outside.read_bytes(), b'outside')
        self.assertFalse(store.list_artifacts())
        self.assertFalse((self.root / 'candidates').exists())

    def test_project_quarantine_does_not_allow_a_standalone_target(self):
        store = freeze(self.root)
        self.activate(store, 'deliver')
        args = self.pitfall(self.phase(store, 'deliver'))
        outside = self.root / 'candidates'
        denied = self.server.call_tool('distill_pitfall', dict(args, candidates_dir=str(outside)))
        self.assertEqual(denied.get('error_code'), 'path_security_error', denied)
        self.assertFalse(outside.exists())
        quarantined = self.server.call_tool('distill_pitfall', args)
        self.assertEqual(quarantined['status'], 'quarantined', quarantined)
        card = Path(quarantined['candidate_path'])
        self.assertEqual(card.parent, store.run_dir.parent.parent / 'memory/candidates')
        self.assertTrue(card.is_file())
        self.assertFalse(store.list_transactions())
        self.assertIsNone(store.get_kv('solve_job'))

    def test_held_external_session_cannot_switch_or_clean_up(self):
        store = freeze(self.root)
        self.activate(store, 'mesh', 'solve', 'deliver', 'qualify')
        args = self.phase(store, 'all')
        self.assertEqual(self.server.call_tool('connect', args)['status'], 'ok')
        with store.reserve_execution('connection', 1, 60) as meter:
            meter.finish('session_exit_not_verified', verified_end=False)
        holds = store.external_holds()
        self.assertEqual(holds[0]['state'], 'unverified')
        for name, extra in [('switch_to_solver', {}), ('cleanup_run', dict(dry_run=False)),
                            ('figure_render', dict(figure_id='explore-held'))]:
            with self.subTest(name=name):
                result = self.server.call_tool(name, dict(args, **extra))
                self.assertIn('external_exit_unverified', str(result))
        self.assertIsNone(store.get_kv('solver_mode'))
        self.assertNotIn('mode', self.server.backend.read_state())
        self.assertEqual(store.external_holds(), holds)
        self.assertFalse((store.run_dir / 'work/exploratory_figures').exists())

    def test_cleanup_previews_only_verified_groups_and_never_replays_solve(self):
        store, (setup, old, mid, latest) = segmented(self.root)
        args = dict(self.phase(store, 'deliver'), keep_latest_checkpoints=2)
        folder = store.run_dir / 'solve/checkpoints'
        extra = folder / 'unattributed.dat.h5'
        extra.write_bytes(b'not part of a segment')
        obsolete = {f'solve/checkpoints/{old}{suffix}' for suffix in ('.cas.h5', '.dat.h5', '.ckpt.json')}
        job, txs = store.get_kv('solve_job'), store.list_transactions()
        plan = self.server.call_tool('cleanup_run', args)
        self.assertEqual(plan['status'], 'preview', plan)
        self.assertEqual(set(plan['planned_delete']), obsolete)
        self.assertFalse(plan['deleted'])
        self.assertTrue(all((store.run_dir / path).exists() for path in obsolete))
        applied = self.server.call_tool('cleanup_run', dict(args, dry_run=False))
        self.assertEqual(set(applied['deleted']), obsolete)
        self.assertFalse(any((store.run_dir / path).exists() for path in obsolete))
        self.assertFalse(self.server.call_tool('cleanup_run', dict(args, dry_run=False))['deleted'])
        for label in (setup, mid, latest):
            self.assertEqual(len(list(folder.glob(label + '.*'))), 3)
        final = store.run_dir / 'solve/final/final.dat.h5'
        final.write_bytes(b'changed')
        refused = self.server.call_tool('cleanup_run', dict(args, dry_run=False, keep_latest_checkpoints=1))
        self.assertEqual(refused['status'], 'error')
        self.assertTrue((folder / (mid + '.dat.h5')).exists())
        self.assertEqual(extra.read_bytes(), b'not part of a segment')
        self.assertEqual(store.get_kv('solve_job'), job)
        self.assertEqual(store.list_transactions(), txs)
        self.assertFalse(self.server.backend.connected)

    def test_read_only_evidence_and_reports_do_not_reopen_a_completed_job(self):
        store, _ = segmented(self.root)
        args = self.phase(store, 'deliver')
        reader = self.session('review')
        original_layer = store.get_session_layer(reader.session_id)
        job, txs = store.get_kv('solve_job'), store.list_transactions()
        grants, usage, arts = store.get_active_grant(), store.task_usage(), store.list_artifacts()
        observed = reader.call_tool('flux_audit', dict(args, observed_metrics={'mass.fluxes.inlet': 1.0, 'mass.fluxes.outlet': -0.1}))
        self.assertTrue(observed['exploratory'])
        self.assertEqual(observed['overall_verdict'], 'FAIL')
        for query in (args, dict(args, observed_metrics={})):
            replay = reader.call_tool('flux_audit', query)
            self.assertEqual(replay['overall_verdict'], 'EVIDENCE-COMPLETE', replay)
            self.assertEqual(replay['source']['tx_id'], job['detail'])
        mesh = reader.call_tool('mesh_audit', dict(args, boundary_areas={'inlet': 2.0},
                                min_cell_volume=1, min_orthogonal_quality=.5, max_skewness=.3, max_aspect_ratio=2))
        self.assertFalse(mesh['persisted'])
        self.assertEqual(mesh['handoff']['verdict'], 'UNKNOWN')
        self.assertIsNone(store.get_boundary_areas())
        self.assertEqual(store.list_artifacts(), arts)
        self.assertEqual(store.get_session_layer(reader.session_id), original_layer)
        self.assertEqual(reader.call_tool('report_build', args)['error_code'], 'layer_blocked')
        report = self.server.call_tool('report_build', args)
        self.assertTrue(report['command_outcome']['met'], report)
        self.assertTrue(Path(report['report_path']).is_file())
        self.assertEqual(report['assessment']['execution']['state'], 'completed')
        self.assertEqual(report['assessment']['transaction_integrity']['terminal_tx_id'], job['detail'])
        self.assertEqual(store.get_kv('solve_job'), job)
        self.assertEqual(store.list_transactions(), txs)
        self.assertEqual(store.get_active_grant(), grants)
        self.assertEqual(store.task_usage(), usage)
        self.assertFalse(reader.backend.connected or self.server.backend.connected)

    def test_geometry_is_scoped_and_idempotent_without_overwriting_inputs(self):
        store, other = self.run_store(), self.run_store('other')
        step = self.root / 'inputs' / 'part.step'
        step.parent.mkdir()
        original = b"ISO-10303-21;\n#1=MANIFOLD_SOLID_BREP('p\xff',#2);\nEND-ISO-10303-21;\n"
        step.write_bytes(original)
        self.activate(store, 'mesh')
        args = dict(self.phase(store, 'mesh'), step_path=str(step))
        peer = self.session('peer')
        self.phase(other, 'mesh', peer)
        for client, request in [(peer, args), (self.server, dict(args, run_dir=str(other.run_dir)))]:
            blocked = client.call_tool('geometry_prepare', request)
            self.assertEqual(blocked['error_code'], 'layer_blocked')
            self.assertEqual(blocked['suggested_layer'], 'mesh')
        self.assertFalse(other.list_artifacts())
        for output in ('../escape.step', 'NUL.step', 'bad.step.', 'stream:ads'):
            with self.subTest(output=output):
                result = self.server.call_tool('geometry_prepare', dict(args, output_name=output))
                self.assertEqual(result.get('error_code'), 'invalid_output_name', result)
        self.assertFalse(store.list_artifacts())
        result = self.server.call_tool('geometry_prepare', args)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['artifact']['sha256'], result['cleaned_sha256'])
        output = store.run_dir / 'setup/geometry/part_ascii.step'
        self.assertEqual(output.read_bytes(), original.replace(b'\xff', b'_'))
        self.assertEqual(step.read_bytes(), original)
        self.assertEqual(self.server.call_tool('geometry_prepare', args)['status'], 'ok')
        self.assertEqual(len(store.list_artifacts()), 1)
        store.revoke_active_grant()
        denied = self.server.call_tool('geometry_prepare', dict(args, output_name='late.step'))
        self.assertEqual(denied.get('error_code'), 'permission_denied', denied)
        self.assertFalse((output.parent / 'late.step').exists())

    def test_file_audit_keeps_unconfirmed_units_and_never_supplies_a_mesh_handoff(self):
        import h5py

        path = self.root / 'nodes.h5'
        with h5py.File(path, 'w') as grid:
            grid['meshes/1/nodes/coords/1'] = [[0., 0., 0.], [5., 10., 20.]]
        before = path.read_bytes()
        args = dict(h5_path=str(path))
        result = self.server.call_tool('mesh_audit', args)
        self.assertEqual(result['h5_audit']['coord_unit'], 'unknown')
        self.assertIsNone(result['h5_audit']['bbox_m'])
        self.assertEqual(result['h5_audit']['bbox_raw']['max'], [5., 10., 20.])
        confirmed = self.server.call_tool('mesh_audit', dict(args, declared_unit='mm'))
        self.assertEqual(confirmed['h5_audit']['bbox_m']['max'], [.005, .01, .02])
        self.assertEqual(confirmed['handoff']['verdict'], 'UNKNOWN')
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.server.backend.connected)

    def test_diagnostics_reject_unknown_run_and_do_not_invent_wall_evidence(self):
        missing = self.root / 'not-created'
        result = self.server.call_tool('mesh_audit', dict(run_dir=str(missing), min_cell_volume=1))
        self.assertEqual(result.get('error_code'), 'run_not_found', result)
        self.assertFalse(missing.exists())
        store = self.run_store()
        result = self.server.call_tool('mesh_audit', dict(run_dir=str(store.run_dir), profile='low_re_feedback'))
        self.assertEqual(result.get('error_code'), 'no_committed_solve', result)
        self.assertFalse(result['command_outcome']['met'])
        self.assertFalse(store.list_transactions())

    def test_missing_anchor_cannot_downgrade_a_frozen_run_to_standalone(self):
        store = self.run_store()
        spec = self.root / 'spec.json'
        spec.write_text('{"fluid":{"density_kg_m3":1.225}}')
        freeze_spec_snapshot(spec, store.run_dir)
        self.activate(store, 'mesh', 'deliver')
        step = self.root / 'part.step'
        step.write_bytes(b'ISO-10303-21;')
        args = self.phase(store, 'all')
        before = store.list_gates()
        with store._connect(write=True) as conn:
            conn.execute("DELETE FROM run_kv WHERE key='spec_snapshot_sha256'")
        for name, extra in (
            ('flux_audit', dict(observed_metrics={'mass_balance_rel_err': 0})),
            ('mesh_audit', {}), ('mesh_audit', dict(profile='low_re_feedback')),
            ('geometry_prepare', dict(step_path=str(step))),
            ('figure_render', dict(figure_id='explore-lost')), ('report_build', {}),
            ('approve_gate', dict(gate_id='inputs', verdict='FAIL', reason='audit')),
            ('cleanup_run', {}), ('cleanup_run', dict(dry_run=False)),
            ('distill_pitfall', self.pitfall({})),
        ):
            with self.subTest(name=name, extra=extra):
                response = self.server.call_tool(name, dict(args, **extra))
                self.assertEqual(response.get('error_code'), 'missing_snapshot_anchor', response)
        self.assertFalse(store.list_artifacts())
        self.assertEqual(store.list_gates(), before)
        self.assertFalse((store.run_dir / 'work/exploratory_figures').exists())
        self.assertFalse((self.root / 'memory/candidates').exists())

    def test_exploratory_recipe_is_not_an_image_or_delivery(self):
        store = self.run_store()
        args = self.phase(store, 'deliver')
        result = self.server.call_tool('figure_render', dict(args, figure_id='explore-first'))
        self.assertFalse(result['image_rendered'])
        self.assertFalse(result['delivery_eligible'])
        self.assertFalse(result['command_outcome']['met'])
        self.assertTrue(Path(result['recipe_path']).is_file())
        self.assertFalse(store.list_artifacts())
        self.assertFalse((store.run_dir / 'result/figures/figure_manifest.json').exists())
        self.assertFalse(self.server.backend.connected)

    def test_manifest_audit_sees_tamper_but_cannot_change_gates(self):
        store = self.run_store()
        args = self.phase(store, 'deliver')
        view = self.session('read')
        rendered = self.server.call_tool('figure_render', dict(args, figure_id='diagnosis'))
        self.assertFalse(rendered['image_rendered'])
        self.assertFalse(rendered['command_outcome']['met'])
        self.assertEqual({a['role'] for a in store.list_artifacts()}, {'figure_manifest', 'figure_recipe'})
        manifest = dict(manifest_path=rendered['manifest_path'])
        self.assertEqual(view.call_tool('figure_audit', manifest)['verdict'], 'EVIDENCE-COMPLETE')
        before = store.list_gates()
        Path(rendered['recipe_path']).write_text('{}')
        altered = view.call_tool('figure_audit', manifest)
        self.assertEqual(altered['verdict'], 'FAIL')
        self.assertTrue(altered['command_outcome']['met'])
        for verdict in ('PASS',):
            result = self.server.call_tool('approve_gate', dict(args, gate_id='delivery', verdict=verdict, reason='unverified'))
            self.assertEqual(result['error_code'], 'gate_blocked')
            self.assertFalse(result['command_outcome']['met'])
        for extra in ({}, {'reason': '  '}):
            result = self.server.call_tool('approve_gate', dict(args, gate_id='delivery', verdict='FAIL', **extra))
            self.assertEqual(result.get('error_code'), 'invalid_arguments', result)
        self.assertEqual(store.list_gates(), before)
        recorded = self.server.call_tool('approve_gate', dict(args, gate_id='delivery', verdict='FAIL',
                                                            reason='Recipe hash mismatch'))
        self.assertEqual(recorded['gate']['reason'], 'Recipe hash mismatch')
        self.assertEqual(next(g['verdict'] for g in store.list_gates() if g['gate_id'] == 'delivery'), 'FAIL')
        self.assertFalse(self.server.backend.connected)

    def test_candidate_quarantine_cannot_escape_into_another_run_or_default_root(self):
        store, other = self.run_store(), self.run_store('other')
        args = self.pitfall(self.phase(store, 'deliver'))
        for folder in (other.run_dir / 'input/candidates', other.run_dir / 'candidates',
                       self.root / 'inputs/candidates', self.root / 'pitfalls'):
            with self.subTest(folder=folder):
                result = self.server.call_tool('distill_pitfall', dict(args, candidates_dir=str(folder)))
                self.assertEqual(result.get('error_code'), 'path_security_error', result)
                self.assertFalse(folder.exists())
        outside = self.root / 'outside'
        restricted = OmpMcpServer(backend_mode='fake', allowed_roots=[store.run_dir], memory_root=outside)
        self.phase(store, 'deliver', restricted)
        result = restricted.call_tool('distill_pitfall', args)
        self.assertEqual(result.get('error_code'), 'path_security_error', result)
        self.assertFalse(outside.exists())
        safe = self.server.call_tool('distill_pitfall', args)
        self.assertEqual(safe['status'], 'quarantined', safe)
        candidate = Path(safe['candidate_path'])
        self.assertEqual(candidate.parent, self.root / 'memory/candidates')
        self.assertIn('quarantined: true', candidate.read_text(encoding='utf-8'))
        self.assertFalse(store.list_artifacts())

    def test_switch_requires_bound_session_and_backend_evidence(self):
        store, other = self.run_store(), self.run_store('other')
        args = self.phase(store, 'mesh')
        other_args = self.phase(other, 'mesh')
        self.activate(store, 'mesh', 'solve')
        self.activate(other, 'mesh', 'solve')
        self.assertEqual(self.server.call_tool('connect', args)['status'], 'ok')
        self.assertEqual(self.server.call_tool('switch_to_solver', other_args)['error_code'],
                         'session_bound_to_other_run')
        self.assertIsNone(other.get_kv('solver_mode'))
        backend = self.server.backend
        for switch, code in [(None, 'action_unsupported'),
                             (lambda: {'mode': 'meshing', 'switched': False}, 'solver_transition_unverified')]:
            with self.subTest(code=code), patch.object(backend, 'switch_to_solver', switch):
                response = self.server.call_tool('switch_to_solver', args)
                self.assertEqual(response.get('error_code'), code, response)
                self.assertIsNone(store.get_kv('solver_mode'))
                self.assertNotIn('mode', backend.read_state())
        success = self.server.call_tool('switch_to_solver', args)
        self.assertTrue(success['switched'])
        self.assertEqual(store.get_kv('solver_mode'), 'solver')
        self.assertEqual(backend.read_state()['iterations'], 0)
        self.assertEqual(store.list_transactions(), [])
        already = dict(mode='solver', switched=False, note='already_in_solver_mode',
                       server_info_file='private-session-details')
        with patch.object(backend, 'switch_to_solver', return_value=already):
            repeated = self.server.call_tool('switch_to_solver', args)
        self.assertFalse(repeated['switched'])
        self.assertEqual(repeated['note'], 'already_in_solver_mode')
        self.assertNotIn('private-session-details', str(repeated))
        with store.read_snapshot() as view, view._connect() as db:
            events = db.execute("SELECT detail_json FROM events WHERE action='switch_to_solver' AND mutating=1").fetchall()
        self.assertEqual(len(events), 1)
        self.assertNotIn('private-session-details', events[0][0])

    def test_switch_does_not_take_over_a_job_queued_after_connect(self):
        store = self.run_store()
        self.activate(store, 'mesh', 'solve', 'deliver', 'qualify')
        args = self.phase(store, 'mesh')
        self.assertEqual(self.server.call_tool('connect', args)['status'], 'ok')
        store.transition_solve_job('claimed-run', 'submit', grant_id=store.get_active_grant()['grant_id'],
                                   preview_sha256='offline')
        job = store.get_kv('solve_job')
        result = self.server.call_tool('switch_to_solver', args)
        self.assertEqual(result.get('error_code'), 'run_reserved_for_job', result)
        self.assertEqual(store.get_kv('solve_job'), job)
        self.assertNotIn('mode', self.server.backend.read_state())

    def test_switch_cannot_use_an_unbound_or_stopped_session(self):
        store = self.run_store()
        args = self.phase(store, 'mesh')
        self.activate(store, 'mesh', 'solve')
        self.server.call_tool('connect', {})
        with self.subTest('unbound'):
            result = self.server.call_tool('switch_to_solver', args)
            self.assertEqual(result.get('error_code'), 'session_bound_to_other_run', result)
        self.server.call_tool('disconnect')
        self.assertEqual(self.server.call_tool('connect', args)['status'], 'ok')
        self.phase(store, 'solve')
        self.assertEqual(self.server.call_tool('solve_control', dict(args, action='interrupt'))['status'], 'ok')
        self.phase(store, 'mesh')
        result = self.server.call_tool('switch_to_solver', args)
        self.assertEqual(result.get('error_code'), 'task_stopped', result)
        self.assertIn('Stop', result['next_step'])
        self.assertNotIn('mode', self.server.backend.read_state())
        self.assertIsNone(store.get_kv('solver_mode'))

    def test_field_extract_limits_rows_but_summarizes_every_component(self):
        result = self.server.call_tool('field_extract', dict(values=[[1, 2], [-5, 10]], sample_limit=1))
        self.assertEqual(result['sample']['sample'], [[1, 2]])
        self.assertEqual(result['stats'], dict(count=4, finite_count=4, nan_count=0, inf_count=0,
                                               non_numeric_count=0, min=-5, max=10, mean=2))
        scalar = self.server.call_tool('field_extract', dict(values=[1, 3], sample_limit=0))
        self.assertEqual(scalar['sample']['sample'], [])
        self.assertEqual(scalar['stats']['mean'], 2)
        self.assertIsNone(self.server.call_tool('field_extract', dict(values=[]))['stats']['mean'])
