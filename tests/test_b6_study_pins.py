"""Frozen Study membership, real project snapshots and SQLite, no solver."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, RunStoreError
from omp_platform.studies.adaptive import selection
from omp_platform.studies.study import (
    create, digest, load, materialize, prepare, require_point, validate_binding, validate_member, warm_source,
)
from tests._assessment_run import freeze


class StudyPins(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = freeze(self.root).run_dir.parent.parent
        self.plan = dict(name='study', schema_version=1, max_core_seconds=100000,
                         variables={'speed': dict(role='inlet', field='velocity_m_s', minimum=.1, maximum=1.)},
                         objectives={'flow': dict(metric='mass_flow', role='outlet', weighting='mass',
                                                  iteration_abs_tol=.01, gci_limit_pct=1.)},
                         points=[dict(name='slow', scale=1., values={'speed': .2}),
                                 dict(name='fast', scale=1., values={'speed': .8})])

    def test_unplanned_run_never_registered(self):
        control = RunStore(create(self.project, self.plan)['control'])
        original = load(control)['points']['slow']
        with self.assertRaises((ValueError, RunStoreError)):
            materialize(control, dict(original, run_id='extra'))
        self.assertFalse((control.run_dir.parent / 'extra').exists())

    def test_map_order_is_not_plan_order_and_meta_cannot_rewrite_birth(self):
        control = RunStore(create(self.project, self.plan)['control'])
        frozen = load(control)
        with control._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=? WHERE key='study'", (json.dumps(frozen, sort_keys=True),))
        self.assertEqual(list(load(control)['points']), ['slow', 'fast'])
        frozen['plan']['points'].reverse()
        with control._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=? WHERE key='study'", (json.dumps(frozen),))
            db.execute('UPDATE run_meta SET decision=?', ('Study ' + digest(frozen),))
        with self.assertRaises((ValueError, RunStoreError)):
            load(control)

    def test_cold_member_requires_exact_request_and_registered_birth(self):
        control = RunStore(create(self.project, self.plan)['control'])
        point = load(control)['points']['slow']
        child = RunStore(control.run_dir.parent / point['run_id'])
        with self.assertRaises((ValueError, RunStoreError)):
            validate_binding(child, dict(point, case_sha256='a' * 64, data_sha256='b' * 64))
        with child._connect(write=True) as db:
            db.execute("UPDATE run_meta SET decision='Design replacement'")
        with self.assertRaises((ValueError, RunStoreError)):
            materialize(control, point)
        child.run_dir.rename(self.root / 'lost')
        with self.assertRaises((ValueError, RunStoreError)):
            load(control)
        self.assertFalse(child.run_dir.exists())

    def test_pending_child_read_cannot_publish_but_explicit_create_can_resume(self):
        from omp_platform.project.manager import publish_member

        def stop_after_rename(store, lineage):
            if lineage['relationship'] == 'design_point':
                raise OSError('interrupted publication')
            publish_member(store, lineage)

        with patch('omp_platform.project.manager.publish_member', side_effect=stop_after_rename):
            with self.assertRaisesRegex(OSError, 'interrupted publication'):
                create(self.project, self.plan)
        control = RunStore(self.project / 'runs/study')
        point = load(control)['points']['slow']
        child = RunStore(control.run_dir.parent / point['run_id'])
        birth = child.get_kv('task_lineage')
        with self.assertRaises((ValueError, RunStoreError)):
            validate_binding(child, point)
        with self.assertRaisesRegex(RunStoreError, 'unpublished'):
            child.task_identity()
        resumed = create(self.project, self.plan)
        self.assertEqual(resumed['points']['slow'], child.run_dir.name)
        self.assertEqual(child.task_identity(), birth)
        self.assertEqual(validate_binding(child, point)[0].run_dir, control.run_dir)

    def test_birth_digest_alone_cannot_authorize_an_inconsistent_roster(self):
        for name, change in [('missing', lambda points: points.pop('slow')),
                             ('duplicate', lambda points: points.update(fast=points['slow'])),
                             ('budget', lambda points: points['slow'].update(reserved_core_seconds=1)),
                             ('role', lambda points: points['slow']['changes'].clear())]:
            with self.subTest(name=name):
                definition = prepare(self.project, dict(self.plan, name=name))
                change(definition['points'])
                run = init_project_run(self.project, decision='Study ' + digest(definition), run_id=name,
                                       relationship='study', study_definition=definition,
                                       study_core_seconds=self.plan['max_core_seconds'])
                with self.assertRaises((ValueError, RunStoreError)):
                    load(RunStore(run['run_dir']))

    def test_warm_parent_is_a_specific_member_not_interchangeable_data(self):
        from tests.test_pub_checkpoints import segmented

        self.plan['points'][1]['warm_from'] = 'slow'
        control = RunStore(create(self.project, self.plan)['control'])
        points = load(control)['points']
        child = RunStore(control.run_dir.parent / points['fast']['run_id'])
        with self.assertRaises((ValueError, RunStoreError)):
            validate_member(control, points['fast'], child)
        self.assertFalse(child.run_dir.exists())
        parent = materialize(control, points['slow'])
        segmented(self.root, store=parent, restartable=True)
        materialize(control, points['fast'])
        spec = validate_member(control, points['fast'], child)
        self.assertEqual(warm_source(child, spec)[0], parent.run_dir / 'solve/final/final.cas.h5')
        with child._connect(write=True) as db:
            db.execute("UPDATE run_meta SET parent_run_id='trial'")
        with self.assertRaises((ValueError, RunStoreError)):
            warm_source(child, spec)

    def test_registered_data_does_not_authorize_a_different_case(self):
        from omp_platform.studies.study import warm_parent
        from tests.test_pub_checkpoints import segmented

        self.plan['points'][1]['warm_from'] = 'slow'
        control = RunStore(create(self.project, self.plan)['control'])
        points = load(control)['points']
        parent = materialize(control, points['slow'])
        segmented(self.root, store=parent, restartable=True)
        pair, _ = warm_parent(parent)
        point = points['fast']
        forged = dict(point, case_sha256='0' * 64, data_sha256=pair['dat_sha256'])
        run = init_project_run(self.project, decision='Design ' + point['key'], run_id=point['run_id'],
                               from_parent=parent.run_dir.name, parent_checkpoint_rel='solve/final/final.dat.h5',
                               parent_checkpoint_sha256=pair['dat_sha256'], study_point=forged)
        with self.assertRaises(ValueError):
            validate_member(control, point, RunStore(run['run_dir']))

    def test_pre_lineage_study_replays_without_acquiring_execution_identity(self):
        from omp_platform.tx import freeze_spec_snapshot

        definition = prepare(self.project, self.plan)
        point = definition['points']['slow']

        def historical(name, decision, bound=None):
            store = RunStore(self.project / 'runs' / name)
            snap = freeze_spec_snapshot(self.project / 'project.json', store.run_dir,
                                        input_manifest_sha256=point['manifest'], study_point=bound)
            store.init_run(decision=decision, spec_sha256=snap['spec_sha256'],
                           snapshot_file_sha256=snap['snapshot_file_sha256'])
            return store

        control = historical('study', 'Study ' + digest(definition))
        control.bind_study(definition)
        child = historical(point['run_id'], 'Design ' + point['key'], point)
        self.assertEqual(validate_binding(child, point)[1], definition)
        self.assertEqual(validate_member(control, point, child)['study_point'], point)
        with self.assertRaises(ValueError):
            require_point(child, point, 'solve')
        with self.assertRaises(ValueError):
            materialize(control, definition['points']['fast'])
        self.assertIsNone(child.task_identity())
        self.assertFalse((control.run_dir.parent / definition['points']['fast']['run_id']).exists())

    def test_identical_design_in_another_project_is_not_a_member(self):
        control = RunStore(create(self.project, self.plan)['control'])
        point = load(control)['points']['slow']
        second = freeze(self.root / 'other').run_dir.parent.parent
        other = RunStore(create(second, self.plan)['control'])
        candidate = RunStore(other.run_dir.parent / load(other)['points']['slow']['run_id'])
        with self.assertRaises((ValueError, RunStoreError)):
            validate_member(control, point, candidate)

    def test_revision_names_the_frozen_cold_source_and_its_pair(self):
        from omp_platform.studies.revisions import verify_revision
        from omp_platform.studies.study import warm_parent
        from tests.test_pub_checkpoints import segmented

        control = RunStore(create(self.project, self.plan)['control'])
        definition = load(control)
        points = definition['points']
        parent = materialize(control, points['slow'])
        segmented(self.root, store=parent, restartable=True)
        pair, original = warm_parent(parent)
        # Frozen feedback request with the actual registered pair. No solver or grid qualification claim.
        options = dict(name='continued', iterations=30, seconds=60)
        info = dict(control='study', definition_sha256=digest(definition), kind='feedback')
        revision = dict(info, source='slow', iterations=30, seconds=60, tolerances={'flow': .01},
                        parent_iteration=pair['stages'][-1]['last']['iter'])
        request = dict(self.plan['points'][0])
        plan = dict(definition['plan'], name='continued', points=[request],
                    max_core_seconds=100000 - sum(p['reserved_core_seconds'] for p in points.values()))
        payload = {k: v for k, v in points['slow'].items() if k not in ('key', 'run_id')}
        payload.update(control='continued', revision=revision, reserved_core_seconds=60, parent_id=parent.run_dir.name)
        key = digest([payload, pair['cas_sha256'], pair['dat_sha256'], options])
        point = dict(payload, key=key, run_id='continued-slow-' + key[:12])
        derived = dict(plan=plan, points={'slow': point}, revision=dict(info, options=options))
        control.reserve_feedback(digest(derived))
        run = init_project_run(self.project, decision='Study ' + digest(derived), run_id='continued',
                               task_parent=control.run_dir, relationship='study_revision', study_definition=derived)
        owner = RunStore(run['run_dir'])
        child = materialize(owner, point)
        spec = validate_member(owner, point, child)
        self.assertEqual(spec['execution']['stages'][-1]['iterations'], 30)
        self.assertEqual(warm_source(child, spec)[0], parent.run_dir / 'solve/final/final.cas.h5')
        self.assertEqual(child.get_run_meta()['parent_run_id'], parent.run_dir.name)
        with self.assertRaises(ValueError):
            verify_revision(parent, original, spec, dict(revision, source='fast'))
        control.run_dir.rename(self.root / 'missing')
        with self.assertRaises((RunStoreError, ValueError)):
            load(owner)

    def grid(self):
        from tests.test_step_routing import source_case

        project = Path(init_project(self.root, 'grid')['project_dir'])
        step = self.root / 'duct.step'
        step.write_text('ISO-10303-21;\\n#1=SI_UNIT(.MILLI.,.METRE.);\\nEND-ISO-10303-21;\\n')
        entry = register_input_file(project, step, category='geometry')
        (project / 'project.json').write_text(json.dumps(source_case({k: entry[k] for k in ('rel_path', 'sha256')})))
        design = dict(self.plan, variables={}, adaptive_mesh=True, first_height_limit_m=.001,
                      objectives=dict(flow=dict(self.plan['objectives']['flow'], role='outflow')),
                      points=[dict(name=name, scale=scale, values={})
                              for name, scale in [('mid', .6), ('base', 1.), ('fine', .4)]])
        return RunStore(create(project, design)['control'])

    def test_adaptive_replay_rejects_reordered_plan_and_unverified_mesh_rejection(self):
        control = self.grid()
        frozen = load(control)
        self.assertEqual(selection(control, frozen)['next'], 'base')
        changed = load(control)
        changed['plan']['points'].reverse()
        with self.subTest('reordered'), self.assertRaises(ValueError):
            selection(control, changed)
        base = RunStore(control.run_dir.parent / frozen['points']['base']['run_id'])
        tx, _ = base.begin_transaction(layer='mesh', idempotency_key='probe', preview_sha256='M',
                                       request={'patch': {'build_mesh': True}})
        base.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back',
                                  error=dict(stage='mesh', detail='insufficient_available_memory'))
        with self.subTest('unverified'), self.assertRaises(ValueError):
            selection(control, frozen)

    def test_adaptive_final_binding_can_recheck_its_own_pending_solve_only(self):
        from omp_platform.tx.binding import prepare_execution
        from omp_platform.tx.segments import transaction_request
        from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer
        from tests._host_receipts import host_matrix

        control = self.grid()
        frozen = load(control)
        for i, name in enumerate(('base', 'mid', 'fine')):
            point = frozen['points'][name]
            child = RunStore(control.run_dir.parent / point['run_id'])
            grant = child.get_active_grant()
            mesh = _historical_grid(child, 16 * 4**i)
        self.assertEqual(selection(control, frozen)['selected'], ['base', 'mid', 'fine'])
        backend = PyFluentBackend(launcher=self.fail)
        bound = prepare_execution(child, layer='solve', patch={'solve_spec': True},
                                  backend=backend, probe=host_matrix, session=lambda: None)
        server = OmpMcpServer(backend=backend, allowed_roots=[self.root])
        args = dict(run_dir=str(child.run_dir))
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        with patch('pyfluent_mcp_compat.handlers_solve.capability_matrix', side_effect=host_matrix):
            preview = server.call_tool('cfd_transaction', dict(args, patch={'solve_spec': True}, dry_run=True))
        self.assertEqual(preview['status'], 'preview', preview)
        child.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256=preview['preview_sha256'])
        child.transition_solve_job('J', 'claim', worker='W')
        child.begin_transaction(layer='solve', idempotency_key='J', worker='W', request=transaction_request(preview),
                                preview_sha256=preview['preview_sha256'])
        # Saga verifies the same binding *before* changing its final segment from pending to committed.
        bound.verify()
        with self.assertRaises((RunStoreError, ValueError)):
            require_point(RunStore(control.run_dir.parent / frozen['points']['base']['run_id']),
                          frozen['points']['base'], 'solve')
        mesh.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            bound.verify()


def _historical_grid(store, count):
    """Registered pre-publication mesh handoff; readers still require native ranges and check."""
    from omp_platform.meshing.quality import native_mesh_check
    from omp_platform.store import sha256_file

    spec = store.verify_spec_snapshot_integrity()['spec']
    tx, _ = store.begin_transaction(layer='mesh', idempotency_key='mesh', preview_sha256='M',
                                    request={'patch': {'build_mesh': True}})
    method = spec['mesh_intent']['recipe']['method']
    folder = store.run_dir / 'setup/mesh' / method / tx['tx_id']
    folder.mkdir(parents=True)
    volume = folder / 'volume.cas.h5'
    volume.write_bytes(f'mesh:{count}'.encode())
    check, report, ranges = (folder / name for name in ('native-check.trn', 'native-quality.trn', 'ranges.json'))
    check.write_text('minimum volume (m3): 1e-4\nminimum face area (m2): 1e-3\n Checking mesh.......\nDone.\n')
    report.write_text('Minimum Orthogonal Quality = 0.5\nMaximum Aspect Ratio = 2')
    ranges.write_text('{"orthogonal-quality":[0.5,1],"aspect-ratio":[1,2],"cell-equiangle-skew":[0,0.4]}')
    zones = {b['zone']: b['kind'] for b in spec['expanded_boundaries'].values()}
    areas = dict.fromkeys(zones, 1.)
    quality = dict(volume_m3=.04, cell_types=[7], native_report_sha256=sha256_file(report),
                   native_ranges_sha256=sha256_file(ranges), native_check_sha256=sha256_file(check),
                   metrics=dict(min_cell_volume=.0001, min_orthogonal_quality=.5, max_skewness=.4, max_aspect_ratio=2))
    receipt = dict(tx_id=tx['tx_id'], method=method, mesh_rel_path=volume.relative_to(store.run_dir).as_posix(),
                   input_sha256=spec['source']['sha256'], mesh_sha256=sha256_file(volume), cell_count=count,
                   boundary_areas=areas, native_check=native_mesh_check(check), quality=quality,
                   topology=dict(cell_zones=sorted(r['zone'] for r in spec['topology']['regions'].values()), boundary_zones=zones))
    store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=receipt, boundary_areas=areas)
    return volume
