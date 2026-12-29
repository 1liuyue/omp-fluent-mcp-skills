"""Reopening a research point never manufactures delivery, qualification or solver work."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_fluent_mcp.study import command, dispatch
from omp_platform.post.assessment import assess_run
from omp_platform.post.report import build_offline_report
from omp_platform.project import init_project_run
from omp_platform.store import RunStore
from omp_platform.studies.study import create, load
from omp_platform.studies.study_report import report
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from tests._host_receipts import host_matrix
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._assessment_run import freeze, solve_in, queue, final_files
from tests.test_command_outcomes import cli
from tests.test_signoff_assessment import PROFILE


class ResearchPoints(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(self.root),
                                     OMP_FLUENT_CONFIG=str(self.root / 'config.toml'),
                                     OMP_FLUENT_APPROVAL_SECRET='', OMP_FLUENT_REQUIRE_TTY='',
                                     OMP_FLUENT_STRICT_OOB='', OMP_FLUENT_REQUIRE_HMAC_TTL=''))
        self.project = freeze(self.root).run_dir.parent.parent

    def points(self):
        definition = dict(name='study', schema_version=1, max_core_seconds=100000,
                          variables={'speed': dict(role='inlet', field='velocity_m_s', minimum=.1, maximum=1.)},
                          objectives={'flow': dict(metric='mass_flow', role='outlet', weighting='mass',
                                                   iteration_abs_tol=.01, gci_limit_pct=1.)},
                          points=[dict(name='low', scale=1., values={'speed': .2}),
                                  dict(name='high', scale=1., values={'speed': .8})])
        prepared = create(self.project, definition)
        control = RunStore(prepared['control'])
        return (control, load(control), *(RunStore(control.run_dir.parent / prepared['points'][key])
                                           for key in ('low', 'high')))

    def test_s18_completed_point_failed_numerically_opened_by_every_consumer(self):
        control, definition, low, high = self.points()
        solve_in(low, profile=PROFILE, converged=False)
        low.append_event(phase='deliver', action='delivery_attempt', target='J', status='failed',
                         mutating=True, detail=dict(reason_codes=['report_unwritable']))
        point = definition['points']['low']
        with patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=AssertionError('requeue')):
            first = dispatch(control, point, 'run', False)
            self.assertEqual(first['state'], 'completed')
            self.assertIn('delivery_error', first)
            self.assertEqual(first['assessment']['delivery']['state'], 'failed')
            self.assertEqual(first['assessment']['numerical']['state'], 'rejected')
            self.assertEqual(first['assessment']['evidence']['state'], 'complete')
            args = SimpleNamespace(action='run', path=control.run_dir, point='low', resume=False)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(command(args)['status'], 'incomplete')
            code, built = cli('build-report', low.run_dir)
            self.assertEqual(code, 0)
            second = dispatch(control, point, 'run', True)
            self.assertNotIn('delivery_error', second)
            with redirect_stdout(io.StringIO()):
                projection = command(args)
            self.assertEqual(projection['status'], 'ok')
            self.assertEqual(projection['points']['high']['state'], 'not_selected')
            self.assertEqual(projection['assessment']['selected_points'], ['low'])
            self.assertEqual(projection['assessment']['numerically_accepted_points'], [])
            self.assertIsNot(projection['assessment']['research_goal_met'], True)
            summary = report(control, definition)
            code, view = cli('study', 'report', control.run_dir)
            self.assertEqual(code, 0, view)
            self.assertEqual(view['qualified'], 0)
            self.assertTrue(view['command_outcome']['met'])
            self.assertEqual(view['points']['low']['comparison_eligible'], False)
            self.assertEqual(view['points']['low']['state'], 'unqualified')
            self.assertEqual(view['assessment']['comparison_eligible_points'], [])
            self.assertFalse(view['physical_qualified'])
            status = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root]).call_tool(
                'case_inspect', dict(run_dir=str(low.run_dir), verify_hashes=True))
            for row in (summary['points']['low'], view['points']['low'], second, built, status):
                result = row['assessment']
                self.assertEqual(result['numerical']['state'], 'rejected')
                self.assertEqual(result['basis'], second['assessment']['basis'])
                self.assertEqual(result['delivery']['state'], 'complete')
                self.assertEqual(result['physical_signoff']['state'], 'unsigned')
        self.assertEqual(len(low.list_transactions()), 1)
        self.assertIsNone(high.get_kv('solve_job'))

    def test_study_report_retains_execution_and_invalid_evidence_when_comparison_raises(self):
        control, definition, low, high = self.points()
        solve_in(low, profile=PROFILE, converged=False)
        solve_in(high, profile=PROFILE, converged=False)
        path = high.run_dir / 'solve/final/final.dat.h5'
        path.write_bytes(path.read_bytes()[::-1])
        value = report(control, definition)
        self.assertEqual(set(value['assessment']['executed_points']), {'low', 'high'})
        self.assertEqual(value['assessment']['numerically_rejected_points'], ['low'])
        self.assertEqual(value['assessment']['comparison_eligible_points'], [])
        bad = value['points']['high']
        self.assertEqual(bad['state'], 'blocked')
        self.assertEqual(bad['assessment']['transaction_integrity']['state'], 'committed')
        self.assertEqual(bad['assessment']['evidence']['state'], 'invalid')
        self.assertEqual(bad['assessment']['numerical']['state'], 'undetermined')
        self.assertFalse(bad['comparison_eligible'])

    def test_nonzero_worker_exit_is_not_itself_a_delivery_error(self):
        control, definition, low, _ = self.points()
        job = queue(low)
        matrix = host_matrix(dimension=low.verify_spec_snapshot_integrity()['spec']['source']['dimension'])

        def run_offline(path, timeout):
            self.assertEqual(path, low.run_dir)
            low.transition_solve_job('J', 'claim', worker='W')
            tx, _ = low.begin_transaction(layer='solve', idempotency_key='J', worker='W',
                                          preview_sha256=job['preview_sha256'], request={'patch': {'solve_spec': True}})
            from tests._assessment_run import stage_solution
            result = final_files(low, converged=False)
            stage_solution(low, tx['tx_id'])
            low.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=result)
            low.transition_solve_job('J', 'completed', worker='W', detail=tx['tx_id'])
            build_offline_report(low.run_dir)
            return 8

        with (patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', return_value=matrix),
              patch('omp_fluent_mcp.cli_ops.capability_matrix', return_value=matrix),
              patch('pyfluent_mcp_compat.server.create_backend', return_value=PyFluentBackend(launcher=self.fail)),
              patch('omp_fluent_mcp.study.BatchSubprocessRunner.run_worker', side_effect=run_offline) as worker):
            first = dispatch(control, definition['points']['low'], 'run', False)
            reopened = dispatch(control, definition['points']['low'], 'run', False)
            self.assertEqual(worker.call_count, 1)
        self.assertNotIn('delivery_error', first)
        self.assertEqual(first['worker_exit'], 8)
        self.assertEqual(first['worker_error'], 'worker_exit_after_commit')
        self.assertEqual(first['assessment'], reopened['assessment'])
        self.assertEqual(reopened['assessment']['delivery']['state'], 'complete')
