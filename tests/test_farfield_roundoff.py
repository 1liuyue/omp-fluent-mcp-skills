"""Independent binary64 cancellation check for a closed, two-way pressure far field."""
import math
from pathlib import Path
import tempfile
import unittest

import h5py
import numpy as np

from omp_platform.post.sections import closed_farfield_roundoff, port_flux_check


class FarfieldRoundoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name) / 'case.h5'
        self.data = Path(tmp.name) / 'data.h5'
        with h5py.File(self.case, 'w') as h:
            mesh = h.create_group('meshes/1')
            mesh.attrs['faceCount'] = 5
            t = mesh.create_group('faces/zoneTopology')
            t['name'] = [b'outer;surface;plane']
            t['zoneType'] = [9, 3, 7]
            t['minId'], t['maxId'], t['c1'] = [1, 4, 5], [3, 4, 5], [0, 0, 0]
        self.spec = dict(schema_version=2, physics=dict(time_mode='steady'),
                         solution=dict(stages=[dict(monitor=dict(absolute_tol_kg_s=1e-6))]),
                         boundaries={'ff': dict(kind='pressure-far-field'), 'body': dict(kind='wall'),
                                     'cut': dict(kind='symmetry')},
                         bindings={'ff': dict(zone='outer'), 'body': dict(zone='surface'), 'cut': dict(zone='plane')},
                         tolerances=dict(mass_balance_rel_tol=.001),
                         reference_values=dict(density_kg_m3=1., velocity_m_s=10., area_m2=1.))
        self.net = 2.**-25
        self.ulp = math.ulp(2.**19 + self.net)
        self.values = [-2.**18, 2.**18, -self.net, 0., 0.]

    def check(self, *, report=None, dtype='f8', ids=True):
        with h5py.File(self.data, 'w') as h:
            ds = h.create_dataset('results/1/phase-1/faces/SV_FLUX/1', data=self.values, dtype=dtype)
            if ids:
                ds.attrs['minId'], ds.attrs['maxId'] = 1, len(self.values)
        fluxes = {'outer': dict(mass_flow_kg_s=self.net + self.ulp if report is None else report)}
        ports = port_flux_check(self.case, self.data, fluxes)
        result = closed_farfield_roundoff(self.case, self.data, self.spec, ports, fluxes)
        self.assertFalse(ports['outer']['matches'])
        return result

    def test_one_spacing_is_independently_identified(self):
        proof = self.check()
        self.assertEqual(proof['basis'], 'machine_precision_only')
        self.assertEqual(proof['delta_kg_s'], proof['gross_ulp_kg_s'])
        self.assertEqual(proof['other_boundary_faces'], 2)
        self.assertIsNone(self.check(report=math.nextafter(self.net + self.ulp, math.inf)))

    def test_rejects_unsupported_precision_coverage_and_other_boundary_flux(self):
        self.assertIsNone(self.check(dtype='f4'))
        self.assertIsNone(self.check(ids=False))
        for bad in (np.nan, 1e-22):
            self.values[-1] = bad
            self.assertIsNone(self.check())
        self.values.pop()
        self.assertIsNone(self.check())

    def test_requires_frozen_steady_reference_and_both_physical_checks(self):
        for target, key, value in (
                (self.spec['physics'], 'time_mode', 'transient'),
                (self.spec['solution']['stages'][0]['monitor'], 'absolute_tol_kg_s', self.ulp),
                (self.spec['boundaries']['ff'], 'kind', 'pressure-outlet'),
                (self.spec['boundaries']['body'], 'kind', 'pressure-far-field'),
                (self.spec['reference_values'], 'area_m2', None),
                (self.spec['tolerances'], 'mass_balance_rel_tol', self.net / 10)):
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
