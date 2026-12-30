"""Regression cases for stage advice, explicit search and private namespace isolation."""
import contextlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from demo.pyfluent_cases import run_memory_recall_demo
from tests._demo_fixtures import prepare_synthetic_project as prepare_case_project


def prepare(root: Path, slug: str, *, tracer: bool) -> Path:
    return prepare_case_project(root, '04-species-transport' if tracer else '06-exhaust-system-ftm', slug=slug)
from omp_fluent_mcp import worker
from omp_fluent_mcp.cli import main
from omp_platform.memory import MemoryStore, resolve_default_memory_root
from omp_platform.memory.context import MemoryContext
from omp_platform.memory.orchestrator import recommend
from omp_platform.meshing import MESH_PROFILES, evaluate_mesh_quality
from omp_platform.project import init_project
from omp_platform.store import RunStore
from pyfluent_mcp_compat.server import OmpMcpServer


QUERIES = [
    ('L1', '烟囱流场仿真与示踪剂的完整流场仿真', 'tracer-gas-dilution-method duct-flow-distortion-metrics'),
    ('L1', '烟囱', 'duct-flow-distortion-metrics'),
    ('L2', '近壁网格的第一层高度怎么确定', 'yplus-wall-treatment'),
    ('L2', 'y+', 'yplus-wall-treatment'),
    ('L2', '划网格时出现负体积怎么办', 'mesh-quality-standards'),
    ('L3', '示踪剂', 'tracer-gas-dilution-method'),
    ('L3', '示踪气体', 'tracer-gas-dilution-method'),
    ('L3', '为什么连续性方程残差一直居高不下', 'continuity-residual-scaling'),
    ('L4', 'RSD', 'duct-flow-distortion-metrics tracer-gas-dilution-method'),
    ('L4', '出口浓度用面积平均还是质量流量加权', 'postprocessing-averaging'),
    ('L5', '色标', 'postprocessing-averaging'),
    ('L5', '平滑', 'postprocessing-averaging'),
    ('error', '压力出口回流组分设置报错', 'PF-OUTLET-BACKFLOW-SPECIES'),
    ('error', 'Error: unbound variable pm/boundaries in flux report', 'PF-FLUX-PM-BOUNDARIES'),
    ('L1', '烟气通道内偏流角有多大', 'duct-flow-distortion-metrics'),
    ('L1', '测点布置能不能用示踪气代替速度测量', 'tracer-gas-dilution-method'),
    ('L2', '第一层网格要多厚', 'yplus-wall-treatment'),
    ('L2', '最小正交质量为什么不合格', 'mesh-quality-standards'),
    ('L3', 'SF6的施密特数取多少', 'tracer-gas-dilution-method'),
    ('L3', '为什么求解突然发散了', 'divergence-recovery-matrix'),
    ('L4', '各点浓度的相对标准差怎么计算', 'tracer-gas-dilution-method'),
    ('L5', '论文图多工况要共用颜色范围吗', 'postprocessing-averaging'),
    ('L5', 'How to smooth my contours?', 'postprocessing-averaging'),
    ('L2', 'Ｙ＋', 'yplus-wall-treatment'),
    ('L4', 'pressure drop and mass flow weighted average', 'postprocessing-averaging'),
]
NEGATIVE = [
    ('L2', '示踪剂'),
    ('L1', '销售发票报销'),
    ('L1', '烟囱外部风荷载引起的结构振动'),
    ('L3', '液相示踪剂在水中的扩散'),
    ('L5', '交通信号灯控制'),
    ('L1', 'What is the cost of this car?'),
    ('L3', 'tracer gas in liquid water'),
    ('L1', '烟囱外流场均匀性分析'),
    ('L3', '不含示踪剂'),
]


def write_card(folder, cid, target=None):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (cid.split('/')[-1] + '.md')
    override = f'overrides: {target}\n' if target else ''
    path.write_text(f"""---
id: {cid}
{override}kind: concept
title: Local Y plus
aliases: [本地规则]
tags: [yplus]
stage: [L2]
summary: Local test card for the mesh stage.
applies_to: [all]
---
Body of {cid}
""", encoding='utf-8')
    return path


class TestMemoryRecall(unittest.TestCase):
    def test_solver_recommends_mesh_handoff_for_new_mesh_sources(self):
        cards = MemoryStore(resolve_default_memory_root())
        for kind in ('cad', 'mesh', 'case', 'case_data'):
            with self.subTest(source=kind):
                context = MemoryContext(cards, {'source': {'kind': kind}}, '离线检索演练', None)
                ids = {item['id'] for item in recommend(context, 'L3')['items']}
                self.assertEqual('omp-public/contracts/mesh-to-solve' in ids, kind in ('cad', 'mesh'))

    def test_mesh_handoff_thresholds_match_the_gate(self):
        cards = MemoryStore(resolve_default_memory_root())
        body = cards.read_l2('omp-public/contracts/mesh-to-solve')['body']
        for name, profile in MESH_PROFILES.items():
            with self.subTest(profile=name):
                oq, skew, aspect = profile.min_orthogonal_quality, profile.max_skewness, profile.max_aspect_ratio
                limit = 'N/A' if aspect is None else f'≤ {aspect:g}'
                self.assertIn(f'| `{name}` | ≥ {oq:.2f} | ≤ {skew:.2f} | {limit} |', body)
                metrics = dict(min_cell_volume=1., min_orthogonal_quality=oq, max_skewness=skew)
                if aspect is not None:
                    metrics['max_aspect_ratio'] = aspect

                def verdict(**changes):
                    return evaluate_mesh_quality({**metrics, **changes}, profile=name)['overall_verdict']

                self.assertEqual(verdict(), 'EVIDENCE-COMPLETE')
                self.assertEqual(verdict(min_orthogonal_quality=oq - .0001), 'FAIL')
                self.assertEqual(verdict(max_skewness=skew + .0001), 'FAIL')
                if aspect is not None:
                    self.assertEqual(verdict(max_aspect_ratio=aspect + .01), 'FAIL')
                for key in metrics:
                    incomplete = {k: v for k, v in metrics.items() if k != key}
                    self.assertEqual(evaluate_mesh_quality(incomplete, profile=name)['overall_verdict'], 'UNKNOWN')
                for value in (0., -1., float('nan'), float('inf')):
                    self.assertEqual(verdict(min_cell_volume=value), 'BLOCKED')

    def test_chinese_and_english_top_three(self):
        cards = MemoryStore(resolve_default_memory_root())
        for stage, text, expected in QUERIES:
            with self.subTest(query=text):
                if stage == 'error':
                    rows = cards.recall_pitfalls(error_text=text, top_k=3)
                else:
                    rows = cards.recall_l1(stage=stage, query=text, top_k=3)
                self.assertTrue(set(expected.split()) <= {r['id'].split('/')[-1] for r in rows}, rows)
        for stage, text in NEGATIVE:
            with self.subTest(query=text):
                self.assertEqual(cards.recall_l1(stage=stage, query=text), [])

    def test_two_scenarios_all_six_stages_over_mcp(self):
        result = run_memory_recall_demo()
        for slug in ('exhaust', 'species'):
            stages = result[slug]
            self.assertEqual(set(stages), {f'L{i}' for i in range(6)})
            self.assertIn('verdict-and-grant-boundary', stages['L0'])
            self.assertIn('dimensionless-simplification-criteria', stages['L1'])
            self.assertIn('turbulence-model-selector', stages['L1'])
            self.assertIn('yplus-wall-treatment', stages['L2'])
            self.assertIn('mesh-quality-standards', stages['L2'])
            self.assertEqual({stage for stage, hits in stages.items() if 'mesh-to-solve' in hits}, {'L2', 'L3'})
            self.assertIn('discretization-warmup-and-stat-conventions', stages['L3'])
            self.assertIn('convergence-and-conservation', stages['L3'])
            self.assertIn('convergence-and-conservation', stages['L4'])
            self.assertIn('convergence-monitor-selection', stages['L1'])
            for stage in ('L1', 'L3', 'L4'):
                self.assertIn('residual-convergence-criteria', stages[stage])
            for stage in ('L3', 'L4'):
                self.assertIn('convergence-stability-window', stages[stage])
            self.assertIn('postprocessing-averaging', stages['L5'])
            self.assertEqual('PF-OUTLET-BACKFLOW-SPECIES' in stages['L3'], slug == 'species')
            for stage in ('L1', 'L3', 'L4'):
                self.assertEqual('tracer-gas-dilution-method' in stages[stage], slug == 'species')
        self.assertEqual(result['diagnostics']['exhaust']['next_step'], 'halt')
        self.assertIn('PF-OUTLET-BACKFLOW-SPECIES', result['diagnostics']['species']['cards'])
        for row in result['paraphrases']:
            self.assertTrue(row['hybrid'] and row['vector'], row)
        for key, expected in {
            'A': ('yplus-wall-treatment', 'mesh-quality-standards'),
            'B': ('equal-area-traverse-method', 'flowmeter-layout-error-evaluation', 'ultrasonic-quadrature-weights'),
            'C': ('tracer-gas-dilution-method', 'PF-OUTLET-BACKFLOW-SPECIES'),
            'D': ('tracer-gas-dilution-method', 'postprocessing-averaging'),
            'E': ('no-field-data-credibility-standard', 'postprocessing-averaging'),
        }.items():
            with self.subTest(module=key):
                self.assertTrue(set(expected) <= set(result['modules'][key]['cards']), result['modules'][key])


class TestScopedMemory(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.user = self.root / "local/memory"
        cfg = patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.user.parent / 'config.toml'))
        cfg.start()
        self.addCleanup(cfg.stop)
        self.projects = self.root / 'projects'
        self.projects.mkdir()
        self.srv = OmpMcpServer(backend_mode='fake', allowed_roots=[self.projects])
        self.canonical = 'omp-public/concepts/yplus-wall-treatment'
        self.personal = 'user/near-wall'
        write_card(self.user, self.personal, self.canonical)

    def read(self, cid, **scope):
        return self.srv.call_tool("memory_query", dict(mode="l2", card_id=cid, **scope))

    def create(self, project):
        run = project / 'runs' / 'offline'
        created = self.srv.call_tool('create_run', dict(run_dir=str(run), decision='offline'))
        self.assertEqual(created['status'], 'ok', created)
        return str(run)

    def test_mesh_handoff_questions_return_readable_first_hit(self):
        run = self.create(prepare(self.projects, 'alpha', tracer=False))
        for stage in ('L2', 'L3'):
            for question in ('网格质量达到什么标准才能转入求解？', '网格划好了，现在能开算吗？',
                             '网格什么情况下才允许求解', '网格满足哪些条件才可以开始计算？',
                             '这套网格能不能开始算了', 'Is my mesh ready to solve?'):
                with self.subTest(stage=stage, query=question):
                    result = self.srv.call_tool('memory_query', dict(
                        mode='l1', stage=stage, query=question, run_dir=run, top_k=1))
                    self.assertEqual(result['status'], 'ok', result)
                    self.assertEqual([r['id'] for r in result['items']], ['omp-public/contracts/mesh-to-solve'])
                    card = self.read(result['items'][0]['id'], run_dir=run)['card']
                    self.assertIn('min_cell_volume', card['body'])
                    self.assertIn('EVIDENCE-COMPLETE', card['body'])
        self.assertFalse(RunStore(run).has_activated_grant())
        self.assertEqual(RunStore(run).list_transactions(), [])

    def test_alternating_projects_and_cli_share_explicit_chain_without_session_leak(self):
        a = Path(init_project(self.projects, 'alpha')['project_dir'])
        b = Path(init_project(self.projects, 'beta')['project_dir'])
        cid = 'project/alpha/custom'
        write_card(a / 'memory', cid, self.personal)
        write_card(a / 'memory/candidates', 'project/alpha/unreviewed')
        self.assertEqual(self.read(self.canonical, project_dir=str(a))['card']['id'], cid)
        self.assertEqual(self.read('project/alpha/unreviewed', project_dir=str(a))['error_code'], 'card_not_found')
        run_a, run_b = self.create(a), self.create(b)
        for run, expected in [(run_a, cid), (run_b, self.personal), (run_a, cid)]:
            phase = self.srv.call_tool('set_workflow_phase', dict(run_dir=run, layer='mesh'))
            self.assertEqual(phase['memory']['items'][0]['id'], expected)
            self.assertEqual(self.read(self.canonical, run_dir=run)['card']['id'], expected)
            idx = self.srv.call_tool('memory_query', dict(mode='l0', run_dir=run))['items']
            self.assertEqual(sum(i['id'] == expected for i in idx), 1)
            self.assertNotIn(self.canonical, [i['id'] for i in idx])
        self.assertEqual(self.read(self.canonical)['card']['id'], self.personal)
        self.assertEqual(self.read(cid, run_dir=run_b)['error_code'], 'card_not_found')
        self.assertEqual(self.read(cid, run_dir=run_a, project_dir=str(b))['error_code'], 'ambiguous_memory_scope')
        self.assertEqual(self.read(cid, project_dir=str(self.root))['error_code'], 'path_security_error')
        self.assertEqual(self.read(cid, run_dir=str(b / 'missing'))['error_code'], 'run_not_found')
        for args in (['read', self.canonical], ['recall', '--stage', 'L2']):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(['memory', *args, '--run-dir', run_a]), 0)
            self.assertIn(cid, output.getvalue())

    def test_frozen_context_over_live_edits_and_reject_unverified_snapshot(self):
        project = prepare(self.projects, 'alpha', tracer=True)
        run = self.create(project)
        (project / 'project.json').write_text('{}', encoding='utf-8')
        phase = self.srv.call_tool('set_workflow_phase', dict(run_dir=run, layer='solve'))
        self.assertIn(
            phase['memory']['items'][0]['id'],
            {'omp-public/pitfalls/PF-SPECIES-MIXTURE-DENSITY', 'omp-public/concepts/tracer-gas-dilution-method'},
        )
        store = RunStore(run)
        self.assertFalse(store.has_activated_grant())
        events = store.evidence_dir / 'events.jsonl'
        before = events.read_bytes()
        self.assertIn(b'recommended_ids', before)
        self.assertNotIn(b'Body of', before)
        self.assertEqual(self.read(self.canonical, run_dir=run)['status'], 'ok')
        self.assertEqual(events.read_bytes(), before)
        (Path(run) / 'input/spec-snapshot.json').write_text('{}', encoding='utf-8')
        self.assertEqual(self.read(self.canonical, run_dir=run)['error_code'], 'spec_snapshot_tampered')
        hint = self.srv.call_tool('set_workflow_phase', dict(run_dir=run, layer='mesh'))['memory']
        self.assertEqual(hint['status'], 'unavailable')
        self.assertEqual(hint['items'], [])

    def test_pure_run_in_mixed_study_and_read_only_follow_up(self):
        project = prepare(self.projects, 'alpha', tracer=False)
        run = project / 'runs' / 'pure'
        created = self.srv.call_tool('create_run', dict(run_dir=str(run), decision='烟囱与示踪剂研究，纯流场对照'))
        self.assertEqual(created['memory']['stage'], 'L1')
        phase = self.srv.call_tool('set_workflow_phase', dict(run_dir=str(run), layer='solve'))
        store = RunStore(run)
        before = (store.evidence_dir / 'events.jsonl').read_bytes()
        current = self.srv.call_tool('memory_query', dict(mode='l1', run_dir=str(run)))
        self.assertEqual(current['items'], phase['memory']['items'])
        self.assertTrue(current['items'])
        for result in (created['memory'], current):
            self.assertFalse(any('species-transport' in row['tags'] for row in result['items']))
        # Explicit topical searches remain available for planning the next run.
        explicit = self.srv.call_tool('memory_query', dict(mode='l1', run_dir=str(run), stage='L3', query='示踪剂'))
        self.assertIn('species-transport', explicit['items'][0]['tags'])
        miss = self.srv.call_tool('memory_query', dict(mode='l1', run_dir=str(run), stage='L5', query='交通信号灯'))
        self.assertEqual(miss['items'], [])
        self.assertEqual(store.get_session_layer(self.srv.session_id), 'solve')
        self.assertEqual((store.evidence_dir / 'events.jsonl').read_bytes(), before)

    def test_worker_only_enters_reached_phases(self):
        first = prepare(self.projects, 'alpha', tracer=True)
        source = first / 'project.json'
        spec = json.loads(source.read_bytes())
        spec['figures'] = [dict(macro='contour_2d')]
        source.write_text(json.dumps(spec), encoding='utf8')
        with_figures = Path(self.create(first))
        project = prepare(self.projects, 'beta', tracer=True)
        path = project / 'project.json'
        raw = json.loads(path.read_bytes())
        raw.pop('figures', None)
        raw.pop('figure_style', None)
        path.write_text(json.dumps(raw), encoding='utf8')
        without_figures = Path(self.create(project))
        job = dict(state='queued', job_id='offline', preview_sha256='preview', grant_id='test-only')
        for stale, figures, deliver, expected in [
            (True, False, False, ['solve']),
            (False, False, False, ['solve']),
            (False, False, True, ['solve', 'post', 'deliver']),
            (False, True, True, ['solve', 'post', 'deliver']),
        ]:
            with self.subTest(stale=stale, figures=figures, deliver=deliver):
                run = with_figures if figures else without_figures
                real = RunStore(run)
                # Only the phase tool reaches a real handler. The queue, grants and solver are stubs.
                store = Mock(run_dir=run)
                store.get_kv.return_value = job
                store.has_unresolved_transactions.return_value = False
                store.verify_spec_snapshot_integrity.side_effect = real.verify_spec_snapshot_integrity
                store.native_check_usage.side_effect = real.native_check_usage
                store.read_snapshot.side_effect = real.read_snapshot
                store.transition_solve_job.side_effect = lambda uid, state, **kw: dict(state=state, job_id=uid, **kw)
                store.get_active_grant.return_value = dict(
                    grant_id='test-only', scope='write-approved',
                    allow_actions=['solve', 'qualify'] + (['deliver'] if deliver else []))
                server = Mock()
                server.backend.connected = False

                def offline(name, args):
                    if name == 'set_workflow_phase':
                        return self.srv.call_tool(name, args)
                    self.assertIn(name, {'cfd_transaction', 'connect', 'figure_render', 'approve_gate', 'report_build'})
                    return dict(status='ok', preview_sha256='stale' if stale else 'preview',
                                tx_id='offline', image_rendered=True, report_path='offline')

                server.call_tool.side_effect = offline
                with (patch.object(worker, 'workstation_slot', return_value=contextlib.nullcontext()),
                      patch.object(worker, 'renewing', return_value=contextlib.nullcontext()),
                      patch.object(worker, 'check_budget'),
                      patch.object(worker, 'RunStore', return_value=store),
                      patch.object(worker, 'OmpMcpServer', return_value=server)):
                    result = worker.process_job(run)
                self.assertEqual(result['state'], 'blocked' if stale or not deliver else 'completed')
                if not stale and not deliver:
                    self.assertEqual(result['detail'], 'permission_denied')
                calls = [call.args[0] for call in server.call_tool.call_args_list]
                self.assertEqual('report_build' in calls, deliver)
                self.assertEqual('figure_render' in calls, figures)
                self.assertEqual(list(result['memory']), expected)
                self.assertTrue(all(row['items'] for row in result['memory'].values()))
                self.assertTrue(
                    {'species-transport', 'solver-species'} & set(result['memory']['solve']['items'][0]['tags']),
                    result['memory']['solve']['items'][0],
                )
        for run in (with_figures, without_figures):
            self.assertFalse(RunStore(run).has_activated_grant())
            self.assertEqual(RunStore(run).list_transactions(), [])

    def test_malformed_or_conflicting_overlays_never_switch_to_public_silently(self):
        project = Path(init_project(self.projects, 'alpha')['project_dir'])
        folder = project / 'memory'
        write_card(folder, 'project/alpha/first', self.personal)
        write_card(folder, 'project/alpha/second', self.canonical)
        self.assertEqual(self.read(self.canonical, project_dir=str(project))['error_code'], 'duplicate_override')
        write_card(folder, 'project/beta/second')
        self.assertEqual(self.read(self.canonical, project_dir=str(project))['error_code'], 'invalid_namespace')
        second = write_card(folder, 'project/alpha/second', 'project/alpha/first')
        self.assertEqual(self.read(self.canonical, project_dir=str(project))['error_code'], 'dangling_override')
        broken = second.read_text(encoding='utf-8').replace('[本地规则]', '[null]')
        second.write_text(broken, encoding='utf-8')
        self.assertEqual(self.read(self.canonical, project_dir=str(project))['error_code'], 'invalid_aliases')
