from unittest.mock import patch
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import psutil

from omp_platform.jobs.convergence import Convergence
from omp_platform.jobs.supervision import SolveGuard, check_budget, workstation_slot
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx.simulation_spec import Monitor, Solution
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.backends.monitored import _adjust
from pyfluent_mcp_compat.server import OmpMcpServer


class TestControl(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = RunStore(self.root)
        self.store.init_run(decision='lease test')
        proposal = self.store.propose_grant(scope='write-approved', allow_actions=['solve', 'recover'])
        self.grant = self.store.approve_grant_oob(nonce=proposal['challenge_nonce'], grantor='unit test')
        self.store.transition_solve_job('J','submit',grant_id=self.grant['grant_id'],preview_sha256='P')

    def test_controls_reconnect_and_fence(self):
        self.store.transition_solve_job('J','claim',worker='W')
        self.store.begin_transaction(idempotency_key='J',layer='solve',preview_sha256='P',worker='W',request={})
        guard = SolveGuard(self.store,'W',self.grant,{},'tx')
        guard.publish({'decision':'continue','batch':2})
        client = OmpMcpServer(backend_mode='fake',allowed_roots=[self.root])
        args = {'run_dir':str(self.root)}
        client.call_tool('set_workflow_phase',{**args,'layer':'solve'})
        for action, state in [('pause','paused'),('resume','running'),('interrupt','interrupting')]:
            self.assertEqual(client.call_tool('solve_control',{**args,'action':action})['job']['state'],state)
            job = client.call_tool('solve_monitor',args)['solve_job']
            self.assertEqual(job['latest']['batch'],2)
        with self.assertRaisesRegex(RunStoreError,'operator_interrupt'):
            guard()
        with self.assertRaisesRegex(RunStoreError,'Live owner'):
            self.store.transition_solve_job('J','reconcile')
        self.store.revoke_active_grant()
        with self.assertRaisesRegex(RunStoreError,'revoked'):
            guard()

    def test_expired_owner_cannot_renew_or_submit(self):
        self.store.transition_solve_job('J','claim',worker='W')
        with patch('time.time',return_value=10**12):
            with self.assertRaisesRegex(RunStoreError,'lost_worker_lease'):
                self.store.heartbeat('W')
            with self.assertRaises(RunStoreError):
                self.store.begin_transaction(idempotency_key='J',layer='solve',preview_sha256='P',worker='W',request={})
        self.assertFalse(self.store.list_transactions())

    def test_preflight_retry_requires_exited_owner_and_same_plan(self):
        self.store.transition_solve_job('J','claim',worker='W')
        self.store.transition_solve_job('J','blocked',worker='W',detail='insufficient_available_memory')
        with self.assertRaisesRegex(RunStoreError,'still alive'):
            self.store.transition_solve_job('J','retry',preview_sha256='P')
        with self.assertRaisesRegex(RunStoreError,'unchanged'):
            self.store.transition_solve_job('J','retry',preview_sha256='changed')
        with patch('psutil.Process') as owner:
            owner.return_value.create_time.return_value=0
            queued=self.store.transition_solve_job('J','retry',preview_sha256='P')
        self.assertEqual(queued['state'],'queued')
        self.assertEqual(queued['job_id'],'J')
        with self.assertRaises(RunStoreError):
            self.store.transition_solve_job('J','retry',preview_sha256='P')

    def test_retry_requires_verified_empty_rollback_and_identical_preview(self):
        self.store.transition_solve_job('J','claim',worker='W')
        tx,_ = self.store.begin_transaction(idempotency_key='J:part:0',layer='solve',preview_sha256='P',worker='W',request={'segment':0})
        self.store.finalize_transaction(tx_id=tx['tx_id'],status='rolled_back',checkpoint_ref='empty-owned:'+tx['tx_id'])
        self.store.transition_solve_job('J','blocked',worker='W')
        with self.assertRaises(RunStoreError):
            self.store.transition_solve_job('J','retry',preview_sha256='other')
        job = self.store.transition_solve_job('J','retry',preview_sha256='P')
        self.assertNotEqual(job['job_id'],'J')
        self.assertEqual(self.store.transition_solve_job(job['job_id'],'claim',worker='W2')['generation'],2)
        with self.assertRaises(RunStoreError):
            self.store.heartbeat('W')

    def test_adjustment_budget_and_negative_controls(self):
        for change in ({'urf_pressure':-1.}, {'urf_pressure':0.}, {'urf_pressure':1.1},
                       {'urf_pressure':.25,'urf_momentum':.4}, {'energy':.3}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                Solution(initialization='standard',stages=[dict(iterations=100)], coupling='SIMPLE',initial_relaxation=change)
        self.store.transition_solve_job('J','claim',worker='W')
        server = FakeFluentBackend(initial_state={'urf_pressure':.3,'urf_momentum':.7})
        server.connect()
        guard = SolveGuard(self.store,'W',self.grant,{},'tx')
        policy = {'recovery':[{'urf_pressure':.25}]}
        with patch.object(self.store, 'verify_spec_snapshot_integrity', return_value={'ok':True,'spec':{}}):
            ref = _adjust(server,guard,.05,policy)
            self.assertEqual(server.read_state(),{'urf_pressure':.25,'urf_momentum':.7})
            self.assertTrue(server.rollback(ref)['verified'])
            self.assertEqual(server.read_state()['urf_pressure'],.3)
            with self.assertRaisesRegex(ValueError,'attempt_budget_exhausted'):
                _adjust(server,guard,.04,policy)
        state = RunStore(self.root).get_recovery_state()
        self.assertEqual(state['attempts'],1)
        self.assertTrue(state['halted'])

    def test_dead_owner_before_apply(self):
        self.crash('before')
        self.assertEqual(self.store.transition_solve_job('J','reconcile')['state'],'blocked')
        with self.assertRaises(RunStoreError):
            self.store.transition_solve_job('J','retry',preview_sha256='P')
        self.assertEqual(self.store.has_unresolved_transactions(),[])

    def test_dead_owner_after_apply(self):
        self.crash('pending')
        self.assertEqual(self.store.transition_solve_job('J','reconcile')['state'],'unknown-interrupted')
        self.assertEqual(self.store.has_unresolved_transactions()[0]['status'],'unknown-interrupted')
        with self.assertRaises(RunStoreError):
            self.store.transition_solve_job('J','claim',worker='W2')

    def test_dead_owner_after_commit(self):
        self.crash('committed')
        self.assertEqual(self.store.transition_solve_job('J','reconcile')['state'],'completed')
        with self.assertRaises(RunStoreError):
            self.store.transition_solve_job('J','claim',worker='W2')

    def crash(self, stage):
        code = '''import os,sys
from omp_platform.store import RunStore
s = RunStore(sys.argv[1]); s.transition_solve_job('J','claim',worker='W')
if sys.argv[2] != 'before':
    tx,_ = s.begin_transaction(idempotency_key='J',layer='solve',preview_sha256='P',worker='W',request={})
    (s.run_dir/'external.dat').write_bytes(b'written')
    if sys.argv[2]=='committed':
        s.finalize_transaction(tx_id=tx['tx_id'],status='committed',readback={'final_verified':True})
os._exit(17)'''
        proc = subprocess.run([sys.executable,'-c',code,str(self.root),stage],timeout=10)
        self.assertEqual(proc.returncode,17)
        # On Windows a signalled process can still be visible by PID and
        # creation time briefly. Observe the same identity as the lease
        # guard before testing recovery. Never take ownership on timeout.
        job = self.store.get_kv('solve_job')
        self.assertEqual(job['worker'], 'W')
        deadline = time.monotonic() + 5
        while True:
            try:
                if psutil.Process(job['pid']).create_time() != job['process_start']:
                    break
            except psutil.NoSuchProcess:
                break
            if time.monotonic() >= deadline:
                self.fail('exited subprocess still owns the recorded process identity')
            time.sleep(.02)

    def test_exhaustion_and_contention(self):
        with patch('tempfile.gettempdir',return_value=str(self.root)), workstation_slot():
            with self.assertRaisesRegex(RunStoreError,'workstation_busy'), workstation_slot():
                self.fail('concurrent launch')
        with self.assertRaisesRegex(RunStoreError, r'memory_budget_exceeded: sampled_rss_bytes=[1-9]\d*, limit_bytes=1000$'):
            check_budget(self.root, {'max_ram_gb':1e-6}, 2)
        for params in [{'max_wall_seconds':1},{'min_free_disk_gb':1e12}]:
            with self.assertRaises(RunStoreError):
                check_budget(self.root,params,2)


class TestWindows(unittest.TestCase):
    def setUp(self):
        self.policy = Monitor(batch_iterations=5,window=2,consecutive=2,absolute_tol_kg_s=1e-8,
                              relative_tol=.001,residual_limits={'r':.01},max_sample_age_s=1,
                              recovery=[{'urf_pressure':.2}]).model_dump()
        self.controller = Convergence(self.policy,{'conditions':{'up':{'kind':'velocity-inlet'},
            'out':{'kind':'pressure-outlet'}},'material':{},'physics':{},'tolerances':{'mass_balance_rel_tol':.01}})

    def sample(self,x=1.,r=.001,age=.1):
        return self.controller.sample({'r':r},{'up':{'mass_flow_kg_s':x},'out':{'mass_flow_kg_s':-x}},age)['decision']

    def test_only_consecutive_stable_windows_pass(self):
        self.assertEqual([self.sample(x) for x in [1.,1.,1.,2.,1.,1.,1.,1.,1.]],['continue']*8+['converged'])

    def test_missing_stale_bad_and_oscillating(self):
        for r,age in [(-1.,.1),(float('nan'),0.),(.1,2.)]:
            with self.assertRaises(ValueError):
                self.sample(r=r,age=age)
        with self.assertRaises(ValueError):
            self.controller.sample({}, {}, 0)
        self.assertNotIn('converged',[self.sample(x) for x in [1.,2.]*6])

    def test_looser_monitor_cannot_override_solver(self):
        self.controller = Convergence(self.policy,{'conditions':self.controller.spec['boundaries'],
            'material':{},'physics':{},'tolerances':self.controller.tolerances, 'residual_criteria':{'r':1e-10}})
        self.assertNotIn('converged',[self.sample(r=1e-8) for _ in range(6)])

    def test_stalled_not_single_spike(self):
        self.assertEqual([self.sample(r=x) for x in [.1,.1,.11,.11]],['continue']*3+['recover'])
