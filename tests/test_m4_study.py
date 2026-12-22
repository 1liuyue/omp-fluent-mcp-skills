import json
from pathlib import Path
import tempfile
import unittest

from demo.tier_b_inputs import prepare_project
from omp_platform.physics import compute_gci
from omp_platform.post.study_metrics import summarize
from omp_platform.study import Study, create, load, materialize, checked
from omp_platform.store import RunStore
from omp_platform.study_report import sensitivity, report, calibration


class StudyContracts(unittest.TestCase):
    def test_weighted_nonuniform_outlet(self):
        self.assertAlmostEqual(summarize([0,1],[3,1]),.25)
        self.assertAlmostEqual(summarize([0,1],[3,1],mixing=True),.25)
        self.assertEqual(summarize([.5,.5],[3,1],mixing=True),1.)
        for data,weights in [([0,0],[1,1]),([1,float('nan')],[1,1]),([.2,.4],[0,0]),([.2,.4],[2,-1])]:
            with self.assertRaises(ValueError):
                summarize(data,weights,mixing=True)

    def test_asymmetric_order_and_false_root(self):
        for p in (1.,1.5,2.):
            values = [4+2*h**p for h in (2.8,1.4,1.)]
            g = compute_gci(*values,1.4,2.)
            self.assertAlmostEqual(g['apparent_order_p'],p)
            self.assertAlmostEqual(g['phi_ext_21'],4.)
            self.assertAlmostEqual(g['gci_fine_pct'],125/3)
        for args in [(5.,3.,2.,1.2,2.), (6.,2.,3.,2.,2.), (10.,3.,2.,2.,2.), (4.,1.,0.,2.,2.)]:
            self.assertEqual(compute_gci(*args)['mode'],'sensitivity_only')

    def test_iteration_uncertainty_blocks_order(self):
        design = Study.model_validate(json.loads((Path(__file__).parents[1]/'demo/m4_study.json').read_bytes()))
        rows = [dict(state='qualified',h_m=h,comparison_key='same',objectives={'pressure':dict(value=4+h*h,
                iteration_range=.001,iteration_ok=True)}) for h in (4,2,1)]
        self.assertEqual(sensitivity(rows,'pressure',design)['mode'],'gci_valid')
        for change in [dict(state='unqualified'),dict(h_m=1.1),dict(comparison_key='changed')]:
            self.assertEqual(sensitivity([rows[0],dict(rows[1],**change),rows[2]],'pressure',design)['mode'],'sensitivity_only')
        rows[1]['objectives']['pressure']['iteration_range']=.5
        self.assertIn('scatter',sensitivity(rows,'pressure',design)['reason'])
        rows[1]['objectives']['pressure'].update(iteration_ok=False,iteration_range=None)
        self.assertEqual(sensitivity(rows,'pressure',design)['reason'],'iteration_not_established')

    def test_host_calibration_excludes_unqualified_points(self):
        signature=dict(profile_sha256='v',topology='hex',equations={},species=[],precision='double',cores=1)
        rows={i:dict(state='qualified',resources=dict(signature=signature,cell_count=i,elapsed_s=20+i*4,
                       disk_bytes=i*10,peak_sampled_rss_bytes=1000+i)) for i in range(1,4)}
        rows[4]=dict(state='unqualified')
        model=calibration(rows)[0]['affine']['elapsed_s']
        self.assertEqual(model['offset'],20)
        self.assertEqual(model['per_cell'],4)
        self.assertEqual(model['loo_median_relative_error'],0.)

    def test_renamed_planar_and_three_port_matrix(self):
        for definition in sorted((Path(__file__).parents[1]/'demo/tier-b').glob('0[12]-*')):
            with self.subTest(case=definition.name), tempfile.TemporaryDirectory() as tmp:
                project=prepare_project(Path(tmp), definition, variant=True)
                path=project/'project.json'
                raw=json.loads(path.read_bytes())
                raw['resources'].update(max_wall_seconds=90,min_free_disk_gb=1.)
                eq=['continuity','x-velocity','y-velocity']
                if raw['source']['dimension']==3:
                    eq.extend(['z-velocity','k','omega','h2o','o2'])
                raw['solution']['stages'][0]['monitor']=dict(batch_iterations=5,window=2,consecutive=2,
                    absolute_tol_kg_s=.0001,relative_tol=.001,residual_limits=dict.fromkeys(eq,.001),max_sample_age_s=20)
                path.write_text(json.dumps(raw))
                feed=next(k for k,v in raw['boundaries'].items() if v['kind']=='velocity-inlet')
                plan=dict(name='trial', schema_version=1,max_core_seconds=180,variables={'load':dict(role=feed,
                    field='velocity_m_s',minimum=.1,maximum=1.)}, objectives={'drop':dict(metric='pressure_drop',
                    role=feed,reference='outlet',weighting='area',iteration_abs_tol=.01,gci_limit_pct=1.)},
                    points=[dict(name='low',scale=1.,values={'load':.1}),dict(name='high',scale=1.,values={'load':.7},warm_from='low')])
                with self.assertRaisesRegex(ValueError,'budget'):
                    create(project,dict(plan,max_core_seconds=179))
                with self.assertRaisesRegex(ValueError,'warm start'):
                    Study.model_validate(dict(plan,points=[plan['points'][0],dict(plan['points'][1],scale=.5)]))
                result=create(project,plan)
                self.assertEqual(create(project,plan),result)
                control=RunStore(result['control'])
                definition=load(control)
                low=materialize(control,definition['points']['low'])
                self.assertEqual(checked(low)['boundaries'][feed]['velocity_m_s'],.1)
                self.assertIsNone(low.get_active_grant())
                with self.assertRaisesRegex(ValueError,'verified cold parent'):
                    materialize(control,definition['points']['high'])
                summary=report(control,definition)
                self.assertEqual([r['state'] for r in summary['points'].values()],['not_run','waiting_parent'])
                self.assertEqual(summary['planned'],2)
                with self.assertRaisesRegex(ValueError,'immutable'):
                    create(project,dict(plan,max_core_seconds=200))
                path.write_text(json.dumps(raw,indent=2))
                with self.assertRaisesRegex(RuntimeError,'specification changed'):
                    load(control)
