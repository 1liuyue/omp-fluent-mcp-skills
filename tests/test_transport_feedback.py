import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from omp_platform.post.credibility import _band_fractions, _cut, split_flux
from omp_platform.studies.revisions import contrasts, revise
from omp_platform.studies.study_report import sensitivity, feedback
from omp_platform.store import RunStore, RunStoreError


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.design = SimpleNamespace(min_ratio=1.3,max_iteration_fraction=.1,
                                      objectives={'response':SimpleNamespace(gci_limit_pct=1.)})

    def assess(self, values, scatter=(0.,0.,0.), local=False):
        rows = [dict(state='qualified',comparison_key='common',h_m=h,local_refinement=local,
                     objectives={'response':dict(value=x,iteration_range=s,iteration_ok=True)})
                for h,x,s in zip((4.,2.,1.),values,scatter)]
        return sensitivity(rows,'response',self.design)

    def test_iteration_scatter_targets_binding_pair_and_strictest_shared_budget(self):
        metric = self.assess([8.,4.,3.],(.3,.2,.01))
        result = feedback(['a','b','c'],{'load':metric})
        self.assertEqual(result['continue'],{'a':{'load':.2},'b':{'load':.05},'c':{'load':.05}})
        self.assertEqual(result['next'],'continue_iterations')
        self.assertNotIn('phi_ext_21',metric)
        metric = self.assess([8.,4.,3.],(0.,0.,.11))
        self.assertNotIn('a',feedback(['a','b','c'],{'load':metric})['continue'])

    def test_local_or_non_monotone_never_extrapolates(self):
        for values,kind in [([2.,4.,3.],'oscillatory'),([2.,4.,1.],'oscillatory_divergent'),
                            ([2.,3.,5.],'divergent'),([2.,2.,2.],'indeterminate')]:
            metric = self.assess(values)
            self.assertEqual(metric['sequence'],kind)
            self.assertNotIn('phi_ext_21',metric)
            decision = feedback(['a','b','c'],{'load':metric})
            self.assertEqual(decision['additional_grid_required'],kind!='indeterminate')
            self.assertFalse(feedback(['a','b','c'],{'load':metric},has_finer=True)['additional_grid_required'])
        self.assertEqual(self.assess([17.,5.,2.],local=True)['reason'],'local_refinement_not_systematic')
        self.assertAlmostEqual(self.assess([17.,5.,2.])['phi_ext_21'],1.)

    def test_one_atomic_allocation_even_after_process_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp)/'control')
            store.init_run(decision='reference',run_id='control')
            store.reserve_feedback('first')
            RunStore(store.run_dir).reserve_feedback('first')
            with self.assertRaisesRegex(RunStoreError,'allocated'):
                RunStore(store.run_dir).reserve_feedback('second')
            self.assertEqual(store.get_kv('feedback_allocation'),'first')

    def test_changed_turbulence_does_not_drop_equation_or_loosen_limit(self):
        monitor = dict(residual_limits={'omega':1e-6,'k':1e-7})
        spec = dict(physics={},execution=dict(stages=[dict(monitor=monitor,discretization={'omega':'second-order-upwind'})]))
        revise(spec,dict(kind='models',turbulence='k-epsilon-realizable',schmidt=.6))
        self.assertEqual(monitor['residual_limits'],{'epsilon':1e-6,'k':1e-7})
        self.assertEqual(spec['execution']['stages'][0]['discretization'],{'epsilon':'second-order-upwind'})
        self.assertTrue(spec['physics']['enhanced_wall'])

    def test_implicit_defaults_are_frozen_across_model_switch(self):
        spec = dict(physics={},execution={'stages':[dict(monitor={'residual_limits':{'omega':.001}})]})
        schemes = dict(k='second-order-upwind',omega='second-order-upwind',pressure='second-order')
        revise(spec,dict(kind='models',turbulence='k-epsilon-realizable',schmidt=.7,baseline_discretization=schemes))
        self.assertEqual(spec['execution']['stages'][0]['discretization'],
                         dict(k='second-order-upwind',epsilon='second-order-upwind',pressure='second-order'))
        self.assertIn('omega',schemes)

    def test_model_contrasts_exclude_confounding_and_failed_runs(self):
        def row(model,sct,v):
            return dict(state='qualified',variant=dict(turbulence=model,schmidt=sct),contrast_key='mesh',
                        objectives=dict(drop=dict(value=v,unit='Pa',iteration_range=.01)))
        result = contrasts(dict(a=row('a',.5,2.),b=row('a',.7,2.01),c=row('b',.5,3.),
                                d=dict(row('b',.7,4.),contrast_key='other'),e=dict(state='failed')))
        self.assertEqual([r['factor'] for r in result],['schmidt','turbulence'])
        self.assertEqual([r['objectives']['drop']['exceeds_iteration_scatter'] for r in result],[False,True])


class TransportTests(unittest.TestCase):
    def test_reversed_faces_do_not_cancel_forward_throughput(self):
        record = split_flux(np.array([2.,-1.,3.,0.]),np.array([1.,3.,1.,1.]))
        self.assertEqual(record['reverse_to_forward'],.2)
        self.assertEqual(record['net_outward_kg_s'],4.)
        self.assertEqual(record['reverse_area_fraction'],.5)
        self.assertIsNone(split_flux(np.array([-1.]),np.array([1.]))['reverse_to_forward'])
        with self.assertRaises(ValueError):
            split_flux(np.array([np.nan]),np.array([1.]))

    def test_rotated_planar_cut_and_outside_station(self):
        points = np.array([[0.,0.],[1.,0.],[1.,1.],[0.,1.]])
        args = (points,np.array([0,1,1,2,2,3,3,0]),np.array([1,0,2,1,3,2,0,3]),
                np.repeat(np.arange(4),2),np.zeros(4,int),np.full(4,-1),1,np.ones(2)/np.sqrt(2))
        self.assertAlmostEqual(_cut(*args,np.array([.5,.5]))[0],np.sqrt(2))
        with self.assertRaisesRegex(ValueError,'misses'):
            _cut(*args,np.array([2.,2.]))

    def test_plane_crosses_concave_prism_in_two_disjoint_strips(self):
        ring = np.array([[0,0],[3,0],[3,3],[2,3],[2,1],[1,1],[1,3],[0,3]],float)
        points = np.vstack([np.column_stack((ring,np.full(8,z))) for z in (0.,2.)])
        faces = [list(reversed(range(8))),list(range(8,16))]
        for i in range(8):
            j = (i+1)%8
            faces.append([i,j,j+8,i+8])
        area = _cut(points,np.concatenate(faces),np.concatenate([np.roll(f,-1) for f in faces]),
                    np.repeat(np.arange(10),list(map(len,faces))),np.zeros(10,int),np.full(10,-1),1,
                    np.array([0.,1.,0.]),np.array([0.,2.,0.]))
        self.assertAlmostEqual(area[0],4.)

    def test_strip_crossing_is_area_split_not_centroid_assignment(self):
        polygon = np.array([[0.,0.,0.],[0.,2.,0.],[0.,0.,2.]])
        portions = _band_fractions([polygon,polygon[::-1]],np.array([0.,1.,0.]),np.array([0.,1.,2.]))
        np.testing.assert_allclose(portions,[[.75,.75],[.25,.25]])
        np.testing.assert_allclose(portions@np.array([4.,-2.]),[1.5,.5])
