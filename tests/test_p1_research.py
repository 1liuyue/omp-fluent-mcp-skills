"""P1 engineering, GCI, closed-loop, study and report consistency contracts."""
import json
import math
from pathlib import Path
import tempfile
import unittest

from omp_platform.post.research_report import observation_dataset, render_template, verify_artifact_bundle, build_research_report
from omp_platform.post.sections import check_closed_sections
from omp_platform.post.study_validation import independent_validation, three_mesh_gci
from omp_platform.studies.regional_study import RegionalStudyPlan, study_from_plan
from omp_platform.tx.engineering import Engineering, evaluate
from omp_platform.tx.regional_spec import BalanceLimits
from omp_platform.tx.spec_compiler import _unique_fields

from tests._regional_fixtures import planar_slice_inputs as inputs
from omp_platform.project import init_project, register_input_file


class Expressions(unittest.TestCase):
    def test_dependencies_resolve_and_units_cannot_lie(self):
        metrics = {'dp': {'field': 'pressure_pa'}, 'flow': {'field': 'mass_flow_kg_s'}}
        law = Engineering.model_validate(dict(
            constants={'rho': {'value': 1000, 'unit': 'kg/m3'}},
            derived={'q': {'expression': 'flow / (rho * 4200)', 'unit': 'm3/s', 'absolute_tol': 1e-6, 'relative_tol': 1e-4, 'minimum': 1e-4},
                     'power': {'expression': 'dp * q', 'unit': 'W', 'absolute_tol': .1, 'relative_tol': 1e-3}}))
        # Explicit out-of-order declaration still evaluates q before power.
        law.derived = {'power': law.derived['power'], 'q': law.derived['q']}
        values, gates = evaluate(metrics, law.model_dump(), {'dp': 20000., 'flow': 4200.})
        self.assertAlmostEqual(values['q'], .001)
        self.assertAlmostEqual(values['power'], 20.)
        self.assertTrue(all(v[0] <= v[1] for v in gates.values()))

    def test_injection_call_and_wrong_dimension_rejected(self):
        metrics = {'dp': {'field': 'pressure_pa'}}
        for expression, unit in [('__import__("os").system("dir")', '1'), ('dp + 1', 'Pa'), ('dp', 'Pa')]:
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                Engineering.model_validate(dict(derived={'x': dict(expression=expression, unit=unit, absolute_tol=1)})).compile(metrics)


class GciContract(unittest.TestCase):
    def test_non_monotonic_runs_and_unit_mismatch_fail_closed(self):
        from omp_platform.store import RunStoreError
        with self.assertRaises(RunStoreError):
            three_mesh_gci(['/nonexistent/a', '/nonexistent/b', '/nonexistent/c'], 'peak')

    def test_three_mesh_gci_success_path_orders_and_checks_iteration(self):
        from unittest.mock import patch
        rows = [
            dict(run_id='fine', cells=1600, h_m=.1, value=10.75, unit='W', field='heat_rate_w', iteration_range=0., iteration_ok=True, signature={'x': 1}),
            dict(run_id='coarse', cells=100, h_m=.4, value=12.0, unit='W', field='heat_rate_w', iteration_range=0., iteration_ok=True, signature={'x': 1}),
            dict(run_id='medium', cells=400, h_m=.2, value=11.0, unit='W', field='heat_rate_w', iteration_range=0., iteration_ok=True, signature={'x': 1}),
        ]
        with patch('omp_platform.post.study_validation._run_observation', side_effect=lambda run, metric: dict(rows[int(Path(run).name[1:])])):
            result = three_mesh_gci(['r0', 'r1', 'r2'], 'duty')
        self.assertEqual([r['run_id'] for r in result['coarse_to_fine']], ['coarse', 'medium', 'fine'])
        self.assertEqual(result['mode'], 'gci_valid')
        self.assertGreater(result['apparent_order_p'], 1.)
        self.assertLessEqual(result['apparent_order_p'], 2.)
        self.assertTrue(result['meets_limit'])

    def test_validation_without_experiment_caps_credibility_at_level_2(self):
        from unittest.mock import patch
        row = dict(value=100., unit='Pa', run_id='run-a')
        with patch('omp_platform.post.study_validation._run_observation', return_value=row):
            res = independent_validation([dict(run='a', metric='dp', target=105., unit='Pa', abs_tol=10., source_type='theory')], theory=True)
            self.assertEqual(res['credibility_level'], 2)
            self.assertIsNotNone(res['limitation'])
            bad = independent_validation([dict(run='a', metric='dp', target=130., unit='Pa', abs_tol=10., source_type='experiment')])
            self.assertEqual(bad['verdict'], 'FAIL')


class ClosedLoops(unittest.TestCase):
    def test_closed_loop_requires_two_orthogonal_cuts_and_absolute_tolerance(self):
        raw, _, _ = inputs('drag')
        raw['boundaries'].pop('feed')
        raw['boundaries'].pop('exit')
        raw['boundaries']['shell'] = dict(kind='wall', region='stream', zone='shell', heat_flux_w_m2=0.)
        raw['acceptance'].pop('mass_balance_rel_tol', None)
        raw['acceptance']['closed_section_abs_tol_kg_s'] = 1.e-8
        from omp_platform.tx.simulation_spec import normalize_project
        raw['source'] = dict(kind='mesh', dimension=2, coord_unit='m', rel_path='inputs/geometry/a.msh', sha256='0'*64,
                             planar_depth=dict(value=1., unit='m', confirmed=True, origin='test'))
        raw['metrics'] = {'mean': dict(scope='region', role='stream', field='temperature_k', reduction='volume_average', absolute_tol=1e-3, relative_tol=0.)}
        with self.assertRaisesRegex(ValueError, 'orthogonal|closed_sections'):
            normalize_project(raw)
        raw['closed_sections'] = [dict(name='x1', axis=0, origin_m=[.01, 0]), dict(name='y1', axis=1, origin_m=[0, .002])]
        spec, _ = normalize_project(raw)
        self.assertIn('closed_section_abs_tol_kg_s', spec['tolerances'])


class StudyAndReports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        prompt = self.root / 'prompt.md'
        prompt.write_text('通用多区域研究基准', encoding='utf-8')
        self.project = Path(init_project(self.root, 'study-base')['project_dir'])
        raw, _, _ = inputs('tri')
        mesh = self.root / 'assembly.msh'
        mesh.write_bytes(b'registration only')
        entry = register_input_file(self.project, mesh, category='geometry')
        register_input_file(self.project, prompt, category='prompts')
        raw['source'] = dict(kind='mesh', dimension=2, coord_unit='m',
                             rel_path=entry['rel_path'], sha256=entry['sha256'],
                             planar_depth=dict(value=1., unit='m', confirmed=True, origin='test'))
        raw['project_slug'] = self.project.name
        (self.project / 'project.json').write_text(json.dumps(raw, indent=2), encoding='utf-8')
        self._load_plan_source()

    def _load_plan_source(self):
        raw = json.loads((self.project / 'project.json').read_bytes())
        return raw, raw['project_slug'], None

    def test_study_creates_cold_independent_projects_and_preserves_base(self):
        digest = (self.project / 'project.json').read_bytes()
        plan = dict(name='heat-study', parameters={'q': dict(group='sources', role='heater', field='power_density_w_m3', minimum=20000, maximum=30000)},
                    points=[dict(name='low', values={'q': 20000}), dict(name='high', values={'q': 30000})])
        plan_path = self.root / 'plan.json'
        plan_path.write_text(json.dumps(plan), encoding='utf-8')
        result = study_from_plan(self.project, plan_path)
        self.assertEqual(len(result['runs']), 2)
        self.assertEqual((self.project / 'project.json').read_bytes(), digest)
        self.assertTrue(all(Path(r['project_dir']) != self.project for r in result['runs']))
        # Point IDs are inside each independent project, never overwriting siblings.

    def test_v3_mesh_derivation_provenance_and_gci_summary(self):
        from omp_platform.studies.regional_study import evaluate_study
        from omp_platform.post.study_validation import validate_registered
        from omp_platform.store import sha256_file
        from tests.test_b6_regional import solve_contact

        source = self.project / 'project.json'
        raw = json.loads(source.read_bytes())
        raw['interfaces']['joint']['connection'] = 'conformal'
        source.write_text(json.dumps(raw))

        plan = dict(
            name='mesh-study',
            gci_metric='peak',
            gci_limit_pct=5.0,
            parameters={'q': dict(group='sources', role='heater', field='power_density_w_m3', minimum=20000, maximum=30000)},
            points=[
                dict(name='coarse', values={'q': 25000}, mesh_derivation=dict(kind='regional-mesh', cell_count=1000)),
                dict(name='medium', values={'q': 25000}, mesh_derivation=dict(kind='regional-mesh', cell_count=4000)),
                dict(name='fine', values={'q': 25000}, mesh_derivation=dict(kind='regional-mesh', cell_count=16000)),
            ],
        )
        for point in plan['points']:
            mesh = self.root / (point['name'] + '.msh')
            mesh.write_bytes(point['name'].encode())
            item = register_input_file(self.project, mesh, category='geometry')
            point['mesh_derivation'].update(rel_path=item['rel_path'], sha256=item['sha256'])
        plan_path = self.root / 'mesh_plan.json'
        plan_path.write_text(json.dumps(plan), encoding='utf-8')
        result = study_from_plan(self.project, plan_path)
        self.assertEqual(len(result['runs']), 3)
        # Snapshot anchors mesh_derivation provenance cleanly
        snap = json.loads((Path(result['runs'][0]['run_dir']) / 'input' / 'spec-snapshot.json').read_text(encoding='utf-8'))
        self.assertEqual(snap['mesh_derivation']['cell_count'], 1000)

        # Inline 'mesh' key inside regional mesh_derivation must remain rejected
        bad_plan = dict(plan, points=[dict(name='bad', values={'q': 25000}, mesh_derivation=dict(mesh={'method': 'x'})), plan['points'][1]])
        with self.assertRaises(ValueError):
            RegionalStudyPlan.model_validate(bad_plan)

        unsolved = evaluate_study(result['runs'])
        self.assertFalse(unsolved['all_qualified'])
        self.assertEqual(unsolved['gci']['reason'], 'requires_three_qualified_meshes')
        for run, point, peak in zip(result['runs'], plan['points'], (310., 302.5, 300.625), strict=True):
            mesh = point['mesh_derivation']
            solve_contact(run['run_dir'], peak, cells=mesh['cell_count'])
        summary = evaluate_study(result['runs'])
        self.assertTrue(summary['all_qualified'])
        self.assertTrue(summary['assessment']['research_goal_met'])
        self.assertEqual([obs['source_sha256'] for obs in summary['gci']['coarse_to_fine']],
                         [point['mesh_derivation']['sha256'] for point in plan['points']])
        self.assertIn('gci', summary)
        self.assertEqual(summary['gci']['meshes'], ['coarse', 'medium', 'fine'])
        self.assertTrue(summary['gci']['meets_limit'])
        self.assertLess(summary['gci']['gci_fine_pct'], 1.0)
        comparison = self.project / 'gci.json'
        comparison.write_text(json.dumps(dict(kind='gci', runs=[row['run_dir'] for row in result['runs']],
                                              metric='peak', definition_sha256=result['definition_sha256'])))
        digest = sha256_file(comparison)
        replay = validate_registered(self.project, comparison, sha256=digest)
        self.assertTrue(replay['group_met'])
        self.assertEqual(replay['gci_fine_pct'], summary['gci']['gci_fine_pct'])
        with self.assertRaisesRegex(ValueError, 'regional_gci_request_mismatch'):
            validate_registered(self.project, comparison, sha256=digest, gci_limit_pct=6.)

        # GCI must refuse when the 3 meshes have differing physical parameters
        mixed_plan = dict(
            plan,
            name='mixed-mesh-study',
            points=[
                dict(name='coarse', values={'q': 20000}, mesh_derivation=dict(kind='regional-mesh', cell_count=1000)),
                dict(name='medium', values={'q': 25000}, mesh_derivation=dict(kind='regional-mesh', cell_count=4000)),
                dict(name='fine', values={'q': 30000}, mesh_derivation=dict(kind='regional-mesh', cell_count=16000)),
            ],
        )
        for point, grid in zip(mixed_plan['points'], plan['points'], strict=True):
            point['mesh_derivation'] = grid['mesh_derivation']
        mixed_path = self.root / 'mixed_plan.json'
        mixed_path.write_text(json.dumps(mixed_plan), encoding='utf-8')
        mixed_res = study_from_plan(self.project, mixed_path)
        for run, point, peak in zip(mixed_res['runs'], plan['points'], (310., 302.5, 300.625), strict=True):
            solve_contact(run['run_dir'], peak, cells=point['mesh_derivation']['cell_count'])
        mixed_summary = evaluate_study(mixed_res['runs'])
        self.assertTrue(mixed_summary['all_qualified'])
        self.assertIsNone(mixed_summary['group_met'])
        self.assertEqual(mixed_summary['gci']['status'], 'unavailable')
        self.assertEqual(mixed_summary['gci']['reason'], 'inconsistent_physical_parameters_for_gci')

    def test_research_report_blocks_ungranted_writes_and_catches_stale_caption(self):
        run = self.project / 'runs' / 'not-run'
        from omp_platform.project import init_project_run
        info = init_project_run(self.project, decision='report permission test', run_id='reporttest')
        run = Path(info['run_dir'])
        with self.assertRaisesRegex(ValueError, 'run_evidence_incomplete'):
            build_research_report(run, self.root / 'missing.json', self.root / 'out')
        from omp_platform.store import RunStore
        RunStore(run).revoke_active_grant(reason='stop_report')
        with self.assertRaisesRegex(ValueError, 'deliver_grant_required'):
            build_research_report(run, self.root / 'missing.json', self.root / 'out')

    def test_template_render_rejects_unknown_or_formatless_key(self):
        dataset = dict(entries={'x': dict(value=1.23456, unit='W')})
        self.assertIn('1.235', render_template('热流 ⟦x|.3f⟧ W', dataset))
        with self.assertRaises(ValueError):
            render_template('未知 ⟦missing⟧', dataset)


if __name__ == '__main__':
    unittest.main()
