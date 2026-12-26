"""An applied setting never qualifies another operation or an entire solution."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.operation_qualification import _keys, _replay
from pyfluent_mcp_compat.profile import capability_matrix
import json


class TestOperationQualification(unittest.TestCase):
    def setUp(self):
        demo = Path(__file__).parents[1] / 'demo/aero-compressible-transient/08-external-compressible-flow'
        self.spec, _ = normalize_project(json.loads((demo / 'spec_dbns_sa_fmg.json').read_bytes()))
        self.obs = {'solver': 'density-based-implicit', 'farfield.mach_number': 0.8}
        for role, bc in self.spec['boundaries'].items():
            self.obs[self.spec['bindings'][role]['zone'] + '.kind'] = bc['kind']
        self.audit = {'phase': 'final_reload', 'observed_setup': self.obs}
        self.receipt = {'methods': {'settings_audit': [self.audit]}}
        self.check = {'verdict': 'FAIL', 'balance': {'overall_verdict': 'FAIL'}, 'ports': {'farfield': {'matches': False}}}

    def test_separate_setup_and_conservation(self):
        expected = ['boundary_pressure_far_field', 'solver_density_based']
        self.assertEqual(_keys(self.spec, self.receipt, self.check), expected)
        self.check['balance']['overall_verdict'] = 'EVIDENCE-COMPLETE'
        self.assertEqual(_keys(self.spec, self.receipt, self.check), expected)
        self.check['verdict'] = 'UNKNOWN'
        self.check['ports']['farfield']['matches'] = True
        self.assertIn('far_field_flux_audit', _keys(self.spec, self.receipt, self.check))
        self.obs['farfield.mach_number'] = float('nan')
        self.assertEqual(_keys(self.spec, self.receipt, self.check), ['solver_density_based'])

    def test_missing_reload_or_authorization(self):
        self.audit['phase'] = 'initial'
        with self.assertRaisesRegex(ValueError, 'missing_reloaded_settings'):
            _keys(self.spec, self.receipt, self.check)
        store = Mock()
        store.get_kv.return_value = {'state': 'completed'}
        store.has_qualification_approval.return_value = False
        with self.assertRaisesRegex(ValueError, 'missing_independent'):
            _replay(store, {})

    def test_dimension_and_discovery_only(self):
        operation = 'solver_density_based'
        row = dict(live_solve=True, readback_verified=True, run_id='solver', tested_utc='2026-01-01')
        profile = dict(pyfluent_version='test', operation_evidence={'reason': 'binding_matched'},
                       verdict='EVIDENCE-COMPLETE', build_id='test')
        with patch('pyfluent_mcp_compat.profile._profile_inspection', return_value=(profile, {(2, operation): row})):
            def read(dim, include=True):
                result = capability_matrix(Path('profile-lock.json'), dimension=dim, mode='solver',
                                           backend_status='available', include_capabilities=include)
                return {op['operation']: op['state'] for op in result['operations']}
            self.assertNotIn(operation, read(2, False))
            self.assertEqual(read(2)[operation], 'verified_live')
            self.assertEqual(read(3)[operation], 'declared_offline')
            self.assertEqual(read(2)['turbulence_spalart_allmaras'], 'declared_offline')
