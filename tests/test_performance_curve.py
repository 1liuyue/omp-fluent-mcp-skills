"""Wave 4A offline contracts. No Fluent session and no machine profile required."""
import csv
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import h5py
from omp_platform.jobs.convergence import Convergence
from omp_platform.meshing.h5_audit import audit_mesh_h5
from omp_platform.project import init_project, register_input_file
from omp_platform.viz.performance_curve import curve_svg
from pyfluent_mcp_compat.backends.shared_physics import _flow_models
from pyfluent_mcp_compat.backends.shared_boundaries import setting_node
from omp_platform.store import RunStore
from omp_platform.studies.performance_curve import curve_csv
from omp_platform.studies.regional_study import RegionalStudyPlan, evaluate_study, study_from_plan
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.measurements import configure_measurements
from pyfluent_mcp_compat.backends.regional import _ensure_si_mesh
from pyfluent_mcp_compat.backends.regional_reports import regional_reports
from pyfluent_mcp_compat.backends.shared_setup import _mrf_vector
from tests.test_wave2_compressible_farfield import _FakeNode as Node


DEMO = Path(__file__).parents[1] / 'demo/rotating-machinery/10-axial-fan-performance-curve'


def raw():
    return json.loads((DEMO / 'project.json').read_bytes())


def plan():
    return json.loads((DEMO / 'study.json').read_bytes())


def observation(q=2., pt=-3., ps=42., torque=-7.):
    return dict(inlet_flow=q, inlet_total=pt, outlet_static=ps, shaft_torque=torque)


class Reports(dict):
    def get_object_names(self):
        return list(self)

    def create(self, name):
        kinds = ['moment', 'surface-volumeflowrate', 'surface-areaavg', 'surface-massflowrate', 'volume-zonevol']
        self[name] = NS(report_type=Node(None, kinds), surface_names=Node(), field=Node(), cell_zones=Node(),
                        zones=Node(), report_output_type=Node(None, ['Moment']), mom_axis=Node(), mom_center=Node())
        return self[name]


class NativeReports(unittest.TestCase):
    def test_isothermal_pressure_flow_and_moment_stability_replay(self):
        spec, _ = normalize_project(raw())
        ops = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='test.msh.h5').ops
        self.assertEqual(ops[0].params['verify_scale_to_m'], .001)
        settings = ops[1].params
        policy = spec['solution']['stages'][0]['monitor']
        self.assertNotIn('energy', policy['residual_limits'])
        self.assertEqual(set(policy['observables']), set(observation()))
        reports = NS(surface=Reports(), moment=Reports(), volume=Reports())
        session = NS(settings=NS(solution=NS(report_definitions=reports)))
        snapshot = configure_measurements(session, settings['measurements'], write=True)
        self.assertEqual(snapshot, configure_measurements(session, settings['measurements'], write=False))
        self.assertEqual(snapshot['surface_reports']['inlet_flow']['report_type'], 'surface-volumeflowrate')
        self.assertEqual(snapshot['surface_reports']['inlet_total']['field'], 'total-pressure')
        self.assertEqual(snapshot['surface_reports']['outlet_static']['field'], 'pressure')
        self.assertFalse(snapshot['force_reports']['shaft_torque']['scaled'])

        def compute(report_defs):
            result = {}
            for name in report_defs:
                if name in observation():
                    result[name] = [observation()[name], 0] if name == 'shaft_torque' else [observation()[name]]
                elif name in reports.volume:
                    result[name] = [1.]
                else:
                    zone, = reports.surface[name].surface_names.get_state()
                    result[name] = [dict(inlet=2., **{'pressure-outlet': -2., 'interior-upwards-rotating': -2.,
                                                         'interior-rotating-backwards': 2.})[zone]]
            return [result]

        reports.compute = compute
        with regional_reports(session, settings['regional']) as sample:
            fluxes = sample()
        self.assertEqual(fluxes['measurements'], observation())
        self.assertNotIn('heat_rate_w', fluxes['boundaries']['inlet'])
        self.assertNotIn('a', fluxes['interfaces']['upstream_link'])
        self.assertEqual(set(reports.surface), {'inlet_flow', 'inlet_total', 'outlet_static'})
        residuals = dict.fromkeys(policy['residual_limits'], 1.e-8)
        online, replay = Convergence.for_settings(policy, settings), Convergence.from_spec(spec, 0)
        for step in range(10, 201, 10):
            row = online.sample(residuals, fluxes, .1, iteration=step)
            self.assertEqual(row, replay.sample(residuals, fluxes, .1, iteration=step))
        self.assertEqual(row['observables'], observation())
        self.assertEqual(row['decision'], 'converged')
        fluxes['measurements']['shaft_torque'] = -20.
        self.assertNotEqual(online.sample(residuals, fluxes, .1, iteration=210)['decision'], 'converged')
        del fluxes['measurements']['inlet_flow']
        with self.assertRaisesRegex(ValueError, 'regional_report_coverage'):
            online.sample(residuals, fluxes, .1, iteration=220)

    def test_axis_components_on_v242_and_readback_drift(self):
        frame = NS(reference_frame_axis_direction=[NS(value=Node(0.)) for _ in range(3)])
        axis = [0., 1., 0.]
        self.assertEqual(_mrf_vector(frame, axis, 'direction', True, 'axis'), axis)
        frame.reference_frame_axis_direction[2].value.set_state(.1)
        with self.assertRaisesRegex(ValueError, 'axis'):
            _mrf_vector(frame, axis, 'direction', False, 'axis')

    def test_mm_native_import_and_scale_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def mesh(path, width, unit):
                with h5py.File(path, 'w') as handle:
                    group = handle.create_group('meshes/1')
                    group.attrs['units'] = unit
                    group.create_dataset('nodes/coords/1', data=[[0., 0., 0.], [width, width, width]])

            original, before = root/'source.msh.h5', root/'before.cas.h5'
            mesh(original, 1000., 'mm')
            audit = audit_mesh_h5(original)
            self.assertEqual(audit['bbox_m']['extent'], [1.]*3)
            load = dict(sha256=audit['sha256'], verify_scale_to_m=.001, source_path=original, dimension=3)
            calls = []
            session = NS(settings=NS(mesh=NS(scale=lambda **kwargs: calls.append(kwargs)),
                                     file=NS(write_case=lambda file_name: mesh(file_name, 1., 'm'))))
            for width in (1., 1000.):
                mesh(before, width, 'm')
                _, receipt = _ensure_si_mesh(session, load, before, lambda: None)
                self.assertEqual(receipt['applied'], width == 1000.)
            self.assertEqual(calls, [dict(x_scale=.001, y_scale=.001, z_scale=.001)])
            mesh(before, 2., 'm')
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                _ensure_si_mesh(session, load, before, lambda: None)

    def test_sst_correction_controls_and_pressure_scheme(self):
        spec = raw()
        opts = NS(curvature_correction=Node(False), production_kato_launder_enabled=Node(False),
                  production_limiter=NS(enabled=Node(False)))
        setup = NS(general=NS(solver=NS(type=Node(), time=Node()), operating_conditions=NS(operating_pressure=Node())),
                   models=NS(viscous=NS(options=opts, model=Node(), k_omega_model=Node()),
                             species=NS(model=NS(option=Node()))))
        for write in (True, False):
            _flow_models(setup, spec['physics'], [], lambda node, value, key: setting_node(node, value, write, key))
        self.assertTrue(opts.curvature_correction.get_state())
        self.assertTrue(opts.production_limiter.enabled.get_state())
        self.assertTrue(opts.production_kato_launder_enabled.get_state())
        spec['physics']['turbulence'] = 'laminar'
        with self.assertRaisesRegex(ValueError, 'sst_options'):
            normalize_project(spec)
        spec = raw()
        spec['solution']['stages'][0]['discretization']['mom'] = 'presto!'
        with self.assertRaisesRegex(ValueError, 'presto'):
            normalize_project(spec)

    def test_wrong_reduction_or_nonpositive_pressure(self):
        for key in ('inlet_flow', 'inlet_total'):
            project = raw()
            project['measurements'][key]['reduction'] = 'sum'
            with self.assertRaises(ValueError):
                normalize_project(project)
        project = raw()
        project['boundaries']['inlet']['total_pressure']['value'] = -101325.
        with self.assertRaisesRegex(ValueError, 'absolute pressure'):
            normalize_project(project)


class Study(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = Path(init_project(self.root, 'baseline')['project_dir'])
        mesh = self.root/'synthetic.msh.h5'
        mesh.write_bytes(b'registration only')
        entry = register_input_file(self.base, mesh, category='geometry')
        prompt = self.root/'scope.md'
        prompt.write_text('Offline unit test')
        register_input_file(self.base, prompt, category='prompts')
        self.raw = raw()
        self.raw['source'].update(rel_path=entry['rel_path'], sha256=entry['sha256'])
        self.raw['boundaries']['discharge']['gauge_pressure']['unit'] = 'kPa'

    def prepare(self, definition):
        path = self.root/'study.json'
        path.write_text(json.dumps(definition))
        (self.base/'project.json').write_text(json.dumps(self.raw))
        return study_from_plan(self.base, path)['runs']

    def test_official_design_points_are_independent_and_unstarted(self):
        runs = self.prepare(plan())
        self.assertEqual(len(runs), 5)
        for item, pressure in zip(runs, (25, 50, 125, 150, 200), strict=True):
            store = RunStore(item['run_dir'])
            spec = store.verify_spec_snapshot_integrity()['spec']
            self.assertEqual(spec['boundaries']['discharge']['gauge_pressure_pa'], pressure)
            self.assertEqual(spec['regions']['rotor']['mrf']['omega_rad_s'], 155.534)
            self.assertIsNone(store.get_active_grant())
            item['measurements'] = observation()
        self.assertEqual(json.loads((self.base/'project.json').read_bytes()), self.raw)
        result = evaluate_study(runs)
        self.assertFalse(result['all_qualified'])
        self.assertEqual(result['performance_curve']['series'], [])
        self.assertEqual(len(result['performance_curve']['rejected']), 5)
        with self.assertRaisesRegex(ValueError, 'complete verified'):
            curve_csv(result['performance_curve'])
        with self.assertRaisesRegex(ValueError, 'complete verified'):
            curve_svg(result['performance_curve'])

    def test_multispeed_groups_sort_by_measured_flow_not_input_pressure(self):
        definition = plan()
        definition['parameters']['speed'].update(minimum=60, maximum=100)
        definition['points'] = [dict(name=f'p{i}', values=dict(backpressure=p, speed=w))
                                for i, (p, w) in enumerate([(25, 100), (50, 60), (25, 60), (50, 100)])]
        runs = self.prepare(definition)

        def verified(store, spec):
            p = spec['boundaries']['discharge']['gauge_pressure_pa']
            return dict(verdict='EVIDENCE-COMPLETE', measurements=observation(100.-p, -3., p-.5, -7.))

        with patch('omp_platform.post.solve_evidence.evidence_check', side_effect=verified):
            result = evaluate_study(runs[::-1])
            self.assertTrue(result['all_qualified'])
            curve = result['performance_curve']
            self.assertEqual([s['omega_rad_s'] for s in curve['series']], [60., 100.])
            rows = list(csv.DictReader(curve_csv(curve).splitlines()))
            self.assertEqual([float(row['volume_flow_m3_s']) for row in rows], [50., 75.]*2)
            self.assertEqual([float(row['pressure_rise_pa']) for row in rows], [52.5, 27.5]*2)
            self.assertEqual(float(rows[0]['torque_n_m']), -7.)
            from xml.etree import ElementTree
            svg = curve_svg(curve)
            self.assertTrue(ElementTree.fromstring(svg).tag.endswith('svg'))
            self.assertIn(curve['plan_sha256'], svg)
            self.assertIn('60 rad/s', svg)
            subset = evaluate_study(runs[1:])
            self.assertFalse(subset['all_qualified'])
            self.assertEqual(subset['performance_curve']['missing'], ['p0'])
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                evaluate_study([*runs, runs[0]])

    def test_refuse_points_from_other_study_or_modified_ledger(self):
        first, second = plan(), plan()
        first['points'] = first['points'][:2]
        second['name'] = 'other'
        second['points'] = second['points'][-2:]
        a, b = self.prepare(first), self.prepare(second)
        with self.assertRaisesRegex(ValueError, 'cannot mix'):
            evaluate_study([a[0], b[0]])
        store = RunStore(a[0]['run_dir'])
        meta = store.get_kv('regional_study')
        meta['values']['backpressure'] = 123.
        store.set_kv('regional_study', meta)
        with self.assertRaisesRegex(ValueError, 'operating point mismatch'):
            evaluate_study(a)

    def test_invalid_or_unqualified_receipts_do_not_generate_points(self):
        definition = plan()
        definition['points'] = definition['points'][:2]
        runs = self.prepare(definition)
        for missing in (None, True, float('nan'), float('inf')):
            evidence = dict(verdict='EVIDENCE-COMPLETE', measurements=observation(torque=missing))
            with patch('omp_platform.post.solve_evidence.evidence_check', return_value=evidence):
                result = evaluate_study(runs)
            self.assertFalse(result['all_qualified'])
            self.assertEqual(result['performance_curve']['series'], [])
        with patch('omp_platform.post.solve_evidence.evidence_check',
                   return_value=dict(verdict='FAIL', measurements=observation())):
            self.assertFalse(evaluate_study(runs)['all_qualified'])
        (Path(runs[0]['run_dir'])/'input/spec-snapshot.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            evaluate_study(runs)

    def test_rejects_duplicate_point_wrong_axis_and_wrong_rotor_before_materialization(self):
        definition = plan()
        bad = deepcopy(definition)
        bad['points'][-1]['values'] = bad['points'][0]['values']
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.prepare(bad)
        self.raw['measurements']['shaft_torque']['moment_axis'] = [0, -1, 0]
        with self.assertRaisesRegex(ValueError, 'moment_axis'):
            self.prepare(definition)
        self.raw['measurements']['shaft_torque'].update(moment_axis=[0, 1, 0], role='front')
        with self.assertRaisesRegex(ValueError, 'rotor walls'):
            self.prepare(definition)
        self.assertFalse((self.root/'axial-fan-p25').exists())
        bad = deepcopy(definition)
        bad['parameters']['speed']['field'] = 'axis'
        with self.assertRaisesRegex(ValueError, 'envelope'):
            RegionalStudyPlan.model_validate(bad)
