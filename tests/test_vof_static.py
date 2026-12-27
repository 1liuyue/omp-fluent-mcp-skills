"""Stationary VOF controls, early stopping and offline physical-time conservation."""
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import h5py
import numpy as np

from omp_platform.post.vof_guard import flow_fields, stopping_reasons, validate_progress
from omp_platform.post.vof_transient import replay_phase_history
from omp_platform.store import sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.capabilities import assess_physical_wellposedness
from omp_platform.tx.vof_probe import is_probe, sst_seed
from omp_platform.tx.vof_static import compile_pressure
from pyfluent_mcp_compat.backends import vof_batch
from pyfluent_mcp_compat.backends.vof_static import operating_state, pressure_error
from tests.test_vof import raw, compile_demo


def stationary(mode='hydrostatic'):
    obj = raw()
    del obj['regions']['rotor']['mrf'], obj['boundaries']['upper_shaft']['rotation']
    obj['vof'].update(
        static_initialization=dict(pressure_mode=mode, sst_reference_velocity_m_s=2.3876104167282426,
                                   pressure_abs_tol_pa=.05, velocity_abs_tol_m_s=1.e-10),
        instability_guard=dict(max_speed_m_s=20., growth_steps=3, continuity_factor=5.))
    obj['solution']['stages'][0]['iterations'] = 10
    return obj


def transient():
    obj = raw()
    obj['physics']['time_mode'] = 'transient'
    st = obj['solution']['stages'][0]
    del st['iterations']
    st.update(time_mode='transient', time_step_s=.0001, num_time_steps=8, max_iter_per_step=10,
              transient_formulation='first-order-implicit', batch_time_steps=1, monitor=None,
              transient_monitor=dict(batch_time_steps=1, min_cell_size_m=.001, max_cfl=.5,
                                     characteristic_velocity_m_s=2.4))
    return obj


class StaticControls(unittest.TestCase):
    def setUp(self):
        self.spec, _ = compile_demo(stationary())

    def test_static_seed_and_pressure_contract(self):
        plan = compile_transaction_plan(self.spec, {'prepare_vof': True}, registered_source='source')
        self.assertTrue(is_probe(plan))
        self.assertAlmostEqual(sst_seed(self.spec)['k_m2_s2'], .02137756313275955)
        self.assertAlmostEqual(sst_seed(self.spec)['omega_s_inv'], 2127.525774588294)
        init = plan.ops[3].params
        self.assertEqual(init, compile_pressure(self.spec, dict(min=[-.1, -.1, 0], max=[.1, .1, .29])))
        self.assertAlmostEqual(init['gradient_pa_m'], 9780.32475)
        self.assertEqual(init['field']['command']['domain'], 'mixture')
        self.assertNotIn('e-', init['field']['formula'])
        points = np.array([[0., 0., z] for z in (0., .19, .27)])
        self.assertAlmostEqual(pressure_error(init, points, np.array([1858.2617025, 0., 0.])), 0.)
        control, _ = compile_demo(stationary('zero'))
        self.assertEqual(pressure_error(compile_pressure(control), points, np.zeros(3)), 0.)
        with self.assertRaises(ValueError):
            pressure_error(init, points, np.zeros(3))
        init['field']['formula'] = '0'
        self.assertFalse(is_probe(plan))

    def test_incompatible_static_setup(self):
        for bad in ('rotation', 'gravity', 'density', 'guard', 'patch'):
            obj = stationary()
            if bad == 'rotation':
                obj['regions']['rotor'] = raw()['regions']['rotor']
            if bad == 'gravity':
                obj['physics']['gravity_m_s2'][0] = 1.
            if bad == 'density':
                obj['materials']['air']['density_kg_m3'] = 2000.
            if bad == 'guard':
                del obj['vof']['instability_guard']
            if bad == 'patch':
                obj['vof']['patch']['inside_fraction'] = .9
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compile_demo(obj)
        with self.assertRaisesRegex(ValueError, 'lower column'):
            compile_pressure(self.spec, dict(min=[-120., -.1, 0.], max=[.1, .1, .29]))

    def test_unknown_operating_method_cannot_seed(self):
        session = Mock()
        op = session.settings.setup.general.operating_conditions
        op.operating_density.method.get_state.return_value = 'unknown'
        session.rp_vars.side_effect = [1.225, 0]
        with self.assertRaisesRegex(ValueError, 'operating_state'):
            operating_state(session, self.spec, compile_pressure(self.spec))

    def test_vent_must_be_above_patch_even_when_zone_name_matches(self):
        from omp_platform.post.vof import static_reference
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp)/'mesh.h5', 'w') as mesh:
            mesh.attrs['faceCount'] = 1
            topo = mesh.create_group('faces/zoneTopology')
            topo['name'] = [b'tank_top']
            for key in ('id', 'minId', 'maxId'):
                topo[key] = [1]
            group = mesh.create_group('faces/nodes/1')
            group.attrs.update(minId=1, maxId=1)
            group['nnodes'] = [3]
            group['nodes'] = [1, 2, 3]
            mesh['nodes/coords/1'] = [[0., 0., .29], [.1, 0., .29], [0., .1, .29]]
            args = (mesh, self.spec, dict(min=[-.1, -.1, 0.], max=[.1, .1, .29]),
                    np.array([[0., 0., .15], [0., 0., .25]]), np.ones(2))
            self.assertEqual(static_reference(*args)['vent_faces'], 1)
            mesh['nodes/coords/1'][1, 2] = .18
            with self.assertRaisesRegex(ValueError, 'above_fill'):
                static_reference(*args)

    def test_hydrostatic_integral_on_a_shared_face_and_cut_tetrahedra(self):
        from omp_platform.post.vof import cell_geometry
        from omp_platform.post.vof_hydrostatics import force_comparison, submerged_fraction, positive_mean
        from tests.test_vof import two_tetrahedra

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pair.h5'
            two_tetrahedra(path)
            with h5py.File(path, 'r') as f:
                mesh = f['meshes/1']
                _, volumes, owners, others = cell_geometry(mesh)
                for axis, level, expected in [(2, 0., [0., 1.]), (2, .5, [.875, 1.]),
                                               (2, -.5, [0., .125]), (0, .5, [.875, .875])]:
                    actual = submerged_fraction(mesh, volumes, owners, others, axis, level)
                    np.testing.assert_allclose(actual, expected, atol=1.e-14)
        depth = np.array([[-1., -1., 1.], [1., 1., -1.], [0., 0., 0.], [1., 0., -1.]])
        np.testing.assert_allclose(positive_mean(depth), [1/12, 5/12, 0., 1/6])
        with self.assertRaisesRegex(ValueError, 'invalid_triangle'):
            positive_mean(np.array([[0., np.nan, 0.]]))
        primary = np.array([0., 1.])
        hydro = force_comparison(self.spec, volumes, primary, primary)
        zero, _ = compile_demo(stationary('zero'))
        bare = force_comparison(zero, volumes, primary, primary)
        self.assertEqual(hydro['sum_abs_imbalance_n'], 0.)
        self.assertAlmostEqual(bare['sum_abs_imbalance_n'], compile_pressure(self.spec)['gradient_pa_m']/6)
        residual = force_comparison(self.spec, volumes, primary, np.array([.125, .875]))
        self.assertEqual(residual['cut_cells'], 2)
        self.assertAlmostEqual(residual['signed_imbalance_n'], 0.)
        self.assertGreater(residual['sum_abs_imbalance_n'], 0.)
        with self.assertRaisesRegex(ValueError, 'invalid_static_fill'):
            force_comparison(self.spec, volumes, primary, np.array([1., np.nan]))

    def test_overlap_requires_bound_role_order_not_group_number(self):
        from omp_platform.post.vof_overlap import _bound_groups
        pair = dict(status='ok', counters_unchanged=True,
                    zone_material_evidence=dict(named_phase_fields_match=True),
                    active_phase_order=dict(primary='water', secondary='air'),
                    active_phase_domains=dict(air=dict(domain_id=2, material='air'),
                                              water=dict(domain_id=3, material='water-liquid')))
        self.assertEqual(list(_bound_groups(self.spec, pair).items()), [('water', 'phase-3'), ('air', 'phase-2')])
        pair['active_phase_order'] = dict(primary='air', secondary='water')
        with self.assertRaisesRegex(ValueError, 'unverified_phase_roles'):
            _bound_groups(self.spec, pair)

    def test_spatial_overlap_avoids_double_counting_and_reports_empty_selection(self):
        from omp_platform.post.vof_overlap import spatial_overlap
        inputs = (np.array([1., 5., 3.]), np.arange(9.).reshape(3, 3), np.ones(3),
                  np.array([1., 0., 0.]), np.array([.5, .2, 0.]), np.array([.6, 0., .1]))
        walls = dict(wall=np.array([1, 1, 2]))
        result = spatial_overlap(*inputs, walls, 2, 3.)
        self.assertEqual(result['fast_cells'], 1)
        self.assertEqual(result['fast_cut_cells'], 0)
        self.assertEqual(result['peak']['cff_cell_id'], 2)
        self.assertEqual(result['boundary_adjacency']['wall'], dict(cells=2, fast=1, includes_peak=True))
        self.assertAlmostEqual(result['fast_primary_volume_change_m3'], .2)
        self.assertIsNone(spatial_overlap(*inputs, walls, 2, 5.)['fast_axis_range_m'])
        with self.assertRaisesRegex(ValueError, 'boundary_indices'):
            spatial_overlap(*inputs, dict(wall=np.array([-1])), 2, 3.)

    def test_velocity_and_fraction_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'data.h5'
            with h5py.File(path, 'w') as file:
                for name, v in zip('PUVW', [8., 3., 4., 0.]):
                    file[f'results/1/phase-1/cells/SV_{name}/1'] = [v, 0.]
                for group, v in [('a', .4), ('b', .6)]:
                    file[f'results/1/{group}/cells/SV_VOF/1'] = [v, v]
            sample = flow_fields(path, 2, ['a', 'b'])[1]
            self.assertEqual(sample['peak_speed_m_s'], 5.)
            self.assertEqual(sample['peak_cff_cell_id'], 1)
            self.assertEqual(sample['pressure_at_peak_pa'], 8.)
            self.assertEqual(sample['fractions_at_peak_by_group'], dict(a=.4, b=.6))
            with h5py.File(path, 'a') as f:
                f['results/1/phase-1/cells/SV_P/1'][1] = np.nan
            with self.assertRaisesRegex(ValueError, 'invalid_field'):
                flow_fields(path, 2, ['a', 'b'])

    def test_previous_failed_rotation_and_missing_evidence(self):
        folder = Path(__file__).parents[1] / 'demo/multiphase/11-steady-vortex'
        with (folder / 'residuals.csv').open(encoding='utf8') as stream:
            history = [float(r['continuity']) for r in csv.DictReader(stream)]
        rb = json.loads((folder / 'batch_readback.json').read_bytes())['batch']['readback']
        drift = rb['inventory']['balance']['relative_volume_change']
        cfg = self.spec['vof']
        self.assertEqual(stopping_reasons(cfg, history, 8269., drift),
                         ['speed_limit', 'inventory_drift:air', 'inventory_drift:water', 'continuity_growth'])
        self.assertFalse(stopping_reasons(cfg, history[:-1], 0., dict(air=0., water=0.)))
        for bad in (dict(air=0.), dict(air=0., water=float('inf'))):
            with self.assertRaises(ValueError):
                stopping_reasons(cfg, history, 0., bad)

    def test_guard_actually_stops_before_next_solver_call(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        folder = Path(root.name)
        session = Mock()
        session.settings.file.write_data.side_effect = lambda file_name: Path(file_name).write_bytes(b'data')
        reports = dict(phase_volume_m3=dict(zone=dict(water=1., air=1.)), position_m={'area_average': .192})
        ref = dict(cells=self.spec['source']['cell_count'], phase_volume_m3=dict(water=1., air=1.))
        state = dict(cells=ref['cells'], max_abs_closure_error=0., pressure_range_pa=[0., 1.])
        row = dict(values=dict.fromkeys(self.spec['solution']['residual_criteria'], 1.))
        parsed = [dict(initial_iteration=i-1, completed=1, last=dict(row, iter=i), pathology={}, stop='iteration_limit')
                  for i in (1, 2)]
        def one_step(session, args, trace, *, collect):
            self.assertEqual(args, {'iterations': 1})
            trace.write_bytes(b'iteration')
        with (patch.object(vof_batch, 'run_stage', side_effect=one_step) as run,
              patch.object(vof_batch, 'stage_result', side_effect=parsed),
              patch.object(vof_batch, '_counter', side_effect=[dict(iterations=i, flow_time_s=0.) for i in (1, 2)]),
              patch.object(vof_batch, 'monitors', return_value=reports),
              patch('omp_platform.post.vof_guard.flow_fields',
                    side_effect=[(None, dict(state, peak_speed_m_s=s)) for s in (0., 20.)])):
            progress = vof_batch.guarded_steps(session, self.spec, Mock(), folder, ref, ('a', 'b'), folder/'out',
                                               dict(position_m={'area_average': .191}))
        self.assertAlmostEqual(progress['samples'][0]['surface_displacement_m']['area_average'], .001)
        self.assertEqual(run.call_count, 2)
        self.assertTrue(validate_progress(self.spec, progress, 2, 10))
        progress['samples'][-1]['reasons'] = []
        self.assertFalse(validate_progress(self.spec, progress, 2, 10))


class TransientVOF(unittest.TestCase):
    def test_only_offline_preview(self):
        spec, plan = compile_demo(transient())
        meta = plan.ops[-2].params['phase_history']
        self.assertEqual(meta['dual_time_iterate'], dict(time_step_count=1, max_iter_per_step=10))
        self.assertEqual(meta['relative_path'], 'solve/time_history.jsonl')
        self.assertIn('multiphase.vof_transient', assess_physical_wellposedness(spec)['capabilities'])
        for key in ['initialize_vof', 'prepare_vof', 'probe_vof_batch']:
            with self.assertRaises(ValueError):
                compile_transaction_plan(spec, {key: True}, registered_source='source')
        for change in (dict(time_step_s=1.), dict(batch_time_steps=2), dict(transient_monitor=None),
                       dict(transient_formulation='second-order-implicit')):
            obj = transient()
            obj['solution']['stages'][0].update(change)
            with self.assertRaises(ValueError):
                compile_demo(obj)

    def test_wave3_runner_writes_every_phase_sample(self):
        from pyfluent_mcp_compat.backends import transient_runner
        from tests.test_wave3_multistage_transient import _FakeSession
        spec, plan = compile_demo(transient())
        settings = plan.ops[1].params
        params = plan.ops[-2].params
        session = _FakeSession(time_state='unsteady-1st-order')
        guard = Mock(tx_id='phase-replay', journal=True)
        item = dict(phase_volume_m3={'zone': dict(water=.005, air=.003)},
                    mass_flow_kg_s={'tank_top': dict(mixture=0., water=0., air=0.)})
        with (tempfile.TemporaryDirectory() as tmp,
              patch('pyfluent_mcp_compat.backends.vof_monitors.monitors', return_value=item) as sample,
              patch.object(transient_runner, 'verify_settings'),
              patch.object(transient_runner, 'evaluate_measurements', return_value=dict.fromkeys(spec['measurements'], .19))):
            result = transient_runner.run_transient_stage(Mock(), session, params, settings, 0, guard, {}, [],
                                                          run_dir=Path(tmp), final=True)
            self.assertEqual(sample.call_count, 9)
            self.assertEqual([x['time_step_count'] for x in session.dual_time_calls], [1] * 8)
            self.assertTrue(result['transient_storage']['within_mass_limits'])
            self.assertEqual(result['time_history_sha256'], sha256_file(Path(tmp)/'solve/time_history.jsonl'))
            self.assertEqual(len(result['transient_storage']['steps']), 8)

    def test_time_history_phase_balance_and_sign(self):
        spec, _ = compile_demo(transient())
        initial = dict(water=.005, air=.003)
        changes = dict(water=-.001, air=.001)
        rates = {k: v * spec['materials'][k]['density_kg_m3'] for k, v in changes.items()}
        rates['mixture'] = sum(rates.values())
        rows = []
        for i in range(1, 9):
            volumes = {k: v + i * .0001 * changes[k] for k, v in initial.items()}
            rows.append(dict(batch=i, step_count=1, steps_parsed=1, total_steps_completed=i, remaining_steps=8-i,
                             time_step_s=.0001, flow_time_s=i*.0001, all_inner_converged=True,
                             measurements=dict.fromkeys(spec['measurements'], .19),
                             inventory=dict(phase_volume_m3=volumes), fluxes=dict(mass_flow_kg_s={'tank_top': rates})))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'time_history.jsonl'
            def audit():
                path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
                return replay_phase_history(spec, initial, path, sha256_file(path))
            result = audit()
            self.assertTrue(result['within_mass_limits'])
            self.assertFalse(result['qualified'])
            self.assertAlmostEqual(result['steps'][-1]['phase_error_kg']['water'], 0.)
            with self.assertRaisesRegex(ValueError, 'hash_mismatch'):
                replay_phase_history(spec, initial, path, 'f'*64)
            rates['water'] *= -1
            self.assertFalse(audit()['within_mass_limits'])
            rows[-1]['flow_time_s'] = 0.
            with self.assertRaisesRegex(ValueError, 'physical_time'):
                audit()
