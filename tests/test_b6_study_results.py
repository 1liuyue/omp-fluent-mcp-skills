"""Study results must account for the frozen family, not just the successful rows."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_platform.post.facts import read_assessment_facts
from omp_platform.post.outcomes import assess_point, study_assessment
from omp_platform.store import RunStoreError, sha256_file
from omp_platform.studies.adaptive import choose
from omp_platform.studies.study import Study
from omp_platform.studies.study_report import report, sensitivity
from tests._assessment_run import final_files, freeze, queue, solve_in, stage_solution
from tests._host_receipts import host_matrix
from tests.test_pub_checkpoints import CheckpointWriter
from tests.test_command_outcomes import cli
from tests.test_signoff_assessment import PROFILE
from tests import test_study_assessment


def grid_case():
    scales = {'coarse': 4., 'medium': 2., 'fine': 1., 'reserve': .5}
    plan = Study.model_validate(dict(
        name='study', schema_version=1, max_core_seconds=100000, adaptive_mesh=True,
        variables={}, objectives={k: dict(metric='temperature', role=k, weighting='mass',
                                          iteration_abs_tol=.01, gci_limit_pct=1.) for k in ('a', 'b')},
        points=[dict(name=k, scale=h, values={}) for k, h in scales.items()]))
    points = {k: dict(run_id='run-' + k, scale=h) for k, h in scales.items()}
    measured = {k: dict(h_m=h, mesh_sha256='mesh-' + k, tx_id='tx-' + k) for k, h in scales.items()}
    selected = choose(scales, measured, plan.min_ratio)
    rows = {}
    for k, p in points.items():
        if k not in selected['selected']:
            rows[k] = dict(state='not_selected', selected=False, comparison_eligible=False)
            continue
        review = dict(run_id=p['run_id'], verification_depth='full', validity='current',
                      execution=dict(state='completed'),
                      transaction_integrity=dict(state='committed', terminal_tx_id='solve-' + k),
                      numerical=dict(state='accepted'), evidence=dict(state='complete'),
                      gates=dict(inputs=dict(finding='met')), delivery=dict(state='pending'),
                      physical_signoff=dict(state='unsigned'))
        values = {name: dict(value=300. + p['scale']**2, iteration_ok=True, iteration_range=.001)
                  for name in plan.objectives}
        rows[k] = dict(p, **measured[k], assessment=review, state='qualified', comparison_eligible=True,
                       case_sha256='case-' + k, data_sha256='data-' + k, comparison_key='same',
                       source=dict(tx_id='solve-' + k, receipt_sha256='receipt-' + k, fields_rehashed=True),
                       objectives=values, variables={})
    names = selected['selected']
    metrics = {k: sensitivity([rows[n] for n in names], k, plan) for k in plan.objectives}
    grids = [dict(points=names, variables={}, metrics=metrics)]
    return rows, grids, dict(plan=plan.model_dump(), points=points), selected


class FamilyResults(unittest.TestCase):
    def test_successful_criteria_are_not_proof_of_a_denominator(self):
        rows, grids, _, _ = grid_case()
        self.assertIsNone(study_assessment(rows, grids=grids)['research_goal_met'])
        self.assertIsNone(study_assessment({}, grids=grids)['research_goal_met'])
        rows['coarse']['assessment']['numerical']['state'] = 'rejected'
        self.assertIs(study_assessment(rows, grids=grids)['research_goal_met'], False)


    def test_only_a_ready_frozen_selection_can_leave_candidates_out(self):
        rows, grids, definition, selected = grid_case()

        def assess(selection):
            return study_assessment(rows, grids=grids, definition=definition, selection=selection)

        result = assess(selected)
        self.assertIs(result['research_goal_met'], True)
        self.assertEqual(result['delivered_points'], [])
        self.assertEqual(result['comparison_eligible_points'], ['coarse', 'medium', 'fine'])
        self.assertEqual(result['not_selected_points'], ['reserve'])
        for invalid in (None, dict(selected, state='probe'), dict(selected, selected=[]),
                        dict(selected, selected=['coarse', 'medium', 'reserve'])):
            with self.subTest(selection=invalid):
                self.assertIsNone(assess(invalid)['research_goal_met'])
        definition['plan']['adaptive_mesh'] = False
        self.assertIsNone(assess(None)['research_goal_met'])
        self.assertIsNone(assess(selected)['research_goal_met'])
        rows.pop('reserve')
        self.assertEqual(assess(None)['missing_points'], ['reserve'])
        self.assertIsNone(assess(None)['research_goal_met'])

    def test_partial_or_historical_metric_records_cannot_hide_a_refutation(self):
        rows, grids, definition, selected = grid_case()
        for metrics in (None, {}, {'a': None}, {'a': {'meets_limit': True}, 'b': {'meets_limit': True}}):
            with self.subTest(metrics=metrics):
                grids[0]['metrics'] = metrics
                assessment = study_assessment(rows, grids=grids, definition=definition, selection=selected)
                self.assertIsNone(assessment['research_goal_met'])
        grids[0]['metrics'] = {'a': {'meets_limit': False}, 'b': None}
        assessment = study_assessment(rows, grids=grids, definition=definition, selection=selected)
        self.assertIs(assessment['research_goal_met'], False)

    def test_recomputed_numbers_do_not_replace_terminal_provenance(self):
        for change in ('absent', 'unhashed', 'other_transaction', 'missing_data'):
            with self.subTest(change=change):
                rows, grids, definition, selected = grid_case()
                row = rows['medium']
                if change == 'absent':
                    del row['source']
                elif change == 'unhashed':
                    row['source']['fields_rehashed'] = False
                elif change == 'other_transaction':
                    row['source']['tx_id'] = 'other'
                else:
                    del row['data_sha256']
                design = Study.model_validate(definition['plan'])
                triple = [rows[k] for k in selected['selected']]
                grids[0]['metrics'] = {k: sensitivity(triple, k, design) for k in design.objectives}
                result = study_assessment(rows, grids=grids, definition=definition, selection=selected)
                self.assertIsNone(result['research_goal_met'])
                self.assertNotIn('medium', result['comparison_eligible_points'])

    def test_feedback_cannot_reuse_the_parent_grid_even_for_identical_values(self):
        rows, grids, definition, _ = grid_case()
        definition['plan'].update(name='continued', adaptive_mesh=False)
        definition['plan']['points'].pop()
        rows.pop('reserve')
        definition['points'].pop('reserve')
        definition['revision'] = dict(kind='feedback', control='study', options={'family': 0})
        definition['points']['medium'].update(run_id='continued-medium', parent_id='run-medium')
        rows['medium']['run_id'] = rows['medium']['assessment']['run_id'] = 'continued-medium'
        self.assertIsNone(study_assessment(rows, grids=grids, definition=definition)['research_goal_met'])
        current = Study.model_validate(definition['plan'])
        grids[0]['metrics'] = {k: sensitivity(list(rows.values()), k, current) for k in current.objectives}
        self.assertIs(study_assessment(rows, grids=grids, definition=definition)['research_goal_met'], True)
        rows['medium']['source'] = dict(tx_id='different')
        self.assertIsNone(study_assessment(rows, grids=grids, definition=definition)['research_goal_met'])

    def test_failed_sibling_or_incomplete_sliding_family_cannot_be_dropped(self):
        rows, grids, definition, _ = grid_case()
        definition['plan']['adaptive_mesh'] = False
        rows['reserve'] = dict(rows['fine'], state='failed', comparison_eligible=False,
                               assessment=dict(rows['fine']['assessment'], numerical=dict(state='rejected')))
        result = study_assessment(rows, grids=grids, definition=definition)
        self.assertEqual(result['failed_points'], ['reserve'])
        self.assertIs(result['research_goal_met'], False)
        rows['reserve'] = dict(rows['fine'], scale=.5, run_id='run-reserve', assessment=dict(
            rows['fine']['assessment'], run_id='run-reserve'))
        self.assertIsNone(study_assessment(rows, grids=grids, definition=definition)['research_goal_met'])

    def test_every_metric_and_member_must_still_describe_the_same_grid(self):
        for change in ('empty', 'incomplete', 'foreign', 'stale', 'missing', 'uncommitted',
                       'not_current', 'unverified', 'duplicate', 'changed_run', 'stale_mesh', 'old_point'):
            with self.subTest(change=change):
                rows, grids, definition, selected = grid_case()
                grid = grids[0]
                metrics = grid['metrics']
                if change == 'empty':
                    metrics.clear()
                elif change == 'incomplete':
                    del metrics['a']
                elif change == 'foreign':
                    grid['points'] = ['coarse', 'medium', 'reserve']
                elif change == 'stale':
                    rows['medium']['objectives']['b']['value'] += .1
                elif change == 'missing':
                    rows.pop('fine')
                elif change == 'uncommitted':
                    rows['fine']['assessment']['transaction_integrity']['state'] = 'unknown'
                elif change == 'not_current':
                    rows['fine']['assessment']['validity'] = 'stale'
                elif change == 'unverified':
                    rows['fine']['assessment']['evidence']['state'] = 'incomplete'
                elif change == 'duplicate':
                    grids.append(grid)
                elif change == 'changed_run':
                    rows['medium']['run_id'] = rows['coarse']['run_id']
                elif change == 'old_point':
                    rows['medium']['objectives']['a'].pop('iteration_range')
                else:
                    rows['medium']['mesh_sha256'] = 'another'
                review = study_assessment(rows, grids=grids, definition=definition, selection=selected)
                self.assertIsNone(review['research_goal_met'])


class StudyResults(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(root),
                                     OMP_FLUENT_CONFIG=str(root / 'config.toml')))
        self.project = freeze(root).run_dir.parent.parent
        self.control, self.definition, self.low, self.high = test_study_assessment.ResearchPoints.points(self)

    def test_read_only_report_rejects_a_caller_shrunk_denominator(self):
        self.definition['plan']['points'].pop()
        self.definition['points'].pop('high')
        with self.assertRaisesRegex(ValueError, 'definition'):
            report(self.control, self.definition)
        code, result = cli('study', 'report', self.control.run_dir)
        self.assertEqual(code, 0, result)
        self.assertEqual(result['assessment']['planned_points'], ['low', 'high'])
        self.assertIsNone(result['assessment']['research_goal_met'])
        self.assertTrue(result['command_outcome']['met'])

    def test_reopening_a_job_cannot_lend_another_birth_its_execution(self):
        solve_in(self.low, profile=PROFILE, converged=False)
        facts = read_assessment_facts(self.low, depth='full', include_history=True)
        with self.low._connect(write=True) as db:
            db.execute("DELETE FROM run_kv WHERE key='task_lineage'")
        with self.assertRaises((RunStoreError, ValueError)):
            assess_point(self.low)
        with self.assertRaises((RunStoreError, ValueError)):
            assess_point(self.low, facts=facts)
        code, result = cli('study', 'report', self.control.run_dir)
        self.assertNotEqual(code, 0, result)
        self.assertFalse(result['command_outcome']['met'])

    def test_terminal_without_job_is_observed_but_not_accepted_without_checkpoints(self):
        solve_in(self.low, profile=PROFILE, job=False)
        result = report(self.control, self.definition)
        self.assertEqual(result['assessment']['executed_points'], ['low'])
        self.assertEqual(result['assessment']['committed_points'], ['low'])
        self.assertEqual(result['assessment']['undetermined_points'], ['low', 'high'])
        self.assertEqual(result['points']['low']['state'], 'unqualified')
        self.assertEqual(result['points']['low']['window_reason'], 'insufficient_checkpoints')
        self.assertIsNone(self.low.get_kv('solve_job'))

    def solve_point(self, store):
        from omp_platform.jobs.supervision import SolveGuard
        from omp_platform.tx.segments import SegmentJournal
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer

        server = OmpMcpServer(backend=PyFluentBackend(launcher=self.fail), allowed_roots=[self.project])
        server.call_tool('set_workflow_phase', dict(run_dir=str(store.run_dir), layer='solve'))
        with patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', return_value=host_matrix(dimension=2)):
            preview = server.call_tool('cfd_transaction', dict(run_dir=str(store.run_dir), dry_run=True,
                                                               patch=dict(solve_spec=True)))
        self.assertEqual(preview['status'], 'preview', preview)
        queue(store, preview['preview_sha256'])
        store.transition_solve_job('J', 'claim', worker='W')
        writer = CheckpointWriter(store.run_dir, include_ports=True)
        guard = SolveGuard(store, 'W', store.get_active_grant(), {}, '')
        journal = SegmentJournal(guard, writer, preview, 'J')
        final = final_files(store)
        receipt = store.run_dir / 'solve/final/reload-receipt.json'
        payload = json.loads(receipt.read_bytes())
        for batch in payload['stages'][0]['batches']:
            journal.begin({'iterate_stage': 0})
            batch['tx_id'] = journal.tx_id
            writer.iteration = batch['last']['iter']
            journal.commit(dict(stage=0, methods={}, stages=[], batches=[batch], last_iteration=writer.iteration))
        receipt.write_text(json.dumps(payload))
        journal.begin('save_verify', final=True)
        stage_solution(store, journal.tx_id)
        store.finalize_transaction(tx_id=journal.tx_id, status='committed', checkpoint_ref=journal.before,
                                   readback=final)
        store.transition_solve_job('J', 'completed', worker='W', detail=journal.tx_id)

    def test_cli_plot_and_reopen_keep_memory_separate_from_evidence(self):
        from omp_platform.viz import audit_figure_manifest, study

        self.solve_point(self.low)
        transactions = self.low.list_transactions()
        original = study.render

        def annotate(*args, **kwargs):
            figures = original(*args, **kwargs)
            self.low.record_memory_decisions([dict(stage='solve', card_id='advisory', decision='considered')])
            return figures

        with patch.object(study, 'render', annotate):
            code, result = cli('study', 'report', self.control.run_dir, '--plot')
        self.assertEqual(code, 0, result)
        self.assertEqual(result['assessment']['executed_points'], ['low'])
        self.assertEqual(result['assessment']['numerically_accepted_points'], ['low'],
                         result['points']['low']['assessment']['numerical'])
        self.assertEqual(result['assessment']['evidence_complete_points'], ['low'])
        self.assertEqual(result['assessment']['comparison_eligible_points'], ['low'])
        self.assertIsNone(result['assessment']['research_goal_met'])
        self.assertEqual(result['assessment']['signed_points'], [])
        self.assertFalse(result['physical_qualified'])
        self.assertTrue(result['figures'])
        manifest = self.control.run_dir / 'result/figures/figure_manifest.json'
        self.assertEqual(audit_figure_manifest(manifest)['verdict'], 'EVIDENCE-COMPLETE')
        summary = self.control.run_dir / 'result/metrics/study.json'
        pinned = summary.read_bytes()
        self.assertNotIn('assessment', json.loads(pinned)['points']['low'])
        self.assertNotIn('usage', json.loads(pinned))
        self.assertEqual(result['usage']['members'], 2)
        self.assertEqual(result['usage']['state'], 'unproven')
        self.assertIsNone(result['usage']['active_wall_seconds'])
        self.assertIsNone(result['usage']['core_seconds'])
        publish = study.publish

        def wrong_source(store, figure, recipe, **kwargs):
            recipe['sources']['low']['run_id'] = self.high.run_dir.name
            return publish(store, figure, recipe, **kwargs)

        previous = self.control.get_kv('artifact_group:study')
        with patch.object(study, 'publish', wrong_source):
            code, invalid = cli('study', 'report', self.control.run_dir, '--plot')
        self.assertNotEqual(code, 0)
        self.assertFalse(invalid['command_outcome']['met'])
        self.assertEqual(self.control.get_kv('artifact_group:study'), previous)
        self.assertEqual(audit_figure_manifest(manifest)['verdict'], 'EVIDENCE-COMPLETE')
        (self.low.run_dir / 'solve/final/final.dat.h5').unlink()
        code, fresh = cli('study', 'report', self.control.run_dir)
        self.assertEqual(code, 0, fresh)
        self.assertEqual(fresh['assessment']['executed_points'], ['low'])
        self.assertEqual(fresh['assessment']['comparison_eligible_points'], [])
        self.assertIn('low', fresh['assessment']['incomplete_evidence_points'])
        self.assertIn('terminal_solution', fresh['points']['low']['assessment']['evidence']['missing'])
        self.assertEqual(summary.read_bytes(), pinned)
        self.assertEqual(self.low.list_transactions(), transactions)

    def test_installation_race_rolls_back_all_study_outputs(self):
        from omp_platform.store._publication import disk

        report(self.control, self.definition, plot=True)
        previous = self.control.get_kv('artifact_group:study')
        solve_in(self.low, profile=PROFILE, converged=False)
        install = disk.install

        def change_source(*args, **kwargs):
            result = install(*args, **kwargs)
            (self.low.run_dir / 'solve/final/final.dat.h5').write_bytes(b'replaced')
            return result

        with patch.object(disk, 'install', change_source):
            with self.assertRaisesRegex(ValueError, 'study_basis_changed'):
                report(self.control, self.definition, plot=True)
        self.assertEqual(self.control.get_kv('artifact_group:study'), previous)
        for record in previous['files']:
            self.assertEqual(sha256_file(self.control.run_dir / record['rel_path']), record['sha256'])
