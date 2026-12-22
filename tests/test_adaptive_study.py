import json
from pathlib import Path
import tempfile
import unittest

from demo.tier_b_inputs import prepare_project
from omp_platform.adaptive import choose
from omp_platform.experiments import Goal, Sampling, screen
from omp_platform.post.study_metrics import objective_window
from omp_platform.study import Variable, Study, prepare, create, load
from omp_platform.study_report import recommend
from omp_platform.store import RunStore


class AdaptiveStudy(unittest.TestCase):
    def test_measured_spacing_corrects_next_probe_and_blocks_shortfall(self):
        scales = dict(base=1., under=.75, skip=.7, middle=.6, fine=.4)
        measured = dict(base=dict(h_m=.01))
        self.assertEqual(choose(scales,measured,1.3)['next'],'under')
        measured['under'] = dict(h_m=.0086)
        self.assertEqual(choose(scales,measured,1.3)['next'],'middle')
        measured['middle'] = dict(h_m=.007)
        measured['fine'] = dict(h_m=.005)
        decision = choose(scales,measured,1.3)
        self.assertEqual(decision['selected'],['base','middle','fine'])
        self.assertEqual(decision['probes']['under']['decision'],'insufficient_effective_refinement')
        self.assertNotIn('skip',decision['probes'])
        for failed in [dict(h_m=.006), dict(failed=True)]:
            decision = choose(scales,dict(measured,fine=failed),1.3)
            self.assertEqual(decision['state'],'candidate_budget_exhausted')
        with self.assertRaises(ValueError):
            choose(scales,dict(base=dict(h_m=float('nan'))),1.3)

    def test_qualification_requires_every_objective_and_real_cost(self):
        rows = {name:dict(mesh_elapsed_s=mesh,resources=dict(elapsed_s=solve,signature=dict(cores=2)))
                for name,mesh,solve in [('medium',2,4),('fine',6,5)]}
        triple = ['coarse','medium','fine']
        good = dict(meets_limit=True,medium_meets_limit=True)
        self.assertIsNone(recommend(rows,triple,dict(x=good,y=dict(meets_limit=None))))
        self.assertEqual(recommend(rows,triple,dict(x=good,y=dict(meets_limit=True))),'fine')
        self.assertEqual(recommend(rows,triple,dict(x=good)),'medium')
        rows['medium']['mesh_elapsed_s']=20
        self.assertEqual(recommend(rows,triple,dict(x=good)),'fine')

    def test_all_terminal_objectives_must_settle_after_reset(self):
        point = dict(iteration_window=3, objectives=dict(dp=dict(iteration_abs_tol=.01), ui=dict(iteration_abs_tol=.001)))
        def sample(i,ui=.91,**kwargs):
            return dict(decision='continue', last=dict(iter=i), objective_values=dict(dp=1.,ui=ui), **kwargs)
        history = [sample(1,.8),sample(2),sample(3)]
        self.assertFalse(objective_window(history,point)['ready'])
        self.assertTrue(objective_window(history+[sample(4)],point)['ready'])
        self.assertFalse(objective_window(history+[sample(4,window_reset=True)],point)['ready'])
        self.assertFalse(objective_window(history+[dict(decision='recover'),sample(4)],point)['ready'])
        for bad in [sample(3),sample(4,float('inf')),dict(sample(4),objective_values={'dp':1.})]:
            with self.assertRaises(ValueError):
                objective_window(history+[bad],point)

    def test_grid_requires_fixed_conditions(self):
        raw=json.loads((Path(__file__).parents[1]/'demo/m4_study.json').read_bytes())
        with self.assertRaisesRegex(ValueError,'fixed conditions'):
            Study.model_validate(dict(raw,adaptive_mesh=True))

    def test_seeded_draws_constraints_and_normalization(self):
        variables = {k:Variable(role=k,field='temperature_k',minimum=280.,maximum=320.) for k in ('a','b')}
        options=dict(count=8,seed=7,goals={'loss':{'direction':'min'}},constraints=[dict(coefficients={'a':1.,'b':-1.},upper=0.)])
        for method in ['lhs','sobol']:
            sampler = Sampling(method=method,**options)
            points,audit=sampler.generate(variables,{'loss':None})
            self.assertEqual(sampler.generate(dict(reversed(variables.items())),{'loss':None}),(points,audit))
            self.assertTrue(audit['rejected'])
            self.assertTrue(all(p['values']['a']<=p['values']['b'] for p in points))
            self.assertTrue(all(p['values']['a']>p['values']['b'] for p in audit['rejected']))
            self.assertEqual(len(points)+len(audit['rejected']),8)
        for invalid in [dict(count=7),dict(constraints=[dict(coefficients={'unknown':1.},upper=2.)]),
                        dict(constraints=[dict(coefficients={'a':1.},upper=0.)])]:
            with self.assertRaises(ValueError):
                Sampling(method='sobol',**{**options,**invalid}).generate(variables,{'loss':None})

    def test_fixed_mesh_plan_preview_no_writes_and_no_permission_inheritance(self):
        demo=Path(__file__).parents[1]/'demo'
        plan=json.loads((demo/'m5_sampling.json').read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            project=prepare_project(Path(tmp),next((demo/'tier-b').glob('01-*')),variant=True)
            path=project/'project.json'
            raw=json.loads(path.read_bytes())
            raw['resources'].update(max_wall_seconds=90,min_free_disk_gb=1.)
            raw['solution']['stages'][0]['monitor']=dict(batch_iterations=5,window=2,consecutive=2,
                absolute_tol_kg_s=.0001,relative_tol=.001,residual_limits=dict.fromkeys(['continuity','x-velocity','y-velocity'],.001),max_sample_age_s=20)
            path.write_text(json.dumps(raw))
            preview=prepare(project,plan)
            self.assertFalse((project/'runs'/plan['name']).exists())
            with self.assertRaisesRegex(ValueError,'budget'):
                prepare(project,dict(plan,max_core_seconds=1))
            with self.assertRaisesRegex(ValueError,'not both'):
                prepare(project,dict(plan,points=[]))
            control=RunStore(create(project,plan)['control'])
            self.assertEqual(load(control),preview)
            for p in preview['points'].values():
                self.assertIsNone(RunStore(control.run_dir.parent/p['run_id']).get_active_grant())

    def test_observed_front_excludes_failed_and_unstable_points(self):
        goals=dict(cost=Goal(direction='min',upper=5.),flow=Goal(direction='max'))
        def row(x,y,stable=True):
            return dict(state='qualified',screening_key='same',objectives=dict(cost=dict(value=x,iteration_ok=stable),
                        flow=dict(value=y,iteration_ok=True)))
        rows=dict(a=row(1,2),b=row(3,4),dominated=row(3,2),unstable=row(0,5,False),over=row(6,8),missing=dict(state='blocked'))
        result=screen(rows,goals)
        self.assertEqual(result['observed_pareto'],['a','b'])
        self.assertEqual(result['planned'],6)
        self.assertEqual(result['feasible'],3)
        self.assertIsNone(result['recommendation'])
        rows['b']['screening_key']='other'
        self.assertFalse(screen(rows,goals)['observed_pareto'])
