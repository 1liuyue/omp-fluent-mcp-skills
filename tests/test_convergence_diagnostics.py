"""Offline signal discrimination, effective memory routing and read-only monitoring."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.convergence.diagnostics import monitor_diagnosis
from omp_platform.convergence.window import StabilityWindow
from omp_platform.jobs.supervision import SolveGuard
from omp_platform.memory import MemoryStore, resolve_default_memory_root
from omp_platform.memory.context import MemoryContext
from omp_platform.memory.history import render_history
from omp_platform.memory.incidents import recall_diagnosis
from omp_platform.memory.orchestrator import recommend
from omp_platform.store import RunStore
from pyfluent_mcp_compat.server import OmpMcpServer
from scripts.replay_convergence import scan_transcript


def samples(values, *, target=None, balance=None, dominant=None, step=10, **policy):
    cfg = dict(policy_version=3, window=2, min_span_iterations=50, consecutive=3, stagnation_drop=.02,
               residual_limits={'continuity': .001, 'k': .001})
    tracker = StabilityWindow({**cfg, **policy}, {'target:pressure': (.01, 0.)})
    return [tracker.observe((i+1)*step, {'continuity': v*.001, 'k': (dominant or .1)*.001},
                            {'mass': (balance[i] if balance else 0., .01)},
                            {'target:pressure': target[i] if target else 1.})
            for i, v in enumerate(values)]


class TestDiagnostics(unittest.TestCase):
    def test_trend_requires_fresh_samples_and_measured_span(self):
        for span, step, count in ((50, 1, 51), (50, 25, 6), (60, 10, 7)):
            rows = samples([10.]*count, step=step, min_span_iterations=span)
            self.assertFalse(any(r['diagnosis']['signals'] for r in rows[:-1]))
            self.assertEqual(rows[-1]['diagnosis']['signals'], ['stagnation'])
            self.assertEqual(rows[-1]['decision'], 'continue')
        self.assertEqual(samples([10.]*4, step=25, policy_version=2,
                                 recovery=[{'urf_pressure': .2}])[-1]['decision'], 'recover')
        self.assertEqual(samples([10.]*6, recovery=[{'urf_pressure': .2}])[-1]['decision'], 'recover')

    def test_oscillation_under_larger_plateau_blocks_automatic_recovery(self):
        for cycle in ([10., .2], [.2, 10.]):
            self.assertEqual(samples(cycle*3)[-1]['diagnosis']['signals'], ['oscillation'])
        row = samples([2., 4.]*3, dominant=20., recovery=[{'urf_pressure': .2}])[-1]
        d = row['diagnosis']
        self.assertEqual(d['signals'], ['oscillation', 'stagnation'])
        self.assertEqual(d['evidence']['oscillation']['residual:continuity']['reversals'], 4)
        self.assertEqual(row['decision'], 'continue')
        receipt = recall_diagnosis(None, d)
        self.assertEqual([k.split('/')[-1] for k in receipt['recommended_ids'][:2]],
                         ['residual-oscillation-diagnosis', 'residual-stagnation-diagnosis'])

    def test_noise_spike_damping_sustained_growth_and_flat_low_values(self):
        for series in ([.2, .8]*4, [2., 2., 6., 2., 2., 2.], [8., 12., 6., 7., 2., 2.5],
                       [10., 20., 10., 20., 30., 40.], [5., 4., 3., 2., 1., .1]):
            with self.subTest(series=series):
                self.assertFalse(samples(series)[-1]['diagnosis']['signals'])
        self.assertEqual(samples([.2, .8]*4)[-1]['decision'], 'converged')
        row = samples([2., 4., 8., 16., 32., 64.], recovery=[{'urf_momentum': .5}])[-1]
        self.assertEqual(row['diagnosis']['signals'], ['divergence'])
        self.assertEqual(row['decision'], 'continue')

    def test_persistent_same_conflict_only_and_return_to_normal(self):
        rows = samples([.5, .5, 2.] + [.5]*10, balance=[.02]*6+[0.]*7)
        self.assertFalse(any(r['diagnosis']['signals'] for r in rows[:5]))
        self.assertEqual(rows[5]['diagnosis']['evidence']['false_convergence']['balance:mass']['consecutive'], 3)
        self.assertFalse(rows[6]['diagnosis']['signals'])
        self.assertEqual(rows[-1]['decision'], 'converged')
        rows = samples([.5]*8, target=[1., 2.]*4)
        self.assertEqual(rows[5]['diagnosis']['signals'], ['oscillation'])
        self.assertEqual(rows[7]['diagnosis']['signals'], ['oscillation', 'false_convergence'])
        self.assertIn('target:pressure', rows[7]['diagnosis']['evidence']['false_convergence'])
        self.assertEqual(rows[7]['decision'], 'continue')
        drift = samples([.5]*8, target=list(range(8)))[-1]
        self.assertEqual(drift['diagnosis']['signals'], ['false_convergence'])

    def test_missing_and_overridden_decisions_are_never_released(self):
        self.assertEqual(monitor_diagnosis(None)['state'], 'unknown')
        row = samples([.2]*8)[-1]
        self.assertEqual(monitor_diagnosis(row, job_state='blocked')['state'], 'blocked')
        row.update(decision='continue', reasons=['unstable_study_monitors'])
        self.assertEqual(monitor_diagnosis(row)['state'], 'stabilizing')
        row['reasons'].append('iteration_limit')
        self.assertEqual(monitor_diagnosis(row)['state'], 'iteration_limit')

    def test_residual_only_stream_resets_and_rejects_bad_rows(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'history.trn'
            header = 'iter continuity time/iter\n'
            lines = [f'{i} {0.002 if i%2 else 0.004} 0:00:00\n' for i in range(1, 55)]
            limits = dict(continuity=.001)
            path.write_text(header+''.join(lines))
            result = scan_transcript(path, limits)
            self.assertEqual(result['false_convergence'], 'unknown')
            event, = result['incidents']
            self.assertEqual(event['diagnosis']['signals'], ['oscillation'])
            self.assertIn('residual-oscillation-diagnosis', event['memory']['recommended_ids'][0])
            path.write_text(header+''.join(lines[:30]+lines[:30]))
            self.assertEqual(scan_transcript(path, limits)['status'], 'insufficient_history')
            path.write_text(header+''.join(lines)+'55 nan 0:00:00\n')
            self.assertEqual(scan_transcript(path, limits)['incidents'], [])
            with self.assertRaises(ValueError):
                scan_transcript(path, dict(energy=.001))


class TestDiagnosticMemory(unittest.TestCase):
    def test_scoped_recommendations_and_natural_language(self):
        cards = MemoryStore(resolve_default_memory_root())
        for query, topic in [('残差一直停滞，残差不降怎么办', 'residual-stagnation-diagnosis'),
                             ('残差震荡怎么办', 'residual-oscillation-diagnosis'),
                             ('残差达标但流量不守恒', 'false-convergence-diagnosis'),
                             ('残差收敛标准', 'residual-convergence-criteria'),
                             ('稳定窗口够长吗', 'convergence-stability-window'),
                             ('瞬态收敛要看什么', 'transient-convergence'),
                             ('监控量怎么选', 'convergence-monitor-selection')]:
            with self.subTest(query=query):
                self.assertEqual(cards.recall_l1(stage='L3', query=query)[0]['id'].split('/')[-1], topic)
        scope = MemoryContext(cards, dict(physics=dict(time_mode='transient')), '', None)
        self.assertEqual([c['id'] for c in recommend(scope,'L3')['convergence']],
                         ['omp-public/concepts/transient-convergence'])
        self.assertNotIn('convergence', recommend(scope, 'L2'))

    def test_effective_overlay_without_body_and_missing_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = resolve_default_memory_root()
            topic = 'heuristics/residual-oscillation-diagnosis'
            content = (base / (topic + '.md')).read_text(encoding='utf-8')
            overlay = content.replace('id: omp-public/', 'id: user/example\noverrides: omp-public/')
            (Path(tmp) / 'overlay.md').write_text(overlay, encoding='utf-8')
            cards = MemoryStore(base, user_overlay=tmp)
            hit, = cards.topic_summaries([topic], stage='L3', context='')
            self.assertEqual(hit['id'], 'user/example')
            self.assertNotIn('body', hit)
            self.assertEqual(cards.topic_summaries([topic], stage='L1', context=''), [])
            with patch('omp_platform.memory.incidents.open_memory', side_effect=ValueError('unavailable')):
                r = recall_diagnosis(None, samples([2.,4.]*3)[-1]['diagnosis'])
                self.assertEqual((r['status'], r['recommended_ids']), ('unavailable', []))

    def test_worker_heartbeat_history_and_read_only_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = RunStore(root)
            store.init_run(decision='monitor')
            proposal = store.propose_grant(scope='write-approved', allow_actions=['solve'])
            grant = store.approve_grant_oob(nonce=proposal['challenge_nonce'], grantor='test')
            store.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256='P')
            store.transition_solve_job('J', 'claim', worker='W')
            guard = SolveGuard(store, 'W', grant, {}, 'tx')
            client = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
            args = dict(run_dir=str(root))
            episode = None
            for row in samples([2., 4.]*5):
                episode = recall_diagnosis(store, row['diagnosis'], episode, in_worker=True)
                if episode:
                    row['diagnostic_memory'] = episode
                guard.publish(row)
            latest = client.call_tool('solve_monitor', args)['diagnosis']
            self.assertEqual(latest['signals'], ['oscillation'])
            self.assertEqual(latest['iteration'], 100)
            self.assertEqual(latest['memory']['iteration'], 60)
            for symptom in ('oscillation', 'false_convergence', 'divergence'):
                result = client.call_tool('recovery_diagnose', dict(args, symptom=symptom,
                                          proposed_changes={'urf_pressure':.25}, current_residual=2.))
                self.assertEqual(result['action'], 'review_only')
                self.assertFalse(result['persisted'])
                self.assertNotIn('frozen_worker_step', result['memory'])
            events = client.call_tool('memory_query', dict(args, mode='history'))['items']
            self.assertEqual(len(events), 1)
            self.assertIn('residual-oscillation-diagnosis', render_history(events))
            self.assertIsNone(store.get_recovery_state())
            self.assertFalse(store.list_transactions())
