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
        raw['mesh'] = dict(method='external-mesh-import', profile='laminar-channel',
                           producer_tool='offline', topology='hex', max_cells=10000)
        path.write_text(json.dumps(raw), encoding='utf-8')
        return project

    def accepted_mesh(self, store):
        from omp_platform.meshing.quality import native_mesh_check
        spec = store.verify_spec_snapshot_integrity()['spec']
        tx, _ = store.begin_transaction(layer='mesh', idempotency_key='mesh', preview_sha256='M',
                                        request={'patch': {'build_mesh': True}})
        method = spec['mesh']['method']
        folder = store.run_dir / 'setup' / 'mesh' / method / tx['tx_id']
        folder.mkdir(parents=True)
        volume = folder / 'volume.cas.h5'
        volume.write_bytes(b'accepted volume')
        check = folder / 'native-check.trn'
        check.write_text('minimum volume (m3): 1e-4\nminimum face area (m2): 1e-3\n Checking mesh.......\nDone.\n')
        report, ranges = folder / 'native-quality.trn', folder / 'ranges.json'
        report.write_text('Minimum Orthogonal Quality = 0.5\nMaximum Aspect Ratio = 2')
        ranges.write_text('{"orthogonal-quality":[0.5,1],"aspect-ratio":[1,2],"cell-equiangle-skew":[0,0.4]}')
        zones = {b['zone']: spec['boundaries'][role]['kind'] for role, b in spec['bindings'].items()}
        areas = {zone: 1. for zone in zones}
        receipt = dict(tx_id=tx['tx_id'], method=method, mesh_rel_path=volume.relative_to(store.run_dir).as_posix(),
                       input_sha256=spec['source']['sha256'], mesh_sha256=sha256_file(volume), cell_count=16,
                       boundary_areas=areas, native_check=native_mesh_check(check),
                       topology=dict(cell_zones=sorted(spec['regions']), boundary_zones=zones),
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
