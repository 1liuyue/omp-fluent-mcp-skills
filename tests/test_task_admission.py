"""Autonomous task preflight mixin and core mesh/solve scope tests."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_fluent_mcp.cli_ops import admit_task
from omp_platform.project import init_project_run, register_input_file
from omp_platform.store import RunStore, RunStoreError, sha256_file
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project
from tests._host_receipts import host_matrix
from tests.workstation import isolated_workstation


class TaskProject:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(isolated_workstation(self.root))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(self.root),
                                     OMP_FLUENT_CONFIG=str(self.root / 'config.toml')))
        self.enterContext(patch('builtins.input', side_effect=AssertionError('interactive approval requested')))
        self.backend = PyFluentBackend(launcher=self.fail)
        self.enterContext(patch('pyfluent_mcp_compat.server.create_backend', return_value=self.backend))
        self.operations = {row['operation']: row for row in host_matrix()['operations']}
        self.enterContext(patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', side_effect=self.host_matrix))
        self.enterContext(patch('omp_fluent_mcp.cli_ops.capability_matrix', side_effect=self.host_matrix))

    def host_matrix(self, *args, **kwargs):
        return dict(host_matrix(*args, **kwargs), operations=list(self.operations.values()))

    def cli(self, *args, expected=0):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main([str(arg) for arg in args])
        self.assertEqual(code, expected, output.getvalue() + errors.getvalue())
        return json.loads(output.getvalue() or errors.getvalue())

    def project(self):
        project = prepare_synthetic_project(self.root, '04-species-transport')
        prompt = self.root / 'task.txt'
        prompt.write_text('Solve for the outlet mass fraction and generate the planned figures.')
        register_input_file(project, prompt, category='prompts')
        return project

    def freeze(self, project, run_id='trial'):
        return RunStore(init_project_run(project, decision='execute frozen task', run_id=run_id)['run_dir'])

    def mesh_project(self):
        project = self.project()
        path = project / 'project.json'
        raw = json.loads(path.read_bytes())
        raw["mesh_intent"] = dict(backend="external-import", domain_extraction="direct_fluid")
        raw["mesh_intent"]["recipe"] = dict(method='external-mesh-import', profile='laminar-channel',
                           producer_tool='offline', topology='hex', max_cells=10000)
        path.write_text(json.dumps(raw), encoding='utf-8')
        return project

    def accepted_mesh(self, store):
        from omp_platform.meshing.quality import native_mesh_check
        spec = store.verify_spec_snapshot_integrity()['spec']
        tx, _ = store.begin_transaction(layer='mesh', idempotency_key='mesh', preview_sha256='M',
                                        request={'patch': {'build_mesh': True}})
        method = spec['mesh_intent']['recipe']['method']
        folder = store.run_dir / 'setup' / 'mesh' / method / tx['tx_id']
        folder.mkdir(parents=True)
        volume = folder / 'volume.cas.h5'
        volume.write_bytes(b'accepted volume')
        check = folder / 'native-check.trn'
        check.write_text('minimum volume (m3): 1e-4\nminimum face area (m2): 1e-3\n Checking mesh.......\nDone.\n')
        report, ranges = folder / 'native-quality.trn', folder / 'ranges.json'
        report.write_text('Minimum Orthogonal Quality = 0.5\nMaximum Aspect Ratio = 2')
        ranges.write_text('{"orthogonal-quality":[0.5,1],"aspect-ratio":[1,2],"cell-equiangle-skew":[0,0.4]}')
        zones = {b['zone']: spec['boundaries'][role]['kind'] for role, b in spec['expanded_boundaries'].items()}
        areas = {zone: 1. for zone in zones}
        receipt = dict(tx_id=tx['tx_id'], method=method, mesh_rel_path=volume.relative_to(store.run_dir).as_posix(),
                       input_sha256=spec['source']['sha256'], mesh_sha256=sha256_file(volume), cell_count=16,
                       boundary_areas=areas, native_check=native_mesh_check(check),
                       topology=dict(cell_zones=sorted(r['zone'] for r in spec['topology']['regions'].values()), boundary_zones=zones),
                       quality=dict(cell_types=[4], native_report_sha256=sha256_file(report),
                                    native_ranges_sha256=sha256_file(ranges), native_check_sha256=sha256_file(check),
                                    metrics=dict(min_cell_volume=.0001, min_orthogonal_quality=.5,
                                                 max_skewness=.4, max_aspect_ratio=2)))
        store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=receipt, boundary_areas=areas)
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        audit = server.call_tool('mesh_audit', {'run_dir': str(store.run_dir)})
        self.assertEqual(audit['handoff']['verdict'], 'EVIDENCE-COMPLETE', audit)


class AutonomousTask(TaskProject, unittest.TestCase):
    def test_autonomous_preflight_mesh_handoff_and_solve_submit(self):
        store = self.freeze(self.mesh_project())
        res = admit_task(store.run_dir, operation='mesh')
        self.assertEqual(res['status'], 'active')
        self.assertEqual(res['mode'], 'autonomous')
        self.assertEqual(res['grant_id'], 'autonomous')
        self.accepted_mesh(store)
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        audit = server.call_tool('mesh_audit', dict(run_dir=str(store.run_dir)))
        self.assertEqual(audit['assessment']['scope'], 'mesh')
        self.assertEqual(audit['assessment']['numerical']['state'], 'accepted')

        job = self.cli('solve', 'submit', store.run_dir)['job']
        self.assertEqual(job['grant_id'], 'autonomous')
        claimed = store.transition_solve_job(job['job_id'], 'claim', worker='offline')
        self.assertEqual(claimed['state'], 'running')

    def test_stop_task_blocks_autonomous_preflight_and_submit(self):
        store = self.freeze(self.project())
        store.revoke_active_grant(reason='emergency_stop', stop_scope='task')
        with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
            admit_task(store.run_dir, operation='solve')
        self.cli('solve', 'submit', store.run_dir, expected=1)

    def test_worker_preview_rechecks_operation_receipts(self):
        store = self.freeze(self.project())
        server = OmpMcpServer(backend=self.backend, allowed_roots=[self.root])
        store.set_session_layer(server.session_id, "solve")
        server.worker_id = "offline"
        args = dict(run_dir=str(store.run_dir), dry_run=True, patch={"solve_spec": True})
        first = server.call_tool("cfd_transaction", args)
        self.assertEqual(first["status"], "preview", first)
        proof = server.worker_preview[2]
        self.operations["load_mesh"]["evidence"] = "replacement"
        from omp_platform.tx.binding import BindingError
        with self.assertRaisesRegex(BindingError, "stale_preview"):
            proof.verify()
        second = server.call_tool("cfd_transaction", args)
        self.assertNotEqual(first["preview_sha256"], second["preview_sha256"])
        del self.operations["save_verify"]
        denied = server.call_tool("cfd_transaction", args)
        self.assertEqual(denied["error_code"], "operation_not_verified", denied)
        self.assertNotIn("preview_sha256", denied)
        self.assertFalse(store.list_transactions())


from unittest.mock import Mock
from omp_platform.store import RunStoreError


class Generality(unittest.TestCase):
    def test_running_guard_rejects_loss_of_one_granted_action(self):
        from omp_platform.jobs.supervision import SolveGuard
        store = Mock()
        grant = dict(scope="write-approved", grant_id="bound", allow_actions=["solve", "qualify"])
        guard = SolveGuard(store, None, grant, {}, "tx")
        store.get_recovery_state.return_value = None
        store.verify_spec_snapshot_integrity.return_value = dict(
            ok=True, anchored=True, spec={"schema_version": 4, "execution": {"stages": [{"steps": 2}]}, "physics": {"flow": {"time_mode": "transient", "compressible": True}}})
        store.get_active_grant.return_value = dict(grant, allow_actions=["solve"])
        with self.assertRaisesRegex(RunStoreError, "permission_denied"):
            guard()


class RetryEvidence(unittest.TestCase):
    def test_retry_binds_terminal_tx_and_claim_authorization(self):
        import psutil
        from tests._assessment_run import freeze, queue, final_files, stage_solution
        from omp_platform.post.solve_evidence import verified_job_solution

        with tempfile.TemporaryDirectory() as tmp:
            store = freeze(Path(tmp))
            queue(store)
            store.transition_solve_job("J", "claim", worker="first")
            first, _ = store.begin_transaction(idempotency_key="J", layer="solve", preview_sha256="P",
                                                worker="first", request={"patch": {"solve_spec": True}})
            store.finalize_transaction(tx_id=first["tx_id"], status="rolled_back",
                                       checkpoint_ref="empty-owned:" + first["tx_id"])
            store.transition_solve_job("J", "blocked", worker="first")
            with patch("psutil.Process", side_effect=psutil.NoSuchProcess(1)):
                retry = store.transition_solve_job("J", "retry", preview_sha256="P")
            key = retry["job_id"]
            self.assertEqual(key, "J:" + first["tx_id"])
            store.transition_solve_job(key, "claim", worker="second")
            tx, _ = store.begin_transaction(idempotency_key=key, worker="second", layer="solve",
                                             preview_sha256="P", request={"patch": {"solve_spec": True}})
            result = final_files(store)
            stage_solution(store, tx["tx_id"])
            store.finalize_transaction(tx_id=tx["tx_id"], status="committed", readback=result)
            job = store.transition_solve_job(key, "completed", worker="second", detail=tx["tx_id"])
            self.assertEqual(verified_job_solution(store)[1]["tx_id"], tx["tx_id"])
            for change in (dict(job_id="J"), dict(detail=first["tx_id"]), dict(preview_sha256="different"),
                           dict(grant_id="unrelated"), dict(worker="first"), dict(generation=1)):
                with self.subTest(change=change), store._connect(write=True) as db:
                    db.execute("UPDATE run_kv SET value_json=? WHERE key='solve_job'", (json.dumps(dict(job, **change)),))
                with self.assertRaisesRegex(ValueError, "job_(transaction|authorization)_mismatch"):
                    verified_job_solution(store)
