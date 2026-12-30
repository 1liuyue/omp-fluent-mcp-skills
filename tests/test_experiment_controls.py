import unittest
from copy import deepcopy

from omp_platform.studies.counterfactuals import Pair, check_factor, priorities
from omp_platform.jobs.endurance import Endurance, summarize
from omp_platform.post.study_metrics import native_window, objective_window
from omp_platform.tx.monitoring import checkpoint_reason
from pyfluent_mcp_compat.backends.monitored import check_controls


class DualRate(unittest.TestCase):
    def test_unstable_native_signal_vetoes_candidate_but_not_safety_checkpoints(self):
        point = dict(iteration_window=3,objectives=dict(rate=dict(metric='mass_flow', role='sink',
                    weighting='mass',iteration_abs_tol=.01)))
        spec = dict(study_point=point, expanded_boundaries={'sink':{'zone':'renamed'}})
        rows = [dict(fluxes={'renamed':dict(mass_flow_kg_s=x)}, decision='continue',
                     last=dict(iter=i),batch_elapsed_s=1.) for i,x in enumerate((-.8,-1.,-1.))]
        row = rows[-1]
        row.update(remaining=100, residual_ratio=.2, resamples=0, pathology={}, native_window=native_window(rows,spec))
        policy = dict(segment_batches=4, batch_iterations=10)
        self.assertIsNone(checkpoint_reason(row,3,policy,point))
        self.assertEqual(checkpoint_reason(row,4,policy,point),'periodic')
        self.assertEqual(checkpoint_reason(dict(row,resamples=1),1,policy,point),'anomaly')
        self.assertEqual(checkpoint_reason(dict(row,decision='recover'),1,policy,point),'recover')
        self.assertEqual(checkpoint_reason(dict(row,remaining=0),1,policy,point),'iteration_limit')
        row['window_reset'] = True
        self.assertEqual(native_window(rows,spec)['count'],1)
        del row['window_reset']
        rows[0]['fluxes']['renamed']['mass_flow_kg_s'] = -1.
        row['native_window'] = native_window(rows,spec)
        self.assertEqual(checkpoint_reason(row,1,policy,point),'candidate')
        for r in rows:
            r['objective_values'] = {'rate':-1.}
        self.assertTrue(objective_window(rows,point)['ready'])
        del rows[1]['objective_values']
        self.assertEqual(objective_window(rows,point)['count'],1)
        row['fluxes']['renamed']['mass_flow_kg_s'] = float('nan')
        with self.assertRaises(ValueError):
            native_window(rows,spec)

    def test_undeclared_drift_is_not_a_stage_change(self):
        controls = dict(equations={'flow':True},coupling='SIMPLE',schmidt=.7,wall_treatment='enhanced',
                        relaxation={'under_relaxation':{'pressure':.3,'mom':.7}},
                        discretization={'mom':'second-order-upwind','k':'second-order-upwind'})
        for change in [dict(coupling='Coupled'),dict(equations={'flow':False}),dict(schmidt=.5),
                       dict(wall_treatment='standard'),dict(discretization={'mom':'second-order-upwind'})]:
            with self.subTest(change=change),self.assertRaisesRegex(ValueError,'settings_drift'):
                check_controls(deepcopy(controls),dict(controls,**change),{},'reload',None,True)
        actual = deepcopy(controls)
        actual['relaxation']['under_relaxation']['pressure'] = .25
        methods = dict(recoveries=[dict(change={'urf_pressure':.25})])
        check_controls(deepcopy(controls),actual,methods,'recovery',None,True)
        actual['relaxation']['under_relaxation']['mom'] = .5
        with self.assertRaisesRegex(ValueError,'relaxation'):
            check_controls(deepcopy(controls),actual,methods,'recovery',None,True)
        first = dict(controls, discretization={'mom':'first-order-upwind'})
        with self.assertRaisesRegex(ValueError,'first_order'):
            check_controls(first,first,{},'reload',None,True)


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        survey = dict(point='a',outlet='exit',normal=[0.,1.,0.],species='dye',upstream_m=[.4,.3,.1],
                      reverse_limit=.01,profile_tol=.02,flux_tol=.01,jump_limit=.05)
        self.cfg = Pair(survey=survey,other_point='b',factor='extension',extension_m=2.)

    def test_station_problems_take_precedence_over_expensive_comparisons(self):
        obs = dict(flags=['backflow','cut_flux_inconsistent'],gradient=dict(over_limit_fraction=.2),
                   numerical_diffusion=dict(high_jump_and_pe_gt_two=5))
        self.assertEqual(priorities(obs,self.cfg.survey,.1),['review_station_geometry'])
        obs['flags'].pop()
        self.assertEqual(priorities(obs,self.cfg.survey,.1),['extension','local_sizing','compare_high_order_transport'])

    def test_shift_requires_same_physics_volume_and_direction(self):
        def fixture(length):
            spec = dict(physics={'thermal': {'enabled': False}}, materials={}, topology={}, characteristic_length={},
                        execution={}, acceptance={}, observations={}, sources={},
                        expanded_boundaries={'exit':dict(kind='pressure-outlet', zone='z')},
                        source=dict(kind='cad',sha256=str(length)),study_point=dict(objectives={}),
                        mesh_intent=dict(recipe=dict(method='mesher',tolerance=.01,refinements=[])))
            row = dict(resources=dict(signature={}),discretization={},volume_m3=length,controls_sha256='same')
            zone = dict(centroid_m=[0.,length,0.],mean_normal=[0.,1.,0.],area_m2=1.)
            return spec,row,dict(quality=dict(zones=dict(z=zone)))
        a,b = fixture(1.),fixture(3.)
        check_factor(self.cfg,*zip(a,b))
        b[1]['controls_sha256']='different'
        with self.assertRaisesRegex(ValueError,'reloaded solver controls'):
            check_factor(self.cfg,*zip(a,b))
        b = fixture(3.)
        b[0]['physics']['thermal']['enabled']=True
        with self.assertRaisesRegex(ValueError,'confounded'):
            check_factor(self.cfg,*zip(a,b))
        b = fixture(3.)
        b[2]['quality']['zones']['z']['centroid_m'] = [2.,1.,0.]
        with self.assertRaisesRegex(ValueError,'unmatched'):
            check_factor(self.cfg,*zip(a,b))
        b = fixture(3.)
        b[1]['volume_m3']=2.
        with self.assertRaisesRegex(ValueError,'volume'):
            check_factor(self.cfg,*zip(a,b))

    def test_wall_time_and_idle_do_not_count_as_sustained_work(self):
        cfg = Endurance(point='x',min_cells=100,min_iterations=2,min_active_seconds=30.,min_segments=2)
        limits = dict(max_ram_gb=1.,min_free_disk_gb=2.,max_wall_seconds=3600)
        parts = [dict(checkpoint_elapsed_s=1.,pair_bytes=100,batches=[dict(initial_iteration=i,completed=1,
                 last=dict(iter=i+1),batch_elapsed_s=5.)]) for i in range(2)]
        stats = dict(elapsed_s=3000,peak_sampled_rss_bytes=3e8,min_free_disk_bytes=4e9)
        result = summarize(parts,limits,cfg,100,stats)
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(result['active_batch_seconds'],10.)
        self.assertFalse(result['checks']['active'])
        parts[1]['batches'][0]['initial_iteration'] = 0
        with self.assertRaisesRegex(ValueError,'progress'):
            summarize(parts,limits,cfg,100,stats)
