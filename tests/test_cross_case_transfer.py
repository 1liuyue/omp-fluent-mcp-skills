"""Cross-case controls for rebinding, model switches and geometric measurements."""
import copy
import math
import random
import unittest

from omp_platform.tx.measurements import MeasurementSpec, measurement_contract, verify_measurement_receipt
from omp_platform.tx.simulation_spec import binding_digest, normalize_project
from scripts.verify_transfer import inspect_spec
from tests.test_phase2_generality import raw


class CrossCaseTransfer(unittest.TestCase):
    def test_rebinding_units_and_order_in_multiple_dimensions(self):
        for number in (1, 8, 9):
            with self.subTest(demo=number):
                case = raw(number)
                if number == 8:
                    with self.assertRaisesRegex(ValueError, 'missing_monitor'):
                        inspect_spec(case)
                    case['solution']['stages'][0]['monitor'] = {}
                before = inspect_spec(case)
                ext = '.cas.h5' if case['source']['kind'] == 'case' else '.msh'
                case['source'].update(rel_path='inputs/geometry/other' + ext, sha256='a' * 64)
                case['boundaries'] = dict(reversed(case['boundaries'].items()))
                for i, boundary in enumerate(case['boundaries'].values()):
                    boundary.update(zone=f'z_{50-i}', zone_id=1000-i)
                for selector in case.get('entity_groups', {}).values():
                    selector['name_pattern'] = 'z_*'
                size = case['characteristic_length']
                size.update(value=1000. * size['value'], unit='mm')
                after = inspect_spec(case)
                self.assertNotEqual(before['binding_sha256'], after['binding_sha256'])
                for key in ('physical_sha256', 'stages'):
                    self.assertEqual(before[key], after[key])

    def test_dimensioned_pressure_units_and_ambiguous_scaling(self):
        case = raw(1)
        outlet = case['boundaries']['outlet']
        pressure = outlet['gauge_pressure']
        pressure.update(value=2250., unit='Pa')
        expected = inspect_spec(case)
        pressure.update(value=2.25, unit='kPa')
        self.assertEqual(expected, inspect_spec(case))
        pressure.update(unit='unknown')
        with self.assertRaises(ValueError):
            inspect_spec(case)
        pressure.update(unit='Pa')
        self.assertNotEqual(expected['physical_sha256'], inspect_spec(case)['physical_sha256'])

    def test_bad_exclusions_and_repeated_members(self):
        case = raw(8)
        case['entity_groups']['airfoil']['exclude'] = ['not_present']
        with self.assertRaisesRegex(ValueError, 'unbound exclusions'):
            normalize_project(case)
        with self.assertRaisesRegex(ValueError, 'roles must be distinct'):
            MeasurementSpec(kind='surface', roles=['end', 'end'], field='pressure_pa', reduction='area_average')

    def test_scaling_a_direction_preserves_its_unit_vector(self):
        case = raw(8)
        inlet = case['boundaries']['farfield']
        del inlet['angle_of_attack_deg']
        for scale in (1e-320, 1e-200, 1., 1e200, 1.7e308):
            inlet['flow_direction'] = [scale, scale]
            case['measurements']['cd_airfoil']['force_vector'] = [scale, scale]
            spec = normalize_project(case)[0]
            for v in (spec['boundaries']['farfield']['flow_direction'],
                      spec['measurements']['cd_airfoil']['force_vector']):
                for x in v:
                    self.assertAlmostEqual(x, math.sqrt(.5))
        inlet['flow_direction'] = [0., 0.]
        with self.assertRaises(ValueError):
            normalize_project(case)

    def check_geometry(self, entry, readback, changes):
        expected, unit = measurement_contract(entry)
        key = entry['kind'] + '_reports'
        report = dict(expected, zones=entry['zones'], **readback)
        observed = {key: {'r': report}}
        methods = dict(measurements={'r': 0.}, measurement_units={'r': unit},
                       settings_audit=[dict(observed_setup=observed)])
        verify_measurement_receipt({'r': entry}, methods)
        for change in changes:
            with self.subTest(change=change):
                observed[key]['r'] = dict(report, **change)
                with self.assertRaisesRegex(ValueError, 'measurement_readback_mismatch'):
                    verify_measurement_receipt({'r': entry}, methods)

    def test_force_and_moment_sign_center_and_type_after_reload(self):
        case = raw(8)
        drag = normalize_project(case)[0]['measurements']['cd_airfoil']
        vector = drag['force_vector']
        self.check_geometry(drag, dict(force_vector=vector), [
            dict(force_vector=[-v for v in vector]), dict(force_vector=None), dict(scaled=1),
            dict(force_vector=[*vector, 0.]), dict(force_vector=[float('nan'), vector[1]])])
        geom = dict(moment_axis=[0., 0., 1.], moment_center_m=[.1, 0.])
        moment = dict(kind='force', quantity='moment', entity_group='airfoil', **geom)
        case['measurements'] = {'torque': moment}
        target = normalize_project(case)[0]['measurements']['torque']
        self.check_geometry(target, geom, [dict(moment_axis=[0., 0., -1.]), dict(moment_center_m=[.2, 0.]),
                                           dict(moment_axis=[0., 0., True]), dict(moment_center_m=None)])
        for wrong in (dict(force_vector=[1., 0.]), dict(moment_axis=[1., 0., 0.]), dict(quantity='drag')):
            case['measurements']['torque'] = dict(moment, **wrong)
            with self.assertRaises(ValueError):
                normalize_project(case)

    def test_plane_shift_or_rotation_invalidates_receipt(self):
        case = raw(9)
        for axis, method in zip('xyz', ('yz-plane', 'zx-plane', 'xy-plane'), strict=True):
            rotated = copy.deepcopy(case)
            rotated['measurements']['throat_p']['plane'].update(axis=axis, position_m=-.125)
            target = normalize_project(rotated)[0]['measurements']['throat_p']
            self.check_geometry(target, dict(method=method, position_m=-.125),
                                [dict(method=None), dict(position_m=.125), dict(position_m=None),
                                 dict(method='xy-plane' if axis != 'z' else 'yz-plane')])

    def test_model_switches_change_equations_and_observables(self):
        case = raw(1)
        heated = inspect_spec(case)['stages'][-1]
        species = inspect_spec(raw(4))['stages'][-1]
        case['physics'].update(energy=False, turbulence='laminar')
        case['acceptance'] = {k: v for k, v in case['acceptance'].items() if not k.startswith('energy')}
        for boundary in case['boundaries'].values():
            for k in ('temperature_k', 'heat_flux_w_m2', 'turbulence_intensity', 'viscosity_ratio'):
                boundary.pop(k, None)
        laminar = inspect_spec(case)['stages'][-1]
        base = {'continuity', 'x-velocity', 'y-velocity'}
        self.assertEqual(set(laminar['residual_limits']), base | {'z-velocity'})
        self.assertEqual(set(heated['residual_limits']), base | {'z-velocity', 'k', 'omega', 'energy'})
        self.assertEqual(set(species['residual_limits']), base | {'k', 'epsilon', 'energy', 'ch4', 'o2', 'co2', 'h2o'})
        self.assertTrue(all(k.startswith('drop:') for k in laminar['targets']))
        self.assertEqual(heated['targets'], ['temperature:outlet'])
        self.assertIn('fraction:outlet:ch4', species['targets'])

    def test_public_rebinding_matrix_preserves_acceptance_and_physics(self):
        rng = random.Random(126240)
        for number in range(1, 10):
            original = raw(number)
            spec, physical = normalize_project(original)
            expected = {5: 'insufficient_monitor_budget', 6: 'mesh_required',
                        7: 'insufficient_monitor_budget', 8: 'missing_monitor'}.get(number, 'compiled')
            for index in range(16):
                with self.subTest(demo=number, index=index):
                    item = copy.deepcopy(original)
                    roles = list(item['boundaries'])
                    rng.shuffle(roles)
                    item['boundaries'] = {role: item['boundaries'][role] for role in roles}
                    for n, bc in enumerate(item['boundaries'].values()):
                        bc['zone'] = f'z_{index}_{n}'
                        if item['schema_version'] == 2:
                            bc['zone_id'] = 1000 + n
                    for name, group in spec.get('resolved_entity_groups', {}).items():
                        item['entity_groups'][name] = dict(entity_type=group['entity_type'], roles=group['roles'])
                    source = item['source']
                    source['rel_path'] = 'inputs/geometry/sample_' + str(index) + '_' + source['rel_path'].split('/')[-1]
                    source['sha256'] = f'{rng.getrandbits(256):064x}'
                    size = item['characteristic_length']
                    size.update(value=size['value'] * 1000., unit='mm')
                    rebound, updated = normalize_project(item)
                    self.assertEqual(updated, physical)
                    self.assertNotEqual(binding_digest(spec), binding_digest(rebound))
                    if expected in ('compiled', 'mesh_required'):
                        self.assertEqual(inspect_spec(item)['outcome'], expected)
                    else:
                        with self.assertRaisesRegex(ValueError, '^' + expected + '$'):
                            inspect_spec(item)
