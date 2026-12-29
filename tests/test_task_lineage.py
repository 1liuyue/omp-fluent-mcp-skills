"""Task lineage, study point factories, and stop propagation tests."""
import unittest

from omp_platform.store import RunStore, RunStoreError
from omp_platform.studies.study import create
from tests.test_task_admission import TaskProject


def study_points(project):
    plan = dict(name='study', schema_version=1, max_core_seconds=2400,
                variables={'load': dict(role='air_inlet', field='velocity_m_s', minimum=.1, maximum=1.)},
                objectives={'drop': dict(metric='pressure_drop', role='air_inlet', reference='outlet',
                                         weighting='area', iteration_abs_tol=.01, gci_limit_pct=1.)},
                points=[dict(name='low', scale=1., values={'load': .1}),
                        dict(name='high', scale=1., values={'load': .7})])
    result = create(project, plan)
    return [RunStore(result['control']), *(RunStore(project / 'runs' / result['points'][name])
                                          for name in ('low', 'high'))]


class Lineage(TaskProject, unittest.TestCase):
    def test_refreeze_preserves_task_lineage_and_protects_key(self):
        project = self.project()
        first = self.freeze(project)
        child = self.freeze(project, 'another-name')
        lineage = child.get_kv('task_lineage')
        self.assertIsNotNone(lineage)
        self.assertEqual(lineage['task_id'], first.task_identity()['task_id'])
        self.assertEqual(lineage['parent_run_id'], first.run_dir.name)
        self.assertEqual(lineage['relationship'], 'refreeze')
        self.assertEqual(RunStore(child.run_dir).task_identity(), lineage)
        with self.assertRaisesRegex(RunStoreError, 'protected'):
            child.set_kv('task_lineage', dict(lineage, task_id='other'))

    def test_stop_propagates_across_refrozen_lineage(self):
        project = self.project()
        first = self.freeze(project, 'first')
        second = self.freeze(project, 'second')
        first.revoke_active_grant(reason='stop_all', stop_scope='task')
        with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
            second.require_task_not_stopped(second.verify_spec_snapshot_integrity())

    def test_point_stop_is_isolated_while_study_stop_fences_all_points(self):
        control, low, high = study_points(self.project())
        low.revoke_active_grant(reason='hold_low', stop_scope='point')
        with self.assertRaisesRegex(RunStoreError, 'point_stopped'):
            low.require_task_not_stopped(low.verify_spec_snapshot_integrity())
        high.require_task_not_stopped(high.verify_spec_snapshot_integrity())
        control.revoke_active_grant(reason='hold_study', stop_scope='study')
        with self.assertRaisesRegex(RunStoreError, 'study_stopped'):
            high.require_task_not_stopped(high.verify_spec_snapshot_integrity())
