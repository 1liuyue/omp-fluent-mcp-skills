import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np

from omp_platform.geometry.features import match_faces
from omp_platform.jobs.convergence import Convergence
from omp_platform.jobs.supervision import SolveGuard
from omp_platform.meshing.feedback import layer_advice
from omp_platform.post.sections import cell_grid, section
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx.segments import SegmentJournal, checked_checkpoint
from omp_platform.tx.monitoring import _sample


class Controls(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = RunStore(self.root)
        self.store.init_run(decision='bounded read gap')
        grant = self.store.get_active_grant()
        self.store.transition_solve_job('job','submit',grant_id=grant['grant_id'],preview_sha256='p')
        with patch('time.time',return_value=86370.):
            self.store.transition_solve_job('job','claim',worker='owner')
        self.guard = SolveGuard(self.store,'owner',grant,{},'trial')

    def test_gap_pauses_without_advancing_and_resume_is_bounded(self):
        def wake(_):
            if self.store.get_kv('solve_job')['state'] == 'paused':
                self.assertEqual(self.store.get_kv('solve_job')['latest']['decision'], 'paused_missing_sample')
                self.store.transition_solve_job('job','resume')
        def read():
            self.assertEqual(self.store.get_kv('solve_job')['state'], 'running')
            return next(values)()
        def missing():
            raise LookupError('missing_surface_sample')
        with (patch('time.time', return_value=86375.),
              patch('omp_platform.jobs.supervision.time', wraps=time) as guard_clock):
            guard_clock.sleep.side_effect = wake
            values = iter([missing,lambda:27])
            self.assertEqual(_sample(self.guard,{'resample_attempts':1},read),(27,1))
            values = iter([missing,missing,lambda:28])
            self.assertEqual(_sample(self.guard,{'resample_attempts':1},read),(28,2))
            values = iter([missing]*3)
            with self.assertRaisesRegex(ValueError,'missing_after_resume'):
                _sample(self.guard,{'resample_attempts':1},read)
            with self.assertRaisesRegex(ValueError,'nan_or_inf'):
                _sample(self.guard,{},lambda: (_ for _ in ()).throw(ValueError('nan_or_inf')))

    def test_day_boundary_and_expired_lease_fences(self):
        with patch('time.time') as clock:
            deadline = self.store.get_kv('solve_job')['lease_until']
            for i in range(4):
                clock.return_value = deadline-25+i*20
                job = self.store.heartbeat('owner')
            self.assertGreater(job['lease_until'],deadline+60)
            clock.return_value += 31
            with self.assertRaisesRegex(RunStoreError,'lost_worker_lease'):
                self.store.heartbeat('owner')

    def test_storage_reserve_before_external_write(self):
        journal = SegmentJournal(self.guard, None, {'preview_sha256':'p'}, 'job')
        journal.pair_bytes = 10**16
        with patch('time.time',return_value=86375.), self.assertRaisesRegex(RunStoreError,'insufficient_checkpoint_space'):
            journal.begin('next')
        self.assertEqual(self.store.list_transactions(),[])

    def test_final_segment_binds_backend_and_snapshot(self):
        preview = dict(preview_sha256='p', patch={'solve_spec': True}, compiled_ops=[],
                       boundary_areas={}, expected_readback={}, context={},
                       backend='pyfluent-24.2.0', snapshot_sha256='snapshot')
        journal = SegmentJournal(self.guard, None, preview, 'job')
        journal.before = 'last-verified-segment'
        with patch('time.time', return_value=86375.):
            journal.begin('save_verify', final=True)
        tx, = self.store.list_transactions()
        self.assertEqual(tx['preview_sha256'], preview.pop('preview_sha256'))
        self.assertEqual(json.loads(tx['request_json']), preview)

    def test_mismatched_rollback_does_not_allow_resume(self):
        with patch('time.time',return_value=86375.):
            tx,_ = self.store.begin_transaction(idempotency_key='job:part:0',layer='solve',preview_sha256='p',
                                               worker='owner',request={'segment':0})
            self.store.finalize_transaction(tx_id=tx['tx_id'],status='committed',
                readback=dict(segment=0, resume_ref='good', elapsed_s=10, restartable=True))
            tx,_ = self.store.begin_transaction(idempotency_key='job:part:1',layer='solve',preview_sha256='p',
                                               worker='owner',request={'segment':1})
            self.store.finalize_transaction(tx_id=tx['tx_id'],status='rolled_back',checkpoint_ref='other')
            self.store.transition_solve_job('job','blocked',worker='owner')
            with self.assertRaisesRegex(RunStoreError,'verified rollback'):
                self.store.transition_solve_job('job','retry',preview_sha256='p')

    def test_restart_requires_matching_point_and_paired_hash(self):
        folder = self.root/'solve/checkpoints'
        folder.mkdir(parents=True,exist_ok=True)
        cas, dat = folder/'fresh.cas.h5',folder/'fresh.dat.h5'
        cas.write_bytes(b'case')
        with h5py.File(dat,'w') as f:
            f['settings/Case File']=[cas.name.encode()]
            f['settings/Data Variables']=[b'(autosave/solution-points ((40 (unsteady? . #f) (data-file . "a.dat.h5")) (80 (unsteady? . #f) (data-file . "d:\\folder\\fresh.dat.h5"))))']
        meta = folder/'fresh.ckpt.json'
        ref='pyfluent-ckpt-fresh'
        meta.write_text(json.dumps(dict(checkpoint_ref=ref,cas_name=cas.name,dat_name=dat.name,
                                       cas_sha256=sha256_file(cas),dat_sha256=sha256_file(dat))))
        record = dict(resume_ref=ref,metadata_sha256=sha256_file(meta),last_iteration=80)
        self.assertEqual(checked_checkpoint(self.root,record),ref)
        with self.assertRaisesRegex(ValueError,'iteration_mismatch'):
            checked_checkpoint(self.root,dict(record,last_iteration=40))
        cas.write_bytes(b'different')
        with self.assertRaisesRegex(ValueError,'pair_changed'):
            checked_checkpoint(self.root,record)

    def test_non_mass_quantities_must_settle(self):
        for field in ('pressure_pa','speed_m_s','mass_fraction','temperature_k','heat_rate_w'):
            obs=dict(role='discharge', field=field, species='carrier', absolute_tol=.01, relative_tol=.001)
            monitor=dict(residual_limits={'r':.01},window=2,consecutive=1,absolute_tol_kg_s=.01,
                         relative_tol=.01,max_sample_age_s=1,recovery=[],observables={'q':obs})
            settings=dict(roles={'discharge':'east'},material={},physics={},tolerances={'mass_balance_rel_tol':.001},
                          conditions={'west':{'kind':'velocity-inlet'},'east':{'kind':'pressure-outlet'}})
            settings['graph'] = dict(expanded_boundaries={z: dict(b, zone=z) for z, b in settings['conditions'].items()},
                                     physics=dict(thermal=dict(enabled=False), species=dict(components=[], reactions='off')))
            tracker=Convergence(monitor,settings)
            decisions=[]
            for x in [.2,.8,.2,.8,.8,.8,.8]:
                flux={'west':{'mass_flow_kg_s':1.},'east':{'mass_flow_kg_s':-1.,field:x,'fractions':{'carrier':x}}}
                decisions.append(tracker.sample({'r':1e-4},flux,.1)['decision'])
            self.assertEqual(decisions,['continue']*6+['converged'])


class Mesh(unittest.TestCase):
    def test_ambiguous_faces_and_limited_feedback(self):
        faces=[dict(id=name,planar=True,area_m2=1.,outward_normal=normal)
               for name,normal in [('left',[-1,0,0]),('right',[1,0,0])]]
        self.assertEqual(match_faces(faces,{'port':{'area_m2':1.}})['bindings'],{})
        self.assertEqual(match_faces(faces,{'a':{'id':'left'},'b':{'id':'left'}})['bindings'],{})
        self.assertEqual(match_faces(faces,{'discharge':{'normal':[1,0,0]}})['bindings'],{'discharge':'right'})
        self.assertEqual(layer_advice([35.,45.], target=1., first_height_m=.002)['proposed_height_m'],.001)
        self.assertEqual(layer_advice([np.nan,1.],target=1.)['status'],'blocked')

    @unittest.skipUnless(importlib.util.find_spec('pyvista'),'requires optional figures')
    def test_reversed_shards_concave_prism(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'domain.h5'
            # L-shaped base: a convex hull would erroneously include half a square.
            xy=[(0,0),(2,0),(2,1),(1,1),(1,2),(0,2)]
            pts=[(x,y,z) for z in (0.,1.) for x,y in xy]
            faces=[list(range(6)),list(range(11,5,-1))]
            for i in range(6):
                j=(i+1)%6
                faces.append([i,i+6,j+6,j])
            with h5py.File(path,'w') as h:
                m=h.create_group('meshes/1')
                m.attrs.update(dimension=3,nodeCount=12,cellCount=1,faceCount=8)
                for i,key in enumerate(('2','1')):
                    m.create_dataset('nodes/coords/'+key,data=pts[6*i:6*i+6]).attrs.update(minId=i*6+1,maxId=i*6+6)
                    g=m.create_group('faces/nodes/'+key)
                    g.attrs.update(minId=4*i+1,maxId=4*i+4)
                    shard=faces[4*i:4*i+4]
                    g['nnodes']=[len(f) for f in shard]
                    g['nodes']=[n+1 for f in shard for n in f]
                    m.create_dataset('faces/c0/'+key,data=[1]*4).attrs.update(minId=i*4+1,maxId=i*4+4)
                for k,v in dict(name=b'shell',minId=1,maxId=8,c1=0).items():
                    m['faces/zoneTopology/'+k]=[v]
                for k,v in dict(U=0.,V=0.,W=2.,DENSITY=3.).items():
                    h['results/1/phase-1/cells/SV_'+k+'/1']=[v]
            _,stats=section(cell_grid(path,path),[0,0,.43],[0,0,1])
            self.assertAlmostEqual(stats['area_m2'],3.)
            self.assertAlmostEqual(stats['forward_kg_s'],18.)
            with h5py.File(path,'r+') as h:
                h['meshes/1/faces/nodes/1'].attrs.update(minId=4,maxId=7)
            with self.assertRaisesRegex(ValueError,'Overlapping'):
                cell_grid(path,path)
