"""Cross-case controls for rebinding, model switches and geometric measurements."""
import copy
import math
from pathlib import Path
import tempfile
import random
import unittest

from omp_platform.tx.measurements import validate_and_resolve_measurements, measurement_contract, verify_measurement_receipt
from omp_platform.ir import compile_case_graph
from scripts.verify_transfer import inspect_spec
from tests.test_blind_transfer import raw


class CrossCaseTransfer(unittest.TestCase):
    def test_rebinding_units_and_order_in_multiple_dimensions(self):
        for number in (1, 4, 9):
            case = raw(number)
            before = inspect_spec(case)
            case['source'].update(sha256='a' * 64)
            case['boundaries'] = dict(reversed(case['boundaries'].items()))
            for i, boundary in enumerate(case['boundaries'].values()):
                boundary.update(zone=f'z_{50-i}')
            after = inspect_spec(case)
            self.assertNotEqual(before['binding_sha256'], after['binding_sha256'])
            for key in ('physical_sha256', 'stages'):
                self.assertEqual(before[key], after[key])
            length = case['characteristic_length']
            length['unit'] = 'unknown'
            with self.assertRaises(ValueError):
                inspect_spec(case)

    def test_pressure_and_conflicting_bindings(self):
        case = raw(1)
        before = inspect_spec(case)
        case['boundaries']['outlet']['values']['gauge_pressure_pa'] = 2250.
        self.assertNotEqual(before['physical_sha256'], inspect_spec(case)['physical_sha256'])
        first, second, *_ = case['boundaries'].values()
        second['zone'] = first['zone']
        with self.assertRaises(ValueError):
            inspect_spec(case)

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
        drag = dict(kind='force', quantity='drag_coefficient', entity_group='airfoil',
                    zones=['wing'], force_vector=[1., 0.])
        vector = drag['force_vector']
        self.check_geometry(drag, dict(force_vector=vector), [
            dict(force_vector=[-v for v in vector]), dict(force_vector=None), dict(scaled=1),
            dict(force_vector=[*vector, 0.]), dict(force_vector=[float('nan'), vector[1]])])
        geom = dict(moment_axis=[0., 0., 1.], moment_center_m=[.1, 0.])
        moment = dict(kind='force', quantity='moment', entity_group='airfoil', **geom)
        case['measurements'] = {'torque': moment}
        target = dict(moment, zones=['wing'])
        self.check_geometry(target, geom, [dict(moment_axis=[0., 0., -1.]), dict(moment_center_m=[.2, 0.]),
                                           dict(moment_axis=[0., 0., True]), dict(moment_center_m=None)])
        for wrong in (dict(force_vector=[1., 0.]), dict(moment_axis=[1., 0., 0.]), dict(quantity='drag')):
            case['measurements']['torque'] = dict(moment, **wrong)
            with self.assertRaises(ValueError):
                validate_and_resolve_measurements(case['measurements'], dimension=2, boundaries={}, bindings={},
                                                  resolved_entity_groups={'airfoil': {'resolved_zones': ['wing']}})

    def test_plane_shift_or_rotation_invalidates_receipt(self):
        case = raw(9)
        for axis, method in zip('xyz', ('yz-plane', 'zx-plane', 'xy-plane'), strict=True):
            target = dict(kind='surface', plane=dict(axis=axis, position_m=-.125),
                          field='pressure_pa', reduction='area_average', zones=['throat'])
            self.check_geometry(target, dict(method=method, position_m=-.125),
                                [dict(method=None), dict(position_m=.125), dict(position_m=None),
                                 dict(method='xy-plane' if axis != 'z' else 'yz-plane')])

    def test_model_switches_change_equations_and_observables(self):
        for number in (1, 4):
            graph = raw(number)
            graph['execution']['stages'][0]['monitor'] = {}
            policy = inspect_spec(graph)['stages'][0]['monitor']
            self.assertIn('energy', policy['residual_limits'])
            self.assertTrue(policy['observables'])
            if number == 4:
                self.assertIn('ch4', policy['residual_limits'])





class FarfieldRoundoffTests(unittest.TestCase):
    def setUp(self):
        import h5py
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name) / "case.h5"
        self.data = Path(tmp.name) / "data.h5"
        with h5py.File(self.case, "w") as h:
            mesh = h.create_group("meshes/1")
            mesh.attrs["faceCount"] = 5
            t = mesh.create_group("faces/zoneTopology")
            t["name"] = [b"outer;surface;plane"]
            t["zoneType"] = [9, 3, 7]
            t["minId"], t["maxId"], t["c1"] = [1, 4, 5], [3, 4, 5], [0, 0, 0]
        self.spec = dict(schema_version=4, physics=dict(flow=dict(time_mode="steady"), species=dict(enabled=False)),
                         source=dict(dimension=3), execution=dict(stages=[dict(monitor=dict(absolute_tol_kg_s=1e-6))]),
                         expanded_boundaries={"ff": dict(kind="pressure-far-field", zone="outer"),
                                              "body": dict(kind="wall", zone="surface"), "cut": dict(kind="symmetry", zone="plane")},
                         acceptance=dict(relative_tolerances=dict(mass=.001)),
                         reference_values=dict(density_kg_m3=1., velocity_m_s=10., area_m2=1.))
        self.net = 2.**-25
        self.ulp = math.ulp(2.**19 + self.net)
        self.values = [-2.**18, 2.**18, -self.net, 0., 0.]

    def check(self, *, report=None, dtype="f8", ids=True):
        import h5py
        from omp_platform.post.sections import closed_farfield_roundoff, port_flux_check
        with h5py.File(self.data, "w") as h:
            ds = h.create_dataset("results/1/phase-1/faces/SV_FLUX/1", data=self.values, dtype=dtype)
            if ids:
                ds.attrs["minId"], ds.attrs["maxId"] = 1, len(self.values)
        fluxes = {"outer": dict(mass_flow_kg_s=self.net + self.ulp if report is None else report)}
        ports = port_flux_check(self.case, self.data, fluxes)
        result = closed_farfield_roundoff(self.case, self.data, self.spec, ports, fluxes)
        self.assertFalse(ports["outer"]["matches"])
        return result

    def test_one_spacing_is_independently_identified(self):
        proof = self.check()
        self.assertEqual((proof["basis"], proof["delta_kg_s"], proof["other_boundary_faces"]),
                         ("machine_precision_only", proof["gross_ulp_kg_s"], 2))
        self.assertIsNone(self.check(report=math.nextafter(self.net + self.ulp, math.inf)))

    def test_rejects_unsupported_precision_coverage_and_other_boundary_flux(self):
        import numpy as np
        self.assertIsNone(self.check(dtype="f4"))
        self.assertIsNone(self.check(ids=False))
        for bad in (np.nan, 1e-22):
            self.values[-1] = bad
            self.assertIsNone(self.check())
        self.values.pop()
        self.assertIsNone(self.check())

    def test_requires_frozen_steady_reference_and_both_physical_checks(self):
        for target, key, value in (
                (self.spec["physics"]["flow"], "time_mode", "transient"),
                (self.spec["execution"]["stages"][0]["monitor"], "absolute_tol_kg_s", self.ulp),
                (self.spec["expanded_boundaries"]["ff"], "kind", "pressure-outlet"),
                (self.spec["expanded_boundaries"]["body"], "kind", "pressure-far-field"),
                (self.spec["reference_values"], "area_m2", None),
                (self.spec["acceptance"]["relative_tolerances"], "mass", self.net / 10)):
            original = target[key]
            target[key] = value
            self.assertIsNone(self.check())
            target[key] = original

    def test_rejects_zero_sign_reversal_and_one_way_flow(self):
        self.values[2] = -self.ulp / 4
        self.assertIsNone(self.check(report=-self.ulp / 4))
        self.assertIsNone(self.check(report=0.))
        self.values[0] = 0.
        self.values[2] = 0.
        self.assertIsNone(self.check())


class FarFieldReference(unittest.TestCase):
    def setUp(self):
        self.spec = compile_case_graph(raw(1))['spec']
        spec = self.spec
        role, region = next(iter(spec['topology']['regions'].items()))
        spec['characteristic_length'] = dict(value=50., unit='mm')
        spec['source'].update(dimension=3)
        spec.pop('reference_values', None)
        spec['physics']['flow']['operating_pressure_pa'] = 0.
        self.props = spec['materials'][region['material']]['properties']
        self.props.update(density=dict(kind='ideal-gas', molecular_weight_kg_kmol=28.97),
                          specific_heat_j_kg_k=dict(kind='constant', value=1005.))
        self.bc = dict(kind='pressure-far-field', region=role, zone='outer',
                       values=dict(mach=.2, gauge_pressure_pa=100000., temperature_k=300.))
        spec['expanded_boundaries'] = {'outer': self.bc}

    def test_reference_uses_si_length_and_ideal_gas_once_for_split_surface(self):
        from omp_platform.tx.far_field import far_field_mass_flux
        gas = 8314.462618 / 28.97
        speed = .2 * math.sqrt(1005. / (1005. - gas) * gas * 300.)
        scale = 100000. / (gas * 300.) * speed
        self.assertAlmostEqual(far_field_mass_flux(self.spec), scale * .05**2)
        self.spec['source'].update(dimension=2, planar_depth_m=.01)
        self.spec['expanded_boundaries']['second'] = dict(self.bc, zone='other')
        self.assertAlmostEqual(far_field_mass_flux(self.spec), scale * .05 * .01)
        self.spec['expanded_boundaries']['second']['values'] = dict(self.bc['values'], mach=.3)
        with self.assertRaisesRegex(ValueError, 'distinct freestreams'):
            far_field_mass_flux(self.spec)
        self.spec['reference_values'] = dict(area_m2=3., velocity_m_s=5., density_kg_m3=2.)
        self.assertEqual(far_field_mass_flux(self.spec), 30.)
        self.spec['reference_values']['density_kg_m3'] = math.inf
        with self.assertRaises(ValueError):
            far_field_mass_flux(self.spec)

    def test_invalid_gas_or_pressure_cannot_invent_reference(self):
        from omp_platform.tx.far_field import far_field_mass_flux
        for obj, key, value in ((self.bc['values'], 'gauge_pressure_pa', 0.),
                                (self.bc['values'], 'gauge_pressure_pa', {'expression': 'vary'}),
                                (self.props['specific_heat_j_kg_k'], 'value', 100.),
                                (self.props['density'], 'molecular_weight_kg_kmol', None),
                                (self.bc, 'region', 'missing'),
                                (self.spec, 'characteristic_length', None)):
            original = obj[key]
            obj[key] = value
            with self.subTest(field=key), self.assertRaises(ValueError):
                far_field_mass_flux(self.spec)
            obj[key] = original
