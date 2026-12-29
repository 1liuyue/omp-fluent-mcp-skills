"""Examples in public memory should remain readable, discoverable and reproducible."""
import json
import math
from pathlib import Path
import re
import unittest

from jsonschema import Draft202012Validator
from scipy.special import roots_jacobi
from scipy.stats import t
import yaml

from omp_platform.memory import MemoryStore, resolve_default_memory_root
from omp_platform.memory.context import MemoryContext
from omp_platform.memory.orchestrator import recommend
from omp_platform.meshing.feedback import design_boundary_layer
from omp_platform.meshing.quality import native_gate
from omp_platform.physics.scales import audit_yplus, compute_gci, operating_scales


class TestConceptCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(resolve_default_memory_root())
        cls.cards = MemoryStore(cls.root)

    def body(self, name):
        return self.cards.read_l2('omp-public/concepts/' + name)['body']

    def test_public_frontmatter_matches_schema(self):
        schema = self.root / 'schema/card-frontmatter.schema.json'
        validator = Draft202012Validator(json.loads(schema.read_bytes()))
        for card in self.cards.build_l0_index():
            with self.subTest(card=card['id']):
                path = self.root / (card['id'].removeprefix('omp-public/') + '.md')
                metadata = yaml.safe_load(path.read_text(encoding='utf-8').split('---', 2)[1])
                validator.validate(metadata)

    def test_index_and_split_topics(self):
        index = (self.root / 'README.md').read_text(encoding='utf-8')
        for card in self.cards.build_l0_index():
            if card['kind'] == 'concept':
                self.assertIn('(' + card['id'].removeprefix('omp-public/') + '.md)', index)
        for stage, question, expected in (
            ('L1', '入口湍流强度怎么算', 'turbulence-intensity'),
            ('L2', '贴着管壁的第一排格子应该多高', 'yplus-wall-treatment'),
            ('L2', 'Transition SST 网格要求', 'yplus-wall-treatment'),
            ('L2', '棱柱层增长率和总厚度', 'prism-layer-design'),
            ('L2', '粗糙壁首层高度', 'wall-roughness'),
            ('L2', 'orthogonal quality', 'mesh-quality-standards'),
            ('L3', 'Realizable k-epsilon 增强壁面处理', 'yplus-wall-treatment'),
            ('L3', 'Scalable Wall Functions', 'yplus-wall-treatment'),
            ('L3', '湍流黏度比', 'turbulence-intensity'),
            ('L3', '网格偏斜度要求', 'mesh-quality-standards'),
            ('L3', '压力出口回流怎么办', 'pressure-boundaries'),
            ('L3', '库朗数怎么选', 'transient-time-step'),
            ('L4', '共轭传热接触热阻', 'thermal-wall-interface'),
            ('L4', '升阻力系数参考面积', 'force-reference-values'),
            ('L4', '分壁面 y⁺ 怎么看', 'yplus-wall-treatment'),
            ('L3', '湍流度', 'turbulence-intensity'),
            ('L4', '面积加权的标准差应该用哪个分母', 'section-uniformity-rsd'),
            ('L4', 'RSD', 'section-uniformity-rsd'),
            ('L4', '多面体角偏斜度', 'mesh-quality-standards'),
            ('L4', '三网格怎么计算 GCI', 'grid-convergence-index'),
            ('L5', '网格无关性', 'grid-convergence-index'),
        ):
            with self.subTest(stage=stage, query=question):
                results = self.cards.recall_l1(stage=stage, query=question, top_k=1)
                self.assertEqual([row['id'] for row in results], ['omp-public/concepts/' + expected])
                self.assertTrue(self.cards.read_l2(results[0]['id'])['body'])

    def test_new_topics_are_recommended_in_context(self):
        spec = dict(source=dict(kind='mesh'), physics=dict(turbulence='sst-k-omega', turbulent_schmidt=.7),
                    fluid=dict(species=['marker', 'carrier']), boundaries=dict(outlet=dict(kind='pressure-outlet')))
        for stage, task, topic in (
            ('L3', '设定入口湍流强度', 'turbulence-intensity'),
            ('L4', '评估浓度 RSD', 'section-uniformity-rsd'),
            ('L4', '核查三网格 GCI', 'grid-convergence-index'),
        ):
            with self.subTest(stage=stage, decision=task):
                ctx = MemoryContext(self.cards, spec, task + ' 烟道内示踪气体稀释法与混合评价', None, task)
                items = recommend(ctx, stage)['items']
                self.assertIn('omp-public/concepts/' + topic, {row['id'] for row in items})
                self.assertTrue(all('body' not in row for row in items))

    def test_math_delimiters_and_markdown_tables(self):
        # Guard the source layout. Browser typesetting is checked separately with MathJax.
        for card in self.cards.build_l0_index():
            body = self.cards.read_l2(card['id'])['body']
            with self.subTest(card=card['id']):
                self.assertNotIn('\ufffd', body)
                if '$' not in body:
                    continue
                chunks = re.split(r'^\$\$$', body, flags=re.MULTILINE)
                self.assertEqual(len(chunks) % 2, 1, 'Unpaired display delimiter')
                formulas = chunks[1::2]
                for chunk in chunks[::2]:
                    for line in chunk.splitlines():
                        line = re.sub(r'`[^`]*`', '', line)
                        self.assertNotIn('$$', line)
                        parts = line.split('$')
                        self.assertEqual(len(parts) % 2, 1, line)
                        if line.startswith('|'):
                            self.assertFalse(any('|' in expr for expr in parts[1::2]), line)
                        formulas.extend(parts[1::2])
                for expr in formulas:
                    self.assertTrue(expr.strip())
                    self.assertNotIn('$', expr)
                    self.assertNotRegex(expr, r'(?<!\\)%')
                    depth = 0
                    for brace in re.findall(r'(?<!\\)[{}]', expr):
                        depth += 1 if brace == '{' else -1
                        self.assertGreaterEqual(depth, 0, expr)
                    self.assertEqual(depth, 0, expr)

    def test_prism_stack_example_and_inlet_scales(self):
        body = self.body('prism-layer-design')
        inputs = json.loads(body.split('```json\n')[1].split('```')[0])
        stack = design_boundary_layer(**inputs)
        self.assertEqual(stack['status'], 'advisory')
        self.assertFalse(stack['outer_target_reached'])
        first = stack['first_height_m']
        last = first * stack['growth'] ** (stack['layers'] - 1)
        self.assertIn(f'{first * 1e6:.2f} μm', body)
        self.assertIn(f"{stack['total_thickness_m'] * 1e3:.3f} mm", body)
        self.assertIn(f'{last * 1e3:.3f} mm', body)
        inputs['gap_m'] = 2 * stack['total_thickness_m']
        self.assertEqual(design_boundary_layer(**inputs)['status'], 'blocked')
        inlet = operating_scales(10, 1, 1, 1e-5, turbulence_intensity=.05)
        for key, precision in [('inlet_k_m2_s2', 3), ('inlet_epsilon_m2_s3', 4), ('inlet_omega_1_s', 3)]:
            self.assertIn(f'{inlet[key]:.{precision}f}', self.body('turbulence-intensity'))

    def test_screening_can_miss_wall_model_requirements(self):
        wall = audit_yplus([1.] * 100, wall_treatment='wall_function')
        self.assertEqual(wall['verdict'], 'EVIDENCE-COMPLETE')
        self.assertEqual(wall['bands']['log_law_30_to_300']['count'], 0)
        fine = audit_yplus([.8] * 99 + [8.], wall_treatment='low_re')
        self.assertEqual(fine['verdict'], 'EVIDENCE-COMPLETE')
        self.assertEqual(fine['summary']['p95'], .8)
        self.assertEqual(fine['summary']['max'], 8.)
        self.assertIn('最大 y⁺ ≤ 1', self.body('yplus-wall-treatment'))

    def test_mesh_guide_examples_against_frozen_profiles(self):
        metrics = dict(min_cell_volume=1., min_orthogonal_quality=.08, max_skewness=0.)
        poly = native_gate(metrics, 'internal-steady-rans', polyhedra=True)
        checks = {check['metric']: check for check in poly['checks']}
        self.assertEqual(checks['min_orthogonal_quality']['verdict'], 'FAIL')
        self.assertAlmostEqual(checks['max_skewness']['observed'], .92)
        tet = native_gate(dict(metrics, max_skewness=.955), 'ftm-dirty-geometry', polyhedra=False)
        self.assertEqual(tet['overall_verdict'], 'EVIDENCE-COMPLETE')
        self.assertIn('0.955', self.body('mesh-quality-standards'))

    def test_quadrature_table_against_jacobi_nodes_and_weights(self):
        body = self.body('ultrasonic-quadrature-weights')
        for method, kappa in [('Gauss-Jacobi', 0.5), ('OWICS', 0.6)]:
            nodes, weights = roots_jacobi(4, kappa, kappa)
            chord = weights / (1 - nodes**2)**kappa
            area = 2 / math.pi * weights * (1 - nodes**2)**(0.5 - kappa)
            for z, w, W in zip(nodes[:2], chord[:2], area[:2]):
                self.assertIn(f'| {method} {kappa} | ±{abs(z):.6f} | {w:.6f} | {W:.6f} |', body)
            if kappa == 0.5:
                self.assertAlmostEqual(sum(area), 1.)
            else:
                self.assertIn(f'{sum(area):.6f}', body)

    def test_numerical_examples(self):
        gci = compute_gci(116, 104, 101, 2, 2)
        self.assertEqual(gci['apparent_order_p'], 2.)
        self.assertIn(f"{gci['gci_fine_pct']:.3f}%", self.body('grid-convergence-index'))
        self.assertEqual(compute_gci(116, 104, 105, 2, 2)['mode'], 'sensitivity_only')
        # phi(h) = 100 + h**2 on coarse, medium and fine grids.
        self.assertAlmostEqual(compute_gci(136, 104, 101, 2, 3)['apparent_order_p'], 2.)
        self.assertIn(f'{(1 - math.sqrt(5 / 6)) * 50:.2f}%', self.body('equal-area-traverse-method'))
        selector = self.cards.read_l2('omp-public/selectors/flow-preinvestigation-iso16911')['body']
        self.assertIn(f'{t.ppf(0.975, 11):.3f}', selector)
        rsd = self.body('section-uniformity-rsd')
        self.assertIn(f'{math.sqrt(2) / 2:.2%}', rsd)
        self.assertIn(f'{math.sqrt(.75) / 1.5:.2%}', rsd)
        self.assertEqual(audit_yplus([math.nan])['verdict'], 'UNKNOWN')
        self.assertEqual(audit_yplus([1, math.nan])['verdict'], 'FAIL')
        for key in audit_yplus([1, 5, 6, 30, 301])['bands']:
            self.assertIn(key, self.body('yplus-wall-treatment'))
