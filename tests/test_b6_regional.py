"""Cold regional branches and registered comparisons, with isolated Run ledgers."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import h5py

from omp_fluent_mcp.cli import main
from omp_platform.jobs.convergence import Convergence
from omp_platform.post.cff_pair import validate_pair
from omp_platform.post.study_validation import validate_registered
from omp_platform.post.trn_parser import stage_result
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.studies.regional_study import evaluate_study, study_from_plan
from omp_platform.tx import SagaExecutor
from omp_platform.tx.binding import prepare_execution
from omp_platform.tx.segments import transaction_request
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from tests._assessment_run import stage_solution
def solid_graph():
    from tests._demo_fixtures import planar_isothermal
    raw = planar_isothermal()
    raw["figures"] = []
    raw["materials"] = dict(metal=dict(kind="solid", properties=dict(conductivity=dict(kind="constant", value=22.))))
    raw["physics"]["thermal"]["enabled"] = True
    raw["physics"]["flow"]["solver"] = "none"
    raw["topology"] = dict(regions={r: dict(kind="solid", material="metal", zone=r+"-cells") for r in ("hot","base")},
        interfaces=dict(joint=dict(kind="thermal-contact", regions=["hot","base"], zones=["joint-a","joint-b"],
                                   conformal=True, contact_resistance_m2_k_w=.001)))
    raw["boundaries"] = {role: dict(kind="wall", region=region, zone=role, values=values)
                         for role,region,values in (("shell","hot",dict(heat_flux_w_m2=0.)),
                                                    ("sides","base",dict(heat_flux_w_m2=0.)),
                                                    ("sink","base",dict(temperature_k=300.)))}
    raw["sources"] = dict(heater=dict(kind="energy", region="hot", value=25000.))
    raw["observations"] = dict(peak=dict(target=dict(kind="region", role="hot"),
                                        field=dict(kind="standard", name="temperature"), reduction="max", monitor_tol=.001),
                               duty=dict(target=dict(kind="interface", role="joint"),
                                         field=dict(kind="standard", name="heat-transfer-rate"), reduction="integral",
                                         monitor_tol=.001))
    raw["acceptance"] = dict(relative_tolerances={"energy":.001,"interface-heat-balance":.001}, energy_reference_w=1.)
    raw["execution"]["stages"][0]["monitor"] = dict(window=2, batch_iterations=10, consecutive=2)
    return raw


def contact_control(root):
    project = Path(init_project(root, 'control')['project_dir'])
    raw = solid_graph()
    mesh = root / 'assembly.msh'
    mesh.write_bytes(b'isolated thermal-contact fixture')
    item = register_input_file(project, mesh, category='geometry')
    raw.update(project_slug=project.name, source=dict(kind='mesh', dimension=2, coord_unit='m',
               rel_path=item['rel_path'], sha256=item['sha256'],
               two_dim_space='planar', reference_depth_m=1., planar_depth=dict(value=1., unit='m')))
    (project / 'project.json').write_text(json.dumps(raw))
    plan = dict(name='thermal', parameters={'R': dict(group='interfaces', role='joint',
                field='contact_resistance_m2_k_w', minimum=0., maximum=.01)},
                points=[dict(name=name, values={'R': resistance}, metric_targets={'peak': [.01, 0.]})
                        for name, resistance in [('low', .001), ('high', .003)]])
    request = root / 'plan.json'
    request.write_text(json.dumps(plan))
    return project, request


def solve_contact(run, peak, cells=40, *, wrong_jump=False, legacy=False):
    """Commit independent CFF, monitor and solver outputs through the offline B5 preview and B4 writer."""
    store = RunStore(run)
    root = store.run_dir
    spec = store.verify_spec_snapshot_integrity()['spec']
    if legacy:
        # Historical bytes predate family registration and the versioned B5 preview.
        preview = {'patch': {'solve_spec': True}}
    else:
        backend = FakeFluentBackend()
        binding = prepare_execution(store, layer='solve', patch={'solve_spec': True}, backend=backend,
                                    probe=None, session=dict)
        preview = SagaExecutor(store, backend, binding=binding).dry_run(layer='solve', plan=binding.plan)
    grant = store.get_active_grant()
    request = {'patch': preview['patch']} if legacy else transaction_request(preview)
    tx, _ = store.begin_transaction(layer='solve', preview_sha256='legacy' if legacy else preview['preview_sha256'],
                                    grant_id=grant['grant_id'], idempotency_key='thermal-end', request=request)
    case, data, receipt = (root / 'solve/final' / name for name in
                           ('final.cas.h5', 'final.dat.h5', 'reload-receipt.json'))
    duty = spec['sources']['heater']['value'] * .00004
    jump = 1. if wrong_jump else duty * spec['topology']['interfaces']['joint']['contact_resistance_m2_k_w'] / .01
    with h5py.File(case, 'w') as cas, h5py.File(data, 'w') as dat:
        for key in ('Version', 'Origin', 'Solver'):
            cas['settings/' + key] = dat['settings/' + key] = [b'offline']
        dat['settings/Case File'] = [case.name.encode()]
        mesh = cas.create_group('meshes/1')
        mesh.attrs.update(cellCount=cells, faceCount=5, dimension=2)
        zones = mesh.create_group('cells/zoneTopology')
        zones['name'], zones['id'] = [b'hot-cells;base-cells'], [7, 9]
        zones['minId'], zones['maxId'] = [1, cells // 2 + 1], [cells // 2, cells]
        walls = mesh.create_group('faces/zoneTopology')
        walls['name'] = [b'joint-a;joint-b;shell;sides;sink']
        walls['id'], walls['zoneType'] = [11, 12, 13, 14, 15], [3] * 5
        walls['c0'], walls['c1'], walls['shadowZoneId'] = [7, 9, 7, 9, 9], [0] * 5, [12, 11, 0, 0, 0]
        walls['minId'] = walls['maxId'] = [1, 2, 3, 4, 5]
        nodes = mesh.create_group('faces/nodes/1')
        nodes['nnodes'], nodes['nodes'] = [2] * 5, [1, 2, 2, 1, 3, 4, 1, 3, 5, 6]
        nodes.attrs.update(minId=1, maxId=5)
        coords = [[0., .004], [.01, .004], [0., 0.], [.01, 0.], [0., .008], [.01, .008]]
        mesh.create_dataset('nodes/coords/1', data=coords).attrs.update(minId=1, maxId=6)
        phase = dat.create_group('results/1/phase-1')
        temps = phase.create_dataset('cells/SV_T/1', shape=(cells,), dtype='f8', fillvalue=300.)
        temps[:cells // 2] = peak
        for key, values in [('SV_T', [300. + jump, 300., peak, 300., 300.]),
                            ('SV_HEAT_FLUX', [-duty, duty, 0., 0., -duty])]:
            phase.create_dataset('faces/' + key + '/1', data=values).attrs.update(minId=1, maxId=5)
    fluxes = dict(regions={k: dict(volume_m3=.00004, min_k=v, volume_average_k=v, max_k=v)
                           for k, v in [('hot', peak), ('base', 300.)]},
                  boundaries={key: dict(heat_rate_w=value) for key, value in [('shell', 0.), ('sides', 0.), ('sink', -duty)]},
                  interfaces={'joint': {'a': -duty, 'b': duty}}, metrics={'peak': peak, 'duty': duty})
    tracker = Convergence.from_spec(spec, 0)
    stage = spec['execution']['stages'][0]
    size = stage['monitor']['batch_iterations']
    batches = []
    for completed in range(size, stage['iterations'] + 1, size):
        transcript = root / 'solve' / f'energy-{completed}.trn'
        transcript.write_text('iter energy time/iter\n' + ''.join(
            f'{completed - i} 1e-13 0:00:00 {i}\n' for i in reversed(range(size))))
        parsed = stage_result(transcript, size)
        decision = tracker.sample(parsed['last']['values'], fluxes, 0., iteration=completed)
        batches.append(dict(parsed, **decision, transcript=transcript.relative_to(root).as_posix(),
                            sha256=sha256_file(transcript), age_s=0., batch=len(batches) + 1, stage=0,
                            remaining=stage['iterations'] - completed, fluxes=fluxes))
        if decision['decision'] == 'converged':
            break
    else:
        raise AssertionError(decision)
    terminal = dict(batches=batches, completed=completed, initial_iteration=0, last=parsed['last'],
                    stop='converged', pathology=[])
    receipt.write_text(json.dumps(dict(schema_version=4, observations=fluxes['metrics'], pair=validate_pair(case, data, spec), methods={},
                                       finite_ok=True, reloaded=True, final_verified=True, setup_verified=True,
                                       cas_sha256=sha256_file(case), dat_sha256=sha256_file(data),
                                       stages=[terminal], fluxes=fluxes)))
    stage_solution(store, tx['tx_id'])
    store.finalize_transaction(tx_id=tx['tx_id'], status='committed',
                               readback=dict(source_sha256=spec['source']['sha256'], final_verified=True, stages_verified=1))


class RegionalMembership(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.control, self.plan = contact_control(self.root)
        created = study_from_plan(self.control, self.plan)
        self.rows = created['runs']
        self.static_actions = created['requires_actions']

    def test_similar_sibling_or_reordered_and_duplicate_runs_are_not_members(self):
        other = self.root / 'elsewhere'
        other.mkdir()
        replacement = study_from_plan(*contact_control(other))['runs'][1]
        low, high = self.rows
        for attempted in ([low, replacement], [high, low], [low, low], [low, dict(high, name='low')],
                          [low, dict(high, task_id='another')], [low, dict(high, plan_sha256='0' * 64)], []):
            with self.subTest(order=[item['name'] for item in attempted]), self.assertRaises(ValueError):
                evaluate_study(attempted)

    def test_contact_law_rejection_is_not_a_failed_operation_or_a_skipped_member(self):
        solve_contact(self.rows[0]['run_dir'], 302.)
        solve_contact(self.rows[1]['run_dir'], 303., wrong_jump=True)
        summary = evaluate_study(self.rows)
        self.assertEqual(summary['assessment']['executed_points'], ['low', 'high'])
        self.assertEqual(summary['assessment']['numerically_rejected_points'], ['high'])
        self.assertEqual(summary['assessment']['comparison_eligible_points'], ['low'])
        self.assertEqual(summary['pareto_minimizing_abs'], ['low'])
        self.assertFalse(summary['assessment']['signed_points'])
        self.assertIs(summary['group_met'], False)
        document = self.control / 'theory.json'
        document.write_text(json.dumps(dict(kind='validation', checks=[
            dict(run=row['run_dir'], metric='peak', unit='K', target=302., abs_tol=2., source_type='theory')
            for row in self.rows])))
        comparison = validate_registered(self.control, document, sha256=sha256_file(document))
        self.assertIs(comparison['group_met'], False)
        self.assertEqual(comparison['assessment']['numerically_rejected_points'], ['high'])
        self.assertIsNone(comparison['checks'][1]['simulated'])

    def test_verified_bytes_without_recorded_binding_cannot_establish_comparison(self):
        solve_contact(self.rows[0]['run_dir'], 302., legacy=True)
        row = evaluate_study(self.rows[:1])['runs'][0]
        self.assertEqual(row['assessment']['numerical']['state'], 'accepted')
        self.assertEqual(row['reason'], 'legacy_execution_binding_unverified')
        self.assertEqual(row['verdict'], 'UNKNOWN')
        self.assertFalse(row['comparison_eligible'])

    def test_experiment_claim_or_subset_does_not_raise_credibility(self):
        for row in self.rows:
            solve_contact(row['run_dir'], 302.)
        document = self.control / 'trial.json'
        checks = [dict(run=row['run_dir'], metric='peak', unit='K', target=302., abs_tol=.1,
                       source_type='experiment') for row in self.rows]
        document.write_text(json.dumps(dict(kind='validation', checks=checks)))
        comparison = validate_registered(self.control, document, sha256=sha256_file(document))
        self.assertLessEqual(comparison['credibility_level'], 2)
        self.assertEqual(comparison['verdict'], 'UNKNOWN')
        checks[0]['source_type'] = 'theory'
        document.write_text(json.dumps(dict(kind='validation', checks=checks[:1])))
        partial = validate_registered(self.control, document, sha256=sha256_file(document))
        self.assertEqual(partial['planned'], 2)
        self.assertEqual(partial['verdict'], 'UNKNOWN')
        self.assertTrue(partial['checks'][0]['ok'])
        self.assertIsNone(partial['group_met'])
        for altered in (dict(plan_sha256='0' * 64), dict(checks=[dict(checks[0], run_id='wrong')])):
            document.write_text(json.dumps(dict(kind='validation', checks=checks) | altered))
            with self.assertRaisesRegex(ValueError, 'mismatch|changed'):
                validate_registered(self.control, document, sha256=sha256_file(document))

    def test_resolution_cannot_publish_members_changed_during_preparation(self):
        request = json.loads(self.plan.read_bytes())
        request['name'] = 'replacement'
        replacement = self.root / 'replacement.json'
        replacement.write_text(json.dumps(request))
        original = RunStore.bind_study

        def lose_child(store, definition, **kwargs):
            original(store, definition, **kwargs)
            if definition['name'] == 'high':
                (store.run_dir / 'input/spec-snapshot.json').unlink()

        with patch.object(RunStore, 'bind_study', lose_child):
            with self.assertRaises((ValueError, RunStoreError)):
                study_from_plan(self.control, replacement)
        root = RunStore(self.root / 'replacement-low/runs/point-low')
        self.assertIsNone(root.get_kv('regional_study'))

    def test_legacy_plan_replays_only_what_is_known(self):
        run = init_project_run(self.control, decision='Regional study prior', run_id='prior')
        store = RunStore(run['run_dir'])
        legacy = dict(control=self.control.name, name='prior', values={'R': .002}, metric_targets={})
        store.bind_study(legacy, regional=True)
        solve_contact(run['run_dir'], 302., legacy=True)
        result = evaluate_study([run['run_dir']])
        self.assertEqual(result['runs'][0]['assessment']['numerical']['state'], 'accepted')
        self.assertIsNone(result['planned'])
        self.assertIsNone(result['group_met'])
        self.assertFalse(result['all_qualified'])
        self.assertEqual(store.get_kv('regional_study'), legacy)
        with self.assertRaisesRegex(ValueError, 'legacy_regional_study_read_only'):
            prepare_execution(store, layer='solve', patch={'solve_spec': True}, backend=FakeFluentBackend(),
                              probe=None, session=dict)

    def test_plan_is_required_for_new_regional_admission_preview_and_publication(self):
        from omp_platform.tx.admission import evaluate_admission
        from tests._host_receipts import host_matrix
        leader, branch = (RunStore(row['run_dir']) for row in self.rows)

        def bind():
            return prepare_execution(branch, layer='solve', patch={'solve_spec': True},
                                     backend=FakeFluentBackend(), probe=None, session=dict)

        def requirements():
            return evaluate_admission(branch, 'solve', matrix=lambda dim: host_matrix(dimension=dim))
        binding = bind()
        self.assertEqual(set(self.static_actions), {'solve', 'qualify'})
        self.assertEqual(set(requirements()['actions']), {'solve', 'qualify', 'deliver'})
        binding.verify()
        with leader._connect(write=True) as db:
            db.execute("DELETE FROM run_kv WHERE key='regional_study'")
        for step in (requirements, bind, binding.verify):
            with self.subTest(step=step), self.assertRaisesRegex((RunStoreError, ValueError), 'regional_plan_unpublished'):
                step()
        self.assertFalse(branch.list_transactions())
        self.assertFalse(branch.has_activated_grant())
        self.assertIsNone(branch.get_kv('solve_job'))


    def test_member_birth_and_plan_pins_do_not_accept_replacements(self):
        second = RunStore(self.rows[1]['run_dir'])
        for key in ('regional_study', 'task_lineage'):
            original = second.get_kv(key)
            modified = dict(original, name='low') if key == 'regional_study' else dict(original, point_id='elsewhere')
            with second._connect(write=True) as db:
                db.execute('UPDATE run_kv SET value_json=? WHERE key=?', (json.dumps(modified), key))
            with self.assertRaises((ValueError, RunStoreError)):
                evaluate_study(self.rows[:1])
            with second._connect(write=True) as db:
                db.execute('UPDATE run_kv SET value_json=? WHERE key=?', (json.dumps(original), key))

    def test_plan_or_member_changes_in_review_abort_the_read(self):
        from omp_platform.post.facts import RunFacts
        for row in self.rows:
            solve_contact(row['run_dir'], 302.)
        first = Path(self.rows[0]['run_dir']) / 'solve/final/final.dat.h5'
        original = RunFacts.file_digest

        def mutate_after_first_read(facts, path, compute):
            if facts.run_dir == Path(self.rows[1]['run_dir']) and first.exists():
                first.unlink()
            return original(facts, path, compute)

        with patch.object(RunFacts, 'file_digest', mutate_after_first_read):
            with self.assertRaisesRegex(ValueError, 'regional_member_changed'):
                evaluate_study(self.rows)
        self.plan.write_text(self.plan.read_text() + ' ')
        with self.assertRaisesRegex(ValueError, 'regional_control_changed'):
            evaluate_study(self.rows)

    def test_cli_rejects_wrong_control_and_returns_unsolved_denominator(self):
        def cli(project):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = main(['regional-study', 'evaluate', str(project), '--runs', self.rows[0]['run_dir']])
            self.assertEqual(code, 2)
            return json.loads(out.getvalue())

        other = self.root / 'other'
        other.mkdir()
        other_control, _ = contact_control(other)
        self.assertEqual(cli(other_control)['reason'], 'regional_control_mismatch')
        result = cli(self.control)
        self.assertEqual(result['assessment']['not_selected_points'], ['high'])
        self.assertFalse(result['command_outcome']['met'])

    def test_partial_selection_keeps_unselected_members_without_inventing_observations(self):
        result = evaluate_study(self.rows[:1])
        self.assertEqual([row['name'] for row in result['runs']], ['low', 'high'])
        self.assertEqual(result['runs'][1]['state'], 'not_selected')
        self.assertNotIn('observed', result['runs'][0]['checks']['peak'])
        self.assertFalse(result['all_qualified'])
        self.assertFalse(result['pareto_minimizing_abs'])


class RegisteredComparison(unittest.TestCase):
    def test_registered_single_run_and_loose_local_document_have_different_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            control, _ = contact_control(root)
            document = root / 'prediction.json'
            check = dict(run=str(control / 'runs/solo'), metric='peak', unit='K', target=302.,
                         abs_tol=.1, source_type='theory')
            document.write_text(json.dumps(dict(kind='validation', checks=[check])))
            item = register_input_file(control, document, category='reference')
            run = init_project_run(control, decision='independent', run_id='solo')
            solve_contact(run['run_dir'], 302.)
            result = validate_registered(control, control / item['rel_path'])
            self.assertEqual(result['verdict'], 'EVIDENCE-COMPLETE')
            self.assertIsNone(result['group_met'])
            local = validate_registered(None, document)
            self.assertEqual(local['verdict'], 'UNKNOWN')
            self.assertEqual(local['checks'][0]['simulated'], 302.)
            self.assertTrue(local['checks'][0]['ok'])
            document.write_text(json.dumps(dict(kind='validation', checks=[dict(check, target=300.)])))
            self.assertEqual(validate_registered(None, document)['verdict'], 'FAIL')
            nested = control / 'work' / document.name
            nested.write_bytes(document.read_bytes())
            with self.assertRaisesRegex(ValueError, 'escapes'):
                validate_registered(None, nested)

    def test_cli_replays_frozen_experiment_and_rechecks_reference_and_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            control, plan = contact_control(root)
            document = root / 'measurements.json'
            checks = [dict(run=str(root / ('thermal-' + point) / 'runs' / ('point-' + point)),
                           metric='peak', unit='K', target=target, abs_tol=.1, source_type='experiment')
                      for point, target in [('low', 302.), ('high', 303.)]]
            document.write_text(json.dumps(dict(kind='validation', checks=checks)))
            item = register_input_file(control, document, category='reference')
            reference = control / item['rel_path']
            runs = study_from_plan(control, plan)['runs']
            for run, peak in zip(runs, [302., 303.], strict=True):
                solve_contact(run['run_dir'], peak)

            def cli(expected):
                out = io.StringIO()
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    code = main(['validate-study', str(reference), '--project', str(control)])
                self.assertEqual(code, expected, out.getvalue())
                return json.loads(out.getvalue())

            result = cli(0)
            self.assertEqual(result['verdict'], 'EVIDENCE-COMPLETE')
            self.assertTrue(result['group_met'])
            self.assertEqual(result['credibility_level'], 3)
            self.assertEqual(result['document_sha256'], item['sha256'])
            self.assertEqual([check['simulated'] for check in result['checks']], [302., 303.])
            self.assertEqual([row['identity'] for row in result['members']], [row['identity'] for row in runs])
            (Path(runs[1]['run_dir']) / 'solve/final/final.dat.h5').unlink()
            reopened = cli(2)
            self.assertEqual(reopened['planned'], 2)
            self.assertIsNone(reopened['checks'][1]['simulated'])
            self.assertIsNone(reopened['group_met'])
            self.assertLess(reopened['credibility_level'], 3)
            reference.write_text(reference.read_text() + ' ')
            self.assertEqual(cli(2)['reason'], 'study_reference_changed')
