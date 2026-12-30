"""Exercise project delivery, review and recovery replay without a Fluent installation."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.convergence.window import StabilityWindow
from omp_platform.memory.learning import trial_observations
from omp_platform.store import RunStore
from omp_platform.tx.binding import compute_preview_sha256
from omp_platform.tx.segments import transaction_request
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project


class MemoryLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.root / 'user/config.toml')))
        self.public = self.root / 'public'
        self.project = prepare_synthetic_project(self.root, '04-species-transport', slug='replay')
        self.quarantine = self.project / 'memory/candidates'
        self.store = RunStore(self.project / 'runs/offline')
        self.server = self.new_session()
        self.assertEqual(self.call('create_run', decision='复核单变量恢复')['status'], 'ok')

    def new_session(self):
        return OmpMcpServer(backend_mode='fake', allowed_roots=[self.root], memory_root=self.public)

    def call(self, name, **args):
        return self.server.call_tool(name, dict(run_dir=str(self.store.run_dir), **args))

    def phase(self, layer):
        result = self.call('set_workflow_phase', layer=layer)
        self.assertEqual(result['status'], 'ok', result)

    def authorize(self):
        return self.store.get_active_grant()

    def start_recovery(self):
        self.authorize()
        self.phase('solve')
        self.assertEqual(self.server.backend.backend_status, 'simulated')
        self.call('connect')

    def adjust(self, key, value, *, control='urf_pressure', symptom='stagnation', mismatch=False, crash=False):
        request = dict(symptom=symptom, current_residual=.1, proposed_changes={control: value})
        op = dict(recovery=request)
        preview = self.call('cfd_transaction', dry_run=True, patch=op)
        self.assertEqual(preview['status'], 'preview', preview)
        self.server.backend.fail_readback = mismatch
        result = self.call('cfd_transaction', patch=op, preview_sha256=preview['preview_sha256'],
                           idempotency_key=key, simulate_crash_after_apply=crash)
        expected = 'unknown-interrupted' if crash else 'rolled_back' if mismatch else 'committed'
        self.assertEqual(result['status'], expected, result)
        return result['tx_id']

    def deliver(self):
        self.phase('deliver')
        report = self.call('report_build')
        self.assertEqual(report['status'], 'ok', report)
        return report['memory_learning']

    def candidate_events(self):
        history = self.call('memory_query', mode='history')['items']
        return [event['detail'] for event in history if event['action'] == 'memory_candidate']

    def learn_pair(self):
        self.start_recovery()
        failed = self.adjust('first', .3, mismatch=True)
        fixed = self.adjust('retry', .2)
        learned = self.deliver()
        self.assertEqual(learned['status'], 'quarantined', learned)
        item, = learned['items']
        event, = self.candidate_events()
        self.assertEqual((event['related_tx'], event['tx_id']), (failed, fixed))
        self.assertIs(event['simulated'], True)
        return item, event

    def distill(self, **fields):
        card = dict(title='Relaxation readback', solver_type='pressure-based', turbulence='sst',
                    error_code='readback_mismatch', symptom_pattern='pressure setting mismatch',
                    minimal_fix='Verify one relaxation setting against its readback.',
                    verified_result='Setting confirmed, numerical convergence not assessed.',
                    evidence_ref='review-case-17')
        return self.call('distill_pitfall', **{**card, **fields})

    def promote(self, path, reviewer='Reviewer Lin', pitfall_id='PF-REPLAY-SETTING', *, run_dir=None, keep=False):
        options = ['--run-dir', str(run_dir)] if run_dir is not None else []
        if keep:
            options.append('--keep-candidate')
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = cli_main(['memory', 'promote-pitfall', str(path), '--target-dir', str(self.public / 'pitfalls'),
                           '--id', pitfall_id, '--reviewer', reviewer, *options])
        return rc, json.loads((stderr if rc else stdout).getvalue())

    def archived_candidate(self):
        """Synthetic archived solver rows only. No solver invocation or live qualification claim."""
        self.authorize()
        self.phase('solve')
        for index, value in enumerate((.3, .2)):
            recovery = dict(symptom='stagnation', current_residual=.1, proposed_changes={'urf_pressure': value})
            preview = self.call('cfd_transaction', dry_run=True, patch=dict(recovery=recovery))
            self.assertEqual(preview['status'], 'preview', preview)
            request = transaction_request(preview)
            request['backend'] = 'pyfluent-24.2.0'
            request['context'].update(
                required_actions=['solve', 'recover'], session=dict(mode='solver', dimension=3, cores=1),
                capabilities=dict(product_version='24.2.0', dimension=3, mode='solver', service_pack=0,
                                  build_id='offline-test-archive', pyfluent_version='test', profile_sha256='a' * 64,
                                  profile_status='matched_receipts', operations=[
                                      dict(operation='set_relaxation', state='verified_live', available=True,
                                           evidence='synthetic-archive', values=dict(coupling='SIMPLE',
                                                                                    parameters={'urf_pressure': value}))]))
            digest = compute_preview_sha256(dict(request, layer='solve', run_id=self.store.run_dir.name,
                                                 spec_sha256=preview['spec_sha256']))
            tx, _ = self.store.begin_transaction(idempotency_key=f'archive-{index}', layer='solve', request=request,
                                                 preview_sha256=digest, required_actions=['solve', 'recover'],
                                                 grant_id=self.store.get_active_grant()['grant_id'])
            if not index:
                error = dict(stage='apply_or_readback', detail="ValueError: readback mismatch: ['urf_pressure']",
                             rollback=dict(verified=True, checkpoint_ref='cp-old'))
                self.store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back', checkpoint_ref='cp-old',
                                                error=error)
            else:
                self.store.finalize_transaction(tx_id=tx['tx_id'], status='committed', checkpoint_ref='cp-new',
                                                readback={'urf_pressure': value})
        item, = self.deliver()['items']
        return Path(item['candidate_path'])

    def test_automatic_review_binds_original_anchored_run_and_never_promotes_twice(self):
        path = self.archived_candidate()
        other = self.project / 'runs/other'
        created = self.server.call_tool('create_run', dict(run_dir=str(other), decision='独立复核'))
        self.assertEqual(created['status'], 'ok', created)
        unanchored = self.project / 'runs/unanchored'
        RunStore(unanchored).init_run(decision='无冻结快照')
        for run_dir, code in ((None, 'candidate_run_required'), (other, 'candidate_evidence_mismatch'),
                              (unanchored, 'candidate_evidence_mismatch')):
            with self.subTest(run_dir=run_dir):
                rc, result = self.promote(path, run_dir=run_dir)
                self.assertNotEqual(rc, 0, result)
                self.assertEqual(result['error_code'], code)
                self.assertTrue(path.is_file())
        rc, result = self.promote(path, run_dir=self.store.run_dir, keep=True)
        self.assertEqual(rc, 0, result)
        self.assertTrue(path.is_file())
        rc, result = self.promote(path, run_dir=self.store.run_dir, pitfall_id='PF-REPLAY-DUPLICATE')
        self.assertNotEqual(rc, 0, result)
        self.assertEqual(result['error_code'], 'pitfall_exists')
        self.assertEqual(self.deliver()['items'], [])

    def test_edited_receipt_content_is_not_certified_by_unchanged_digest(self):
        path = self.archived_candidate()
        with path.open('a', encoding='utf-8') as stream:
            stream.write('Additional unverified claim.')
        rc, result = self.promote(path, run_dir=self.store.run_dir)
        self.assertNotEqual(rc, 0, result)
        self.assertEqual(result['error_code'], 'candidate_evidence_mismatch')
        self.assertTrue(path.is_file())

    def test_identical_manual_retry_is_idempotent_but_distinct_evidence_survives(self):
        self.authorize()
        self.phase('deliver')
        first = self.distill()
        self.assertEqual(self.distill()['card_id'], first['card_id'])
        second = self.distill(evidence_ref='review-case-18')
        self.assertNotEqual(second['card_id'], first['card_id'])
        self.assertEqual(self.promote(first['candidate_path'])[0], 0)
        self.assertEqual(self.distill(evidence_ref='review-case-18')['card_id'], second['card_id'])

    def test_authorized_delivery_deduplicates_across_sessions_without_conferring_eligibility(self):
        self.assertEqual(self.distill()['error_code'], 'layer_blocked')
        self.phase('deliver')
        item, event = self.learn_pair()
        path = Path(item['candidate_path'])
        self.assertEqual(path.parent, self.quarantine)
        original = path.read_bytes()
        self.assertNotIn(str(self.root), original.decode())
        self.assertNotIn(b'__corrupted__', original)
        self.server = self.new_session()
        self.assertEqual(self.deliver()['items'], [])
        self.assertEqual(self.candidate_events(), [event])
        self.assertEqual(list(self.quarantine.glob('*.md')), [path])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.call('memory_query', mode='l2', card_id=item['card_id'])['error_code'], 'card_not_found')
        before = self.store.list_gates(), self.store.get_active_grant(), self.store.get_recovery_state()
        use = dict(stage='L3', card_id=item['card_id'], revision=event['digest'], decision='adopted',
                   reason='按回执复核')
        self.assertEqual(self.call('report_build', memory_decisions=[use])['error_code'], 'card_not_found')
        rc, result = self.promote(path)
        self.assertNotEqual(rc, 0)
        self.assertEqual(result['error_code'], 'simulated_evidence')
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(before, (self.store.list_gates(), self.store.get_active_grant(), self.store.get_recovery_state()))

    def test_operator_abort_is_not_a_verified_rollback_even_after_successful_retry(self):
        self.start_recovery()
        interrupted = self.adjust('interrupted', .3, crash=True)
        self.phase('deliver')
        self.assertEqual(self.call('report_build')['error_code'], 'writes_frozen_interrupted')
        resolved = self.store.recover_transaction(tx_id=interrupted, resolution='mark-aborted', operator='operator')
        self.assertEqual(resolved['outcome'], 'operator_aborted')
        self.phase('solve')
        self.adjust('retry', .2)
        self.assertEqual(self.deliver()['status'], 'no_new_evidence')
        self.assertEqual(self.candidate_events(), [])
        self.assertFalse(any(self.quarantine.glob('*.md')))

    def test_only_the_adjacent_failure_with_matching_symptom_and_control_can_be_learned(self):
        self.start_recovery()
        self.adjust('first', .3, mismatch=True)
        self.adjust('unrelated', .6, control='urf_momentum', symptom='divergence', mismatch=True)
        self.adjust('retry', .2)
        self.assertEqual([t['outcome'] for t in self.store.list_transactions()],
                         ['rollback_verified', 'rollback_verified', 'committed'])
        self.assertEqual(self.deliver()['status'], 'no_new_evidence')
        self.assertEqual(self.candidate_events(), [])

    def test_replaying_same_value_is_not_an_adjusted_success(self):
        self.start_recovery()
        self.adjust('first', .3, mismatch=True)
        self.adjust('retry', .3)
        self.assertEqual(self.deliver()['items'], [])
        self.assertEqual(self.candidate_events(), [])

    def test_review_is_required_before_a_manual_candidate_is_recalled(self):
        self.authorize()
        self.phase('deliver')
        item = self.distill()
        path = Path(item['candidate_path'])
        query = dict(mode='pitfalls', error_text='pressure setting mismatch')
        self.assertEqual(self.call('memory_query', **query)['items'], [])
        self.assertEqual(self.promote(path, reviewer='  ')[1]['error_code'], 'missing_reviewer')
        self.assertTrue(path.is_file())
        rc, result = self.promote(path)
        self.assertEqual(rc, 0, result)
        self.assertFalse(path.exists())
        hit, = self.call('memory_query', **query)['items']
        self.assertEqual(hit['id'], 'omp-public/pitfalls/PF-REPLAY-SETTING')
        card = self.call('memory_query', mode='l2', card_id=hit['id'])['card']
        self.assertIn('review-case-17', card['body'])
        self.assertEqual(card['kind'], 'pitfall')

    def test_mcp_cannot_reclassify_a_simulated_receipt_as_manual_evidence_for_promotion(self):
        _, event = self.learn_pair()
        for key in ('evidence_ref', 'verified_result', 'solver_type'):
            with self.subTest(field=key):
                repeated = self.distill(**{key: 'receipt-' + event['digest']})
                self.assertEqual(repeated.get('error_code'), 'reserved_evidence_ref', repeated)
                self.assertEqual(len(list(self.quarantine.glob('*.md'))), 1)
        self.assertFalse(any(self.public.rglob('*.md')))

    def test_lost_simulation_marker_does_not_upgrade_the_underlying_receipt(self):
        item, event = self.learn_pair()
        path = Path(item['candidate_path'])
        _, header, body = path.read_text(encoding='utf-8').split('---', 2)
        meta = yaml.safe_load(header)
        self.assertEqual(meta['receipt_digest'], event['digest'])
        self.assertIs(meta.pop('simulated'), True)
        path.write_text('---\n' + yaml.safe_dump(meta) + '---' + body, encoding='utf-8')
        for run_dir in (None, self.store.run_dir):
            rc, result = self.promote(path, run_dir=run_dir)
            self.assertNotEqual(rc, 0, result)
            self.assertIn(result['error_code'], {'simulated_evidence', 'candidate_run_required', 'candidate_evidence_mismatch'})
        self.assertTrue(path.is_file())
        self.assertFalse(any(self.public.rglob('*.md')))

    def test_distillation_rejects_local_paths_and_secrets_before_writing(self):
        self.authorize()
        self.phase('deliver')
        for evidence in (r'C:\private\run.trn', 'password=synthetic-test-only', 'C:/private/run.trn',
                         '1055@localhost', '//example-host/share/reload.log', '/tmp/private/reload.log'):
            with self.subTest(evidence=evidence):
                result = self.distill(evidence_ref=evidence)
                self.assertEqual(result.get('error_code'), 'unsanitized_content', result)
                self.assertNotIn(evidence, str(result))
                self.assertFalse(any(self.quarantine.glob('*.md')))

    def test_promotion_rechecks_edited_metadata_and_reviewer_before_publication(self):
        self.authorize()
        self.phase('deliver')
        for field in ('body', 'tags', 'reviewer'):
            with self.subTest(field=field):
                path = Path(self.distill(evidence_ref=f'review-{field}')['candidate_path'])
                secret = 'password=synthetic-test-only'
                if field == 'tags':
                    _, header, body = path.read_text(encoding='utf-8').split('---', 2)
                    meta = yaml.safe_load(header)
                    meta['tags'].append(secret)
                    path.write_text('---\n' + yaml.safe_dump(meta) + '---' + body, encoding='utf-8')
                elif field == 'body':
                    with path.open('a', encoding='utf-8') as stream:
                        stream.write(secret)
                pitfall_id = f'PF-REVIEW-{field.upper()}'
                rc, result = self.promote(path, reviewer=secret if field == 'reviewer' else 'Reviewer Lin',
                                          pitfall_id=pitfall_id)
                self.assertNotEqual(rc, 0, result)
                self.assertEqual(result['error_code'], 'unsanitized_content')
                self.assertNotIn(secret, str(result))
                self.assertTrue(path.is_file())
                self.assertFalse((self.public / 'pitfalls' / f'{pitfall_id}.md').exists())

    def _measured_trial(self, *, signal="stagnation", order=(0, 1, 2)):
        self.authorize()
        change = {'urf_pressure': .2}
        cfg = dict(policy_version=3, window=2, consecutive=2, min_span_iterations=50,
                   residual_limits={'continuity': .001}, recovery=[change])
        spec = dict(execution=dict(stages=[dict(monitor=cfg)]))
        rows = []
        for ratios in ([10.] * 6, [5., 3.] + [.5] * 6):
            tracker = StabilityWindow(cfg, {'flow': (.01, 0.)})
            for ratio in ratios:
                rows.append(tracker.observe(10 * (len(rows) + 1), {'continuity': ratio * .001},
                                            {'mass': (0., .01)}, {'flow': 1.}))
        self.assertEqual(rows[5]['decision'], 'recover')
        if signal != "stagnation":
            rows[5]["diagnosis"]["signals"] = [signal]
        rows[7].update(trial_ratio_before=10., trial_ratio_after=4.)
        self.assertEqual(rows[-1]['decision'], 'converged')
        snapshot = self.store.get_kv('spec_snapshot_sha256')
        segments = [(dict(iterate_stage=0, first_batch=1), rows[:6]),
                    (dict(recovery_stage=0, before=10.), []),
                    (dict(iterate_stage=0, first_batch=7), rows[6:])]
        recoveries = []
        for position, (number, (operation, batches)) in enumerate(zip(order, segments, strict=True)):
            checkpoint = f'checkpoint-{position}'
            tx, _ = self.store.begin_transaction(
                idempotency_key=f'job:part:{number}', layer='solve', preview_sha256='a' * 64,
                request=dict(segment=number, operation=operation, checkpoint=checkpoint, snapshot_sha256=snapshot))
            for i, row in enumerate(batches, operation.get('first_batch', 1)):
                row.update(tx_id=tx['tx_id'], stage=0, batch=i, checkpoint=checkpoint)
            if 'recovery_stage' in operation:
                recoveries.append(dict(tx_id=tx['tx_id'], checkpoint=checkpoint, stage=0, batch=6, change=change))
            readback = dict(segment=number, stage=0, resume_ref=f'checkpoint-{position + 1}',
                            batches=batches, methods=dict(recoveries=recoveries))
            self.store.finalize_transaction(tx_id=tx['tx_id'], status='committed', checkpoint_ref=checkpoint,
                                            readback=readback)
        terminal, _ = self.store.begin_transaction(
            idempotency_key='job', layer='solve', preview_sha256='a' * 64,
            request=dict(patch=dict(solve_spec=True), snapshot_sha256=snapshot))
        self.store.finalize_transaction(tx_id=terminal['tx_id'], status='committed', checkpoint_ref='checkpoint-3',
                                        readback=dict(stages_verified=1))
        source = dict(tx_id=terminal['tx_id'], receipt_sha256='b' * 64)
        transactions = self.store.list_transactions()

        def observed(step):
            receipt = dict(methods=dict(recoveries=[step], reloaded_recovery=change), stages=[dict(batches=rows)])
            return list(trial_observations(receipt, source, spec, transactions))

        return observed, recoveries[0], rows[0]

    def test_contradictory_signal_cannot_be_learned_as_stagnation(self):
        observed, adjustment, _ = self._measured_trial(signal="oscillation")
        self.assertEqual(observed(adjustment), [])

    def test_gap_before_adjustment_cannot_form_a_contiguous_trial(self):
        observed, adjustment, _ = self._measured_trial(order=(0, 2, 3))
        self.assertEqual(observed(adjustment), [])

    def test_measured_trial_requires_the_actual_adjustment_segment_not_an_iteration_checkpoint(self):
        observed, adjustment, first = self._measured_trial()
        self.assertEqual([r['tx_id'] for r in observed(adjustment)], [adjustment['tx_id']])
        self.assertEqual(observed(dict(adjustment, checkpoint=first['checkpoint'])), [])
        self.assertEqual(observed(dict(adjustment, tx_id=first['tx_id'], checkpoint=first['checkpoint'])), [])
