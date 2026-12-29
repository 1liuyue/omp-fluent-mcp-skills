"""Acceptance, capability evidence and transfer regressions on public data only."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import h5py

from omp_platform.convergence.criteria import convergence_plan, validate_step_residuals
from omp_platform.jobs.convergence import Convergence
from omp_platform.post.cff_pair import validate_pair
from omp_platform.post.solve_evidence import replay_steady_batch, verify_steady_reload
from omp_platform.post.trn_parser import stage_result
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.capabilities import capability_qualification_status, list_capabilities
from omp_platform.tx.entities import resolve_entity_group
from omp_platform.tx.measurements import MeasurementSpec
from omp_platform.tx.simulation_spec import binding_digest, normalize_project
from pyfluent_mcp_compat.operation_qualification import _keys, _regional_keys
from scripts.verify_release_gates import verify_existing_run
from scripts.verify_transfer import freeze, inspect_spec, run, score


def raw(number):
    path = next((Path(__file__).parents[1] / 'demo').glob(f'*/{number:02d}-*/legacy_spec.json'))
    return json.loads(path.read_bytes())


def matrix(folder):
    """Public development controls. No answer key or identifying metadata in input rows."""
    items, labels = [], {}
    for group, number in enumerate((1, 2, 9)):
        for variant in range(4):
            item = raw(number)
            uid = f'g{group}v{variant}'
            if variant == 0:
                item['boundaries'] = dict(reversed(item['boundaries'].items()))
            elif variant == 1:
                for i, bc in enumerate(item['boundaries'].values()):
                    bc['zone'] = f'zone_{i}'
            elif variant == 2:
                length = item['characteristic_length']
                length.update(unit='mm', value=length['value'] * 1000.)
            else:
                del item['source']['dimension']
            (folder / (uid + '.json')).write_text(json.dumps(item), encoding='utf-8')
            items.append(dict(id=uid, kind='spec', group=str(group), path=uid + '.json'))
            labels[uid] = 'compiled' if variant != 3 else {'reject': 'source.dimension/missing'}
    path = folder / 'manifest.json'
    path.write_text(json.dumps(items))
    return path, labels


class Acceptance(unittest.TestCase):
    def test_warning_loss_or_changed_count_rejects_steady_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'batch.trn'
            path.write_text('Reversed flow on 2 faces of pressure-outlet 10.\n'
                            'iter continuity x-velocity y-velocity time/iter\n'
                            '83 0.0004 0.0001 0.0001 0:00:00 0\n')
            row = dict(stage_result(path, 1), stage=0, batch=1, remaining=0)
            cfg = dict(iterations=1, monitor=dict(batch_iterations=1))
            def replay():
                return replay_steady_batch(path, row, cfg, stage_index=0, batch_number=1, completed=0)
            self.assertEqual(replay()['iter'], 83)
            row['pathology']['reversed_flow']['count'] = True
            with self.assertRaisesRegex(ValueError, 'warning_mismatch'):
                replay()
            row['pathology'] = {}
            with self.assertRaisesRegex(ValueError, 'warning_mismatch'):
                replay()

    def test_replay_raw_logs_not_receipt_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'batch.trn'
            path.write_text('iter continuity x-velocity y-velocity time/iter\n'
                            '83 0.0004 0.0001 0.0001 0:00:00 0\n')
            row = dict(stage_result(path, 1), stage=0, batch=1, remaining=0)
            cfg = dict(iterations=1, monitor=dict(batch_iterations=1))
            def replay():
                return replay_steady_batch(path, row, cfg, stage_index=0, batch_number=1, completed=0)
            self.assertEqual(replay()['iter'], 83)
            row['last']['values']['continuity'] = 0
            with self.assertRaisesRegex(ValueError, 'transcript_mismatch'):
                replay()
            row['completed'] = True
            with self.assertRaisesRegex(ValueError, 'invalid_batch_progress'):
                replay()

    def test_exact_partial_batch_budget_and_missing_monitor(self):
        for n, reason in ((5, 'insufficient_monitor_budget'), (7, 'insufficient_monitor_budget'), (8, 'missing_monitor')):
            with self.subTest(n=n):
                spec, _ = normalize_project(raw(n))
                plan = convergence_plan(spec)[0]
                self.assertEqual(plan['reason'], reason)
                self.assertFalse(plan['acceptance_possible'])
                with self.assertRaisesRegex(ValueError, reason):
                    inspect_spec(raw(n))
                if 'minimum_iterations' in plan:
                    stage = spec['solution']['stages'][0]
                    for offset in (-1, 0):
                        stage['iterations'] = plan['minimum_iterations'] + offset
                        self.assertEqual(convergence_plan(spec)[0]['acceptance_possible'], offset == 0)

    def test_transient_each_step_requires_complete_finite_equations(self):
        for value in (None, True, float('nan'), float('inf'), -1., .002):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_step_residuals(dict(last_residuals={'x': value}), {'x': .001})
        with self.assertRaisesRegex(ValueError, 'missing_transient'):
            validate_step_residuals(dict(last_residuals={}), {'x': .001})
        validate_step_residuals(dict(last_residuals={'x': .001}), {'x': .001})

    def test_force_measurement_is_a_joint_target(self):
        spec, _ = normalize_project(raw(7))
        tracker = Convergence.from_spec(spec, 0)
        targets = {o['measurement']: 1. for o in tracker.observables.values() if 'measurement' in o}
        self.assertTrue(targets)
        fluxes = {tracker.roles[r]: {'mass_flow_kg_s': rate, 'pressure_pa': 1.} for r, rate in
                  [('inlet', 1.), ('outlet', -1.)]}
        residuals = {k: 0. for k in tracker.policy['residual_limits']}
        with self.assertRaisesRegex(ValueError, 'invalid_monitored_measurement'):
            tracker.sample(residuals, fluxes, 0., iteration=1)
        for i in range(1, 11):
            sample = tracker.sample(residuals, fluxes, 0., iteration=i*25,
                                    measurements={k: i % 2 for k in targets})
        self.assertIn('unstable_observables', sample['reasons'])
        for i in range(11, 21):
            sample = tracker.sample(residuals, fluxes, 0., iteration=i*25, measurements=targets)
        self.assertEqual(sample['decision'], 'converged')

    def test_regional_monitor_includes_explicit_measurements(self):
        item = raw(2)
        item['measurements'] = {'out_temp': dict(kind='surface', role='outlet', field='temperature_k',
                                              reduction='area_average', absolute_tol=.01)}
        spec, _ = normalize_project(item)
        tracker = Convergence.from_spec(spec, 0)
        self.assertIn('measurement:out_temp', convergence_plan(spec)[0]['targets'])
        self.assertIn('measurement:out_temp', inspect_spec(item)['stages'][0]['targets'])
        audit = dict(matrix=[], metrics={}, observables={})
        with patch('omp_platform.post.regional_balance.thermal_balance', return_value=audit):
            with self.assertRaisesRegex(ValueError, 'invalid_monitored_measurement'):
                tracker.sample({}, {}, 0., iteration=1)

    def test_preview_sampling_and_reload_use_the_same_frozen_measurements(self):
        for explicit in (False, True):
            item = raw(7)
            reports = item['measurements']
            drag, lift = [name for name, m in reports.items() if m['quantity'].endswith('_coefficient')]
            reports[lift]['absolute_tol'] = .01
            if explicit:
                item['solution']['stages'][0]['monitor']['measurements'] = [lift]
            spec, _ = normalize_project(item)
            before = json.dumps(spec, sort_keys=True)
            plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='sample.msh.h5')
            settings = next(op.params for op in plan.ops if op.op_type == 'configure_flow')
            policy = next(op.params['monitor'] for op in plan.ops if op.op_type == 'solve_stage')
            live = Convergence.for_settings(policy, settings)
            replay = Convergence.from_spec(spec, 0)
            self.assertEqual(live.policy, replay.policy)
            self.assertEqual(sorted(live.observables), convergence_plan(spec)[0]['targets'])
            self.assertIn('measurement:' + lift, live.observables)
            self.assertEqual('measurement:' + drag in live.observables, not explicit)
            self.assertEqual(json.dumps(spec, sort_keys=True), before)
            fluxes = {live.roles[r]: dict(mass_flow_kg_s=rate, pressure_pa=1.)
                      for r, rate in [('inlet', 1.), ('outlet', -1.)]}
            limits = dict.fromkeys(policy['residual_limits'], 0.)
            measured = {lift: 1., drag: 1.}
            last = live.sample(limits, fluxes, 0., iteration=1, measurements=measured)
            stage = dict(last=dict(values=limits, iter=1), batches=[last], stop='converged')
            self.assertEqual(verify_steady_reload(replay, stage, fluxes, measured), last['metrics'])
            measured[lift] += .02
            with self.assertRaisesRegex(ValueError, 'reload_observable_mismatch'):
                verify_steady_reload(Convergence.from_spec(spec, 0), stage, fluxes, measured)

    def test_selected_replay_missing_store_cannot_fall_back(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / 'missing'
            self.assertEqual(verify_existing_run(missing)['reason'], 'run_not_found')
            self.assertFalse(missing.exists())


class Qualifications(unittest.TestCase):
    def test_unique_keys_dimension_mode_schema_and_backend(self):
        caps = list_capabilities()
        self.assertEqual(len(caps), len({c['qualification_key'] for c in caps}))
        proof = dict(state='verified_live', evidence='r', dimension=2, case_verdict='FAIL')
        def states(dim=2, mode='solver', backend='available'):
            rows = capability_qualification_status(caps, dimension=dim, mode=mode, backend_status=backend,
                operation_states={'configure_flow': proof, 'solver_pressure_based': proof,
                                  'regional_conduction': proof,
                                  'boundary_velocity_inlet': dict(proof, evidence='')},
                regional_states={})
            return {r['capability_id']: r for r in rows}
        live = states()
        self.assertEqual([k for k, v in live.items() if v['verified_live']], ['solver.pressure_based'])
        self.assertEqual(live['solver.pressure_based']['verified_schema_versions'], [2])
        self.assertEqual(live['solver.pressure_based']['qualification_evidence'][0]['case_verdict'], 'FAIL')
        self.assertEqual(live['zone.mrf']['state'], 'unavailable')
        self.assertEqual(states(3)['boundary.axis']['state'], 'unavailable')
        for invalid in (states(3), states(mode='meshing'), states(backend='simulated')):
            self.assertFalse(any(r['verified_live'] for r in invalid.values()))

    def test_qualification_requires_a_scoped_receipt_for_each_schema(self):
        caps = [c for c in list_capabilities() if c['capability_id'] == 'solver.pressure_based']
        key = caps[0]['qualification_key']
        proof = dict(state='verified_live', evidence='single', dimension=2, schema_version=2)
        regional = dict(proof, schema_version=3, evidence='regional')

        def versions(single, multi, dimension=2):
            row, = capability_qualification_status(caps, operation_states={key: single},
                                                  regional_states={key: multi}, dimension=dimension)
            return row['verified_schema_versions']

        self.assertEqual(versions(proof, regional), [2, 3])
        self.assertEqual(versions(regional, proof), [])
        self.assertEqual(versions(dict(proof, mode='meshing'), regional), [3])
        self.assertEqual(versions(proof, regional, None), [])
        del proof['dimension']
        self.assertEqual(versions(proof, {}), [])

    def test_discovery_never_scans_unbound_regional_projects(self):
        from pyfluent_mcp_compat.server import OmpMcpServer
        with tempfile.TemporaryDirectory() as tmp, patch(
                'pyfluent_mcp_compat.regional_qualification.regional_matrix',
                return_value=dict(status='UNKNOWN', scopes=[], rejected=[])) as lookup:
            server = OmpMcpServer(allowed_roots=[tmp], backend_mode='fake')
            response = server.call_tool('api_discover', {'path': 'capabilities'})
            self.assertEqual(response['regional_qualifications']['reason'], 'explicit_run_required')
            lookup.assert_not_called()
            server._bound_run_dir = Path(tmp) / 'runs' / 'selected'
            server.call_tool('api_discover', {'path': 'capabilities'})
            self.assertEqual(lookup.call_args.kwargs['runs'], [server._bound_run_dir])

    def test_every_inlet_and_model_variant_requires_a_match(self):
        spec, _ = normalize_project(raw(1))
        obs = {'solver': 'pressure-based', 'energy': True, 'time': 'steady', 'density_kg_m3.option': 'constant',
               'density_kg_m3': spec['fluid']['density_kg_m3']}
        for role, bc in spec['boundaries'].items():
            zone = spec['bindings'][role]['zone']
            obs[zone + '.kind'] = bc['kind']
            if bc['kind'] == 'velocity-inlet':
                obs[zone + '.velocity_m_s'] = bc['velocity_m_s']
        receipt = dict(methods=dict(settings_audit=[dict(phase='final_reload', observed_setup=obs)]), stages=[])
        check = dict(verdict='UNKNOWN', balance={'overall_verdict': 'UNKNOWN'})
        keys = _keys(spec, receipt, check)
        self.assertTrue({'boundary_velocity_inlet', 'density_constant', 'thermal_energy'} <= set(keys))
        self.assertNotIn('time_steady', keys)
        stage = dict(plan={'mode': 'transient'}, convergence='EVIDENCE-COMPLETE')
        check['stages'] = [stage]
        self.assertNotIn('time_steady', _keys(spec, receipt, check))
        stage.update(plan={'mode': 'steady'}, convergence='UNKNOWN')
        self.assertNotIn('time_steady', _keys(spec, receipt, check))
        stage['convergence'] = 'EVIDENCE-COMPLETE'
        self.assertIn('time_steady', _keys(spec, receipt, check))
        obs[spec['bindings']['hot_inlet']['zone'] + '.velocity_m_s'] = float('nan')
        obs['density_kg_m3.option'] = 'ideal-gas'
        self.assertFalse({'boundary_velocity_inlet', 'density_constant'} & set(_keys(spec, receipt, check)))
        spec['physics']['turbulence'] = 'sst-k-omega'
        obs.update(turbulence='k-omega', k_omega_model='standard')
        self.assertNotIn('turbulence_sst_k_omega', _keys(spec, receipt, check))
        obs.update(k_omega_model='sst')
        self.assertIn('turbulence_sst_k_omega', _keys(spec, receipt, check))

    def test_regional_wall_uses_thermal_readback_and_checks_fluid_motion_separately(self):
        spec, _ = normalize_project(raw(2))
        spec['region_bindings'] = {'metal': 'metal-cell', 'air': 'fluid-cell'}
        spec['regions'] = {'metal': {'kind': 'solid'}, 'air': {'kind': 'fluid'}}
        spec['boundaries'] = {'a': dict(kind='wall', region='metal', heat_transfer_coefficient_w_m2_k=5.,
                                       ambient_temperature_k=300.)}
        spec['bindings'] = {'a': dict(zone='shell')}
        obs = {'shell.thermal': 'Convection', 'shell.heat_transfer_coefficient_w_m2_k': 5.,
               'shell.ambient_temperature_k': 300., 'time': 'steady', 'energy': True}
        receipt = dict(methods=dict(settings_audit=[dict(phase='final_reload', observed_setup=obs)]), stages=[])
        check = dict(verdict='UNKNOWN', balance={'overall_verdict': 'UNKNOWN'})
        self.assertNotIn('wall_stationary_no_slip', _keys(spec, receipt, check))
        spec['boundaries']['b'] = dict(kind='wall', region='air', heat_flux_w_m2=0., wall_velocity_m_s=[0.] * 3)
        spec['bindings']['b'] = dict(zone='duct')
        obs.update({'duct.thermal': 'Heat Flux', 'duct.heat_flux_w_m2': 0., 'duct.wall_motion': 'Stationary Wall'})
        self.assertNotIn('wall_stationary_no_slip', _keys(spec, receipt, check))
        obs['duct.shear'] = 'No Slip'
        self.assertIn('wall_stationary_no_slip', _keys(spec, receipt, check))
        for key, invalid in (('duct.kind', 'symmetry'), ('shell.thermal', 'Heat Flux'),
                             ('shell.ambient_temperature_k', 301.), ('duct.heat_flux_w_m2', None)):
            with self.subTest(key=key), patch.dict(obs, {key: invalid}):
                with self.assertRaisesRegex(ValueError, 'boundary_readback_mismatch'):
                    _keys(spec, receipt, check)

    def test_regional_periodic_requires_all_roles_and_matching_types(self):
        pairs = {'a': dict(zone='x', periodic_type='rotational'), 'b': dict(zone='y', periodic_type='translational')}
        spec = dict(physics={}, regions={}, materials={}, periodic_pairs=pairs)
        obs = {'periodic.a.zone': 'x', 'periodic.a.type': 'rotational', 'periodic.b.zone': 'y'}
        self.assertFalse(_regional_keys(spec, obs, {'verdict': 'EVIDENCE-COMPLETE'}))
        obs['periodic.b.type'] = 'translational'
        self.assertEqual(_regional_keys(spec, obs, {'verdict': 'EVIDENCE-COMPLETE'}), {'regional_periodic'})

    def test_regional_laws_are_not_interchangeable(self):
        table = [[300., 1.], [400., .9]]
        spec = dict(physics={}, regions={}, materials={'a': dict(kind='fluid',
                    density_kg_m3={'model': 'piecewise-linear', 'data': table})})
        obs = {'materials.a.density_kg_m3.option': 'piecewise-linear', 'materials.a.density_kg_m3': table}
        self.assertEqual(_regional_keys(spec, obs, {'verdict': 'EVIDENCE-COMPLETE'}), {'density_piecewise_linear'})


class PhysicalProjection(unittest.TestCase):
    def test_rebinding_preserves_intent_not_membership_or_quantity(self):
        item = raw(7)
        spec, intent = normalize_project(item)
        group = next(iter(spec['resolved_entity_groups'].values()))
        for i, role in enumerate(group['roles']):
            item['boundaries'][role]['zone'] = f'object_{i}'
        selector = next(iter(item['entity_groups'].values()))
        selector['name_pattern'] = 'object_*'
        moved, physical = normalize_project(item)
        self.assertEqual(intent, physical)
        self.assertNotEqual(binding_digest(spec), binding_digest(moved))
        selector['exclude'] = [group['roles'][0]]
        self.assertNotEqual(intent, normalize_project(item)[1])
        selector.pop('exclude')
        target = next(iter(item['measurements'].values()))
        target['force_vector'] = [1., 0., 0.]
        self.assertNotEqual(intent, normalize_project(item)[1])

    def test_periodic_pair_rebinding_keeps_physics_and_changes_binding(self):
        item = raw(2)
        spec, intent = normalize_project(item)
        pair = next(iter(item['periodic_pairs'].values()))
        pair.update(zone='new_main', shadow_zone='new_shadow')
        rebound, physical = normalize_project(item)
        self.assertEqual(intent, physical)
        self.assertNotEqual(binding_digest(spec), binding_digest(rebound))

    def test_ambiguous_selectors_refused(self):
        for second in ('one', 'a'):
            with self.assertRaises(ValueError):
                resolve_entity_group('g', {'roles': ['a'], 'exclude': ['a']},
                                     boundaries={'a': {'zone': 'one'}, 'b': {'zone': second}})


    def test_selector_syntax_does_not_change_role_membership(self):
        item = raw(7)
        spec, intent = normalize_project(item)
        name, group = next(iter(spec['resolved_entity_groups'].items()))
        item['entity_groups'][name] = dict(roles=list(reversed(group['roles'])))
        moved, physical = normalize_project(item)
        self.assertEqual(intent, physical)
        self.assertNotEqual(binding_digest(spec), binding_digest(moved))
        item['entity_groups'][name]['exclude'] = ['missing']
        with self.assertRaisesRegex(ValueError, 'unbound exclusions'):
            normalize_project(item)

    def test_measurement_role_order_and_repetition(self):
        item = raw(1)
        target = dict(kind='surface', field='temperature_k', reduction='area_average',
                      roles=['outlet', 'hot_inlet'])
        item['measurements'] = {'sample': target}
        spec, physical = normalize_project(item)
        target['roles'].reverse()
        reordered, again = normalize_project(item)
        self.assertEqual(physical, again)
        self.assertEqual(binding_digest(spec), binding_digest(reordered))
        with self.assertRaisesRegex(ValueError, 'roles must be distinct'):
            MeasurementSpec(**dict(target, roles=['outlet', 'outlet']))

    def test_periodic_type_changes_physics_with_unchanged_zones(self):
        item = raw(2)
        before, intent = normalize_project(item)
        pair = next(iter(item['periodic_pairs'].values()))
        pair['periodic_type'] = 'rotational' if pair.get('periodic_type') != 'rotational' else 'translational'
        after, updated = normalize_project(item)
        self.assertNotEqual(intent, updated)
        self.assertEqual(binding_digest(before), binding_digest(after))


class Transfer(unittest.TestCase):
    def test_mixed_cell_threads_require_verified_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / 'sample.cas.h5'
            data = Path(tmp) / 'sample.dat.h5'
            with h5py.File(case, 'w') as f, h5py.File(data, 'w') as g:
                for key in ('Solver', 'Version', 'Origin'):
                    f['settings/' + key] = g['settings/' + key] = [b'fixture']
                g['settings/Case File'] = [case.name.encode()]
                f['settings/Thread Variables'] = [b'(39 (2 solid b 1)())\n(39 (1 fluid a 1)())']
                m = f.create_group('meshes/1')
                m.attrs.update(dimension=2, cellCount=4)
                m['nodes/coords/1'] = [[0., 0.], [1., 1.]]
                for k, values in dict(name=[b'b;a'], id=[2, 1], minId=[1, 3], maxId=[2, 4], zoneType=[1, 1]).items():
                    m['cells/zoneTopology/' + k] = values
                for field in ('SV_P', 'SV_U', 'SV_V'):
                    ds = g.create_dataset('results/1/phase-1/cells/' + field + '/1', data=[1., 2.])
                    ds.attrs.update(minId=3, maxId=4)
            def inspect():
                return validate_pair(case, data, inspect_regions=True)
            self.assertEqual(inspect()['unverified_fields'], ['SV_T'])
            with self.assertRaises(ValueError):
                validate_pair(case, data)
            with self.assertRaises(ValueError):
                validate_pair(case, data, {}, inspect_regions=True)
            with h5py.File(data, 'a') as g:
                g['results/1/phase-1/cells/SV_T/1'] = [300.] * 4
            self.assertEqual(inspect()['region_counts'], {'fluid': 1, 'solid': 1})
            with h5py.File(data, 'a') as g:
                g['results/1/phase-1/cells/SV_P/1'].attrs.update(minId=2, maxId=3)
            with self.assertRaisesRegex(ValueError, 'missing_fluid_cells'):
                inspect()
            with h5py.File(case, 'a') as f:
                f['settings/Thread Variables'][0] = b'(39 (2 solid b 1)())\n(39 (1 fluid b 1)())'
            with self.assertRaisesRegex(ValueError, 'conflicting_cell_thread'):
                inspect()

    def test_public_matrix_first_attempt_and_separate_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            freeze(folder)
            manifest, labels = matrix(folder)
            rows = run(folder, manifest)
            result = score(folder, labels)
            self.assertTrue(result['passed'], rows)
            for group in result['groups'].values():
                self.assertEqual((group['accepted'], group['correct_rejections']), (3, 1))
            for group in ('0', '1', '2'):
                accepted = [r for r in rows if r['group'] == group and r['outcome'] == 'compiled']
                self.assertEqual(len({r['physical_sha256'] for r in accepted}), 1)
            wrong = copy.deepcopy(labels)
            wrong['g0v0'] = {'reject': 'missing'}
            wrong['g0v3'] = {'reject': 'wrong_reason'}
            counts = score(folder, wrong)['groups']['0']
            self.assertEqual((counts['false_accepts'], counts['errors']), (1, 1))
            with self.assertRaises(FileExistsError):
                run(folder, manifest)
            with (folder / 'attempts.jsonl').open('a') as stream:
                stream.write('{}\n')
            with self.assertRaisesRegex(ValueError, 'changed_attempts'):
                score(folder, labels)

    def test_code_change_and_missing_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            freeze(folder)
            path = folder / 'manifest.json'
            (folder / 'x.dat.h5').write_bytes(b'no pair')
            path.write_text(json.dumps([dict(id='x', path='x.dat.h5', kind='pair', group='f')]))
            with patch('scripts.verify_transfer.code_digest', return_value='other'):
                with self.assertRaisesRegex(ValueError, 'implementation_changed'):
                    run(folder, path)
            self.assertEqual(run(folder, path)[0]['reason'], 'missing_paired_case')
            freeze(folder / 'second')
            run(folder / 'second', path, retest_of=folder)
            self.assertFalse(json.loads((folder / 'second/completed.json').read_bytes())['first_attempt'])
