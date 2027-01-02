"""Offline publication boundaries; the planar values are test data, not solver evidence."""
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import h5py
import numpy as np
from PIL import Image

from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.viz import audit_figure_manifest, execute_render_worker, render_figure_contract
from tests._assessment_run import final_files, solve

_POINTS = [[0., 0.], [1., 0.], [2., 0.], [2., .1], [1., .1], [0., .1]]


def planar_run(root):
    """Add the two cells from test_publication to the CFF fixture before Saga finalization."""
    def fields(store, **kwargs):
        result = final_files(store, **kwargs)
        folder = store.run_dir / 'solve/final'
        case, data = folder / 'final.cas.h5', folder / 'final.dat.h5'
        with h5py.File(case, 'r+') as f:
            mesh = f['meshes/1']
            mesh.attrs.update(dimension=2, faceCount=7, nodeCount=6, cellCount=2)
            mesh['nodes/coords/1'] = _POINTS
            mesh['cells/zoneTopology/minId'] = [1]
            mesh['cells/zoneTopology/maxId'] = [2]
            del mesh['faces/zoneTopology']
            topo = mesh.create_group('faces/zoneTopology')
            topo['name'] = [b'cold-inlet;outlet;wall;interior']
            topo['minId'], topo['maxId'], topo['c1'] = [1, 2, 3, 7], [1, 2, 6, 7], [0, 0, 0, 1]
            nodes = mesh.create_group('faces/nodes/1')
            nodes.attrs.update(minId=1, maxId=7)
            nodes['nnodes'] = [2]*7
            nodes['nodes'] = [6, 1, 3, 4, 1, 2, 2, 3, 4, 5, 5, 6, 2, 5]
            mesh.create_dataset('faces/c0/1', data=[1, 2, 1, 2, 2, 1, 1]).attrs.update(minId=1, maxId=7)
            mesh.create_dataset('faces/c1/1', data=[2]).attrs.update(minId=7, maxId=7)
        with h5py.File(data, 'r+') as f:
            for name, values in dict(U=[1., 3.], V=[0., 0.], DENSITY=[1., 1.]).items():
                f['results/1/phase-1/cells/SV_' + name + '/1'] = values
        path = folder / 'reload-receipt.json'
        receipt = json.loads(path.read_bytes())
        receipt.update(pair=dict(dimension=2, cell_count=2), cas_sha256=sha256_file(case), dat_sha256=sha256_file(data))
        path.write_text(json.dumps(receipt), encoding='utf-8')
        return result

    with patch('tests._assessment_run.final_files', side_effect=fields):
        return solve(root, figures=True)


def render(store, figure_id='contour_2d'):
    """Use test_publication's two cells: _assessment_run supplies fluxes but no grid."""
    from omp_platform.viz import solve_figures

    receipt = json.loads((store.run_dir / 'solve/final/reload-receipt.json').read_bytes())
    if 'pair' in receipt:
        return solve_figures.render_solution(store, figure_id, 'contour_2d', 'sci-single-col', font_en='DejaVu Sans')
    points = np.array(_POINTS)
    grid = SimpleNamespace(points=points, irregular_faces=[[0, 1, 4, 5], [1, 2, 3, 4]],
                           cell_data={'speed': np.array([1., 3.])})
    verify = solve_figures.verified_solution

    def with_geometry(*args, **kwargs):
        receipt, source = verify(*args, **kwargs)
        return dict(receipt, pair=dict(dimension=2)), source

    with (patch.object(solve_figures, 'cell_grid', return_value=grid),
          patch.object(solve_figures, 'verified_solution', side_effect=with_geometry)):
        return solve_figures.render_solution(store, figure_id, 'contour_2d', 'sci-single-col', font_en='DejaVu Sans')


class FigurePublication(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))

    def test_pub30_matching_hashes_do_not_bind_another_figures_recipe(self):
        path = self.root / 'figure_manifest.json'
        recipe = self.root / 'first.recipe.json'
        recipe.write_text(json.dumps(dict(figure_id='second', template='contour_2d')))
        entry = dict(figure_id='first', template='contour_2d', recipe_rel_path=recipe.name,
                     recipe_sha256=sha256_file(recipe))
        path.write_text(json.dumps(dict(schema_version=1, figures=[entry])))
        self.assertEqual(audit_figure_manifest(path)['verdict'], 'FAIL')

    def test_pub30_swapped_or_missing_member_fails_even_with_rehashed_manifest(self):
        for key in ('first', 'other'):
            render_figure_contract(self.root, figure_id=key)
            result = execute_render_worker(self.root, figure_id=key,
                                           render_callable=lambda _, path: Image.linear_gradient('L').save(path))
        path = Path(result['manifest_path'])
        manifest = json.loads(path.read_bytes())
        first, other = manifest['figures']
        for key in ('image', 'recipe'):
            for missing in (False, True):
                with self.subTest(key=key, missing=missing):
                    forged = dict(first)
                    for suffix in ('_rel_path', '_sha256'):
                        if missing:
                            del forged[key + suffix]
                        else:
                            forged[key + suffix] = other[key + suffix]
                    path.write_text(json.dumps(dict(manifest, figures=[forged, other])))
                    self.assertEqual(audit_figure_manifest(path)['verdict'], 'FAIL')

    def test_pub31_malformed_staged_manifest_cannot_displace_a_valid_group(self):
        from omp_platform.security import atomic_write_text

        store = RunStore(self.root / 'storage')
        store.init_run(decision='offline publication')
        first = render_figure_contract(store.run_dir, figure_id='old')
        previous = Path(first['manifest_path']).read_bytes()

        def damaged(path, text):
            return atomic_write_text(path, '{}' if path.name == 'figure_manifest.json' else text)

        with patch('omp_platform.viz.publication.atomic_write_text', side_effect=damaged):
            with self.assertRaises(RunStoreError):
                render_figure_contract(store.run_dir, figure_id='next')
        self.assertEqual(Path(first['manifest_path']).read_bytes(), previous)
        self.assertFalse((store.run_dir / 'result/figures/next.recipe.json').exists())

    def test_pub31_worker_qc_failure_preserves_previous_bytes_and_receipt(self):
        store = RunStore(self.root / 'offline')
        store.init_run(decision='diagnostic render')
        render_figure_contract(store.run_dir, figure_id='view')

        def gradient(_, target):
            Image.linear_gradient('L').save(target)

        def blank(_, target):
            Image.new('RGB', (80, 80), 'white').save(target)

        first = execute_render_worker(store.run_dir, figure_id='view', render_callable=gradient)
        artifacts = store.list_artifacts()
        bad = execute_render_worker(store.run_dir, figure_id='view', render_callable=blank)
        self.assertEqual(bad['status'], 'qc_failed')
        self.assertEqual(sha256_file(Path(first['image_path'])), first['image_sha256'])
        self.assertEqual(audit_figure_manifest(first['manifest_path'])['verdict'], 'EVIDENCE-COMPLETE')
        self.assertEqual(store.list_artifacts(), artifacts)

    def test_pub30_study_report_rejects_caller_modified_definition(self):
        from omp_platform.studies.study import load
        from omp_platform.studies.study_report import report
        from tests._demo_fixtures import prepare_synthetic_project
        from tests.test_task_lineage import study_points

        control, *_ = study_points(prepare_synthetic_project(self.root, '04-species-transport'))
        definition = load(control)
        definition['plan']['points'][0]['values']['load'] = .2
        with self.assertRaisesRegex(ValueError, 'definition'):
            report(control, definition, plot=True)
        self.assertFalse((control.run_dir / 'result/metrics/study.json').exists())

    def test_pub31_study_point_changes_during_export_preserve_published_summary(self):
        from omp_platform.studies.study import load
        from omp_platform.studies.study_report import report
        from omp_platform.viz import study
        from tests._assessment_run import queue
        from tests._demo_fixtures import prepare_synthetic_project
        from tests.test_task_lineage import study_points

        control, low, _ = study_points(prepare_synthetic_project(self.root, '04-species-transport'))
        definition = load(control)
        result = report(control, definition, plot=True)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['figures'], [])
        group = control.get_kv('artifact_group:study')
        self.assertEqual({f['role'] for f in group['files']}, {'study_report', 'figure_manifest'})
        export = study.render

        def start_point(*args, **kwargs):
            figures = export(*args, **kwargs)
            queue(low)
            return figures

        with patch.object(study, 'render', side_effect=start_point):
            with self.assertRaisesRegex(ValueError, 'study_basis_changed'):
                report(control, definition, plot=True)
        self.assertEqual(control.get_kv('artifact_group:study'), group)
        for artifact in group['files']:
            self.assertEqual(sha256_file(control.run_dir / artifact['rel_path']), artifact['sha256'])

    def test_pub31_revoked_subprocess_cannot_publish_after_return(self):
        store = RunStore(self.root / 'worker')
        store.init_run(decision='diagnostic subprocess')
        render_figure_contract(store.run_dir, figure_id='view', backend='paraview', pvpython=sys.executable)
        first = execute_render_worker(store.run_dir, figure_id='view',
                                      render_callable=lambda _, path: Image.linear_gradient('L').save(path))
        previous = store.get_kv('artifact_group:figures')
        case = store.run_dir / 'work/input.cas.h5'
        case.parent.mkdir(parents=True, exist_ok=True)
        case.write_bytes(b'diagnostic input')

        def slow_backend(**args):
            target = Path(args['payload']['output_png'])
            self.assertNotEqual(target, Path(first['image_path']))
            store.revoke_active_grant()
            Image.radial_gradient('L').save(target)
            return SimpleNamespace(job_id='offline', status='completed', returncode=0, elapsed_s=1.)

        with patch('omp_platform.jobs.BatchSubprocessRunner.run_batch', side_effect=slow_backend):
            with self.assertRaises(RunStoreError):
                execute_render_worker(store.run_dir, figure_id='view', case_path=case, pvpython=sys.executable)
        self.assertEqual(store.get_kv('artifact_group:figures'), previous)
        self.assertEqual(sha256_file(Path(first['image_path'])), first['image_sha256'])

    def test_pub31_same_id_late_producer_cannot_replace_the_winner(self):
        store = RunStore(self.root / 'competing')
        store.init_run(decision='diagnostic render')
        render_figure_contract(store.run_dir, figure_id='view')
        winner = {}

        def late(_, target):
            Image.radial_gradient('L').save(target)
            winner.update(execute_render_worker(store.run_dir, figure_id='view',
                          render_callable=lambda _, path: Image.linear_gradient('L').save(path)))

        with self.assertRaisesRegex(ValueError, 'basis_changed'):
            execute_render_worker(store.run_dir, figure_id='view', render_callable=late)
        self.assertEqual(sha256_file(Path(winner['image_path'])), winner['image_sha256'])
        self.assertEqual(audit_figure_manifest(winner['manifest_path'])['verdict'], 'EVIDENCE-COMPLETE')

    def test_pub31_mcp_does_not_publish_when_source_changes_during_print(self):
        from omp_platform.viz.publication import inspect_print
        from pyfluent_mcp_compat.server import OmpMcpServer

        store = planar_run(self.root)
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        args = dict(run_dir=str(store.run_dir))
        server.call_tool('set_workflow_phase', dict(args, layer='deliver'))

        def changed(*args):
            result = inspect_print(*args)
            with (store.run_dir / 'solve/final/final.dat.h5').open('ab') as stream:
                stream.write(b'changed')
            return result

        with patch('omp_platform.viz.publication.inspect_print', side_effect=changed):
            result = server.call_tool('figure_render', dict(args, figure_id='view', preset='sci-single-col'))
        self.assertIn('basis_changed', str(result))
        self.assertEqual(result['error_code'], 'basis_changed')
        self.assertIn('Do not resubmit', result['next_step'])
        self.assertIsNone(store.get_kv('artifact_group:figures'))
        self.assertFalse((store.run_dir / 'result/figures/figure_manifest.json').exists())
        self.assertEqual(store.get_kv('solve_job')['state'], 'completed')

    def test_pub30_retained_members_belong_to_current_group_and_manifest(self):
        from omp_platform.post.assessment import assess_run
        store = planar_run(self.root)
        first = render(store)
        second = render(store, 'alternate')
        self.assertEqual(assess_run(store, depth='full', scope='solve')['delivery']['verified_figures'],
                         ['contour_2d', 'alternate'])
        path = Path(second['manifest_path'])
        manifest = json.loads(path.read_bytes())
        manifest['figures'].pop(0)
        path.write_text(json.dumps(manifest))
        self.assertTrue(Path(first['image_path']).is_file())
        self.assertEqual(audit_figure_manifest(path)['verdict'], 'FAIL')
        self.assertEqual(assess_run(store, depth='full', scope='solve')['delivery']['verified_figures'], [])

    def test_pub31_sql_rejection_restores_all_previous_controlled_files(self):
        from omp_platform.post.assessment import assess_run
        from omp_platform.viz.solve_figures import render_solution

        store = planar_run(self.root)
        first = render(store)
        previous = store.get_kv('artifact_group:figures')
        before = {a['rel_path']: a['sha256'] for a in previous['files']}
        with store._connect(write=True) as conn:
            conn.execute("CREATE TRIGGER block_manifest BEFORE INSERT ON artifacts "
                         "WHEN NEW.role='figure_manifest' BEGIN SELECT RAISE(ABORT, 'refuse_manifest'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'refuse_manifest'):
            render_solution(store, 'contour_2d', 'contour_2d', 'sci-double-col', width_mm=90)
        self.assertEqual({rel: sha256_file(store.run_dir / rel) for rel in before}, before)
        self.assertFalse(Path(first['image_path']).with_suffix('.svg').exists())
        self.assertEqual(store.get_kv('artifact_group:figures'), previous)
        self.assertEqual(assess_run(store, depth='full', scope='solve')['delivery']['verified_figures'], ['contour_2d'])

    def test_pub30_caller_recipe_cannot_overwrite_a_verified_publication(self):
        store = solve(self.root, figures=True)
        first = render(store)
        recipe = Path(first['recipe_path'])
        old = recipe.read_bytes()
        with self.assertRaises(ValueError):
            render_figure_contract(store.run_dir, figure_id='contour_2d')
        with self.assertRaises(ValueError):
            execute_render_worker(store.run_dir, figure_id='contour_2d', image_path=first['image_path'])
        self.assertEqual(recipe.read_bytes(), old)
        self.assertEqual(audit_figure_manifest(first['manifest_path'])['verdict'], 'EVIDENCE-COMPLETE')
