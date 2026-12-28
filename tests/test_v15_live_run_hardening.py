"""v15 unit tests: monitored early-stop suppression, native check_verbosity, audit_run_integrity ok, RAM hint, temp tol."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from omp_platform.jobs.supervision import check_budget
from omp_platform.post.regional_balance import thermal_balance
from omp_platform.store import RunStore, RunStoreError, audit_run_integrity
from pyfluent_mcp_compat.backends.meshing import _set_mesh_check_verbosity
from pyfluent_mcp_compat.backends.monitored import _restore_fluent_early_stop, _suppress_fluent_early_stop


class _FakeSetting:
    def __init__(self, value: bool) -> None:
        self._value = value

    def get_state(self) -> bool:
        return self._value

    def set_state(self, value: bool) -> None:
        self._value = value


class _FakeEqNode:
    def __init__(self, check_conv: bool) -> None:
        self.check_convergence = _FakeSetting(check_conv)
        self.monitor = _FakeSetting(True)


class V15LiveRunHardeningTests(unittest.TestCase):
    def test_suppress_and_restore_fluent_early_stop(self):
        eqs = {
            'continuity': _FakeEqNode(True),
            'x-velocity': _FakeEqNode(True),
            'energy': _FakeEqNode(False),
        }
        session = MagicMock()
        session.settings.solution.monitor.residual.equations = eqs

        suppressed = _suppress_fluent_early_stop(session, ['continuity', 'x-velocity', 'energy'])
        self.assertEqual(suppressed, ['continuity', 'x-velocity'])
        self.assertFalse(eqs['continuity'].check_convergence.get_state())
        self.assertFalse(eqs['x-velocity'].check_convergence.get_state())
        self.assertFalse(eqs['energy'].check_convergence.get_state())

        _restore_fluent_early_stop(session, suppressed)
        self.assertTrue(eqs['continuity'].check_convergence.get_state())
        self.assertTrue(eqs['x-velocity'].check_convergence.get_state())
        # Previously False equation must stay False.
        self.assertFalse(eqs['energy'].check_convergence.get_state())

    def test_all_native_flags_are_preflighted_before_any_mutation(self):
        session = MagicMock()
        eqs = {'a': _FakeEqNode(True), 'b': _FakeEqNode(True)}
        session.settings.solution.monitor.residual.equations = eqs
        with patch.object(eqs['a'].check_convergence, 'set_state') as setter:
            with self.assertRaises(KeyError):
                _suppress_fluent_early_stop(session, ['a', 'missing'])
            eqs['b'].monitor.set_state(False)
            with self.assertRaisesRegex(ValueError, 'unmonitored_equation'):
                _suppress_fluent_early_stop(session, eqs)
            eqs['b'].monitor.set_state(True)
            for invalid in (None, 0, 1, 'false'):
                eqs['b'].check_convergence.set_state(invalid)
                with self.assertRaisesRegex(ValueError, 'unknown_residual_check'):
                    _suppress_fluent_early_stop(session, eqs)
            setter.assert_not_called()

    def test_partial_suppression_and_failed_setter_are_compensated(self):
        session = MagicMock()
        eqs = {'a': _FakeEqNode(True), 'b': _FakeEqNode(True), 'c': _FakeEqNode(False)}
        session.settings.solution.monitor.residual.equations = eqs
        b = eqs['b'].check_convergence
        update = b.set_state

        def interrupted(value):
            update(value)
            if value is False:
                raise RuntimeError('connection lost after mutation')

        for setter, reason in [(interrupted, 'connection lost'), (lambda value: None, 'suppression_unverified')]:
            with patch.object(b, 'set_state', side_effect=setter):
                with self.assertRaisesRegex((RuntimeError, ValueError), reason):
                    _suppress_fluent_early_stop(session, eqs)
            self.assertEqual([v.check_convergence.get_state() for v in eqs.values()], [True, True, False])

    def test_partial_write_preserves_first_error_if_compensation_also_fails(self):
        session = MagicMock()
        eq = _FakeEqNode(True)
        session.settings.solution.monitor.residual.equations = {'a': eq}
        with patch.object(eq.check_convergence, 'set_state', side_effect=[
                ValueError('license_lost'), RuntimeError('disconnected')]) as setter:
            with self.assertRaisesRegex(ValueError, '^license_lost$') as caught:
                _suppress_fluent_early_stop(session, ['a'])
        self.assertEqual([c.args[0] for c in setter.call_args_list], [False, True])
        self.assertEqual(str(caught.exception.__cause__), 'native_residual_restore_failed')

    def test_restore_readback_and_remaining_equations_after_failure(self):
        session = MagicMock()
        eqs = {'a': _FakeEqNode(False), 'b': _FakeEqNode(False)}
        session.settings.solution.monitor.residual.equations = eqs
        with patch.object(eqs['a'].check_convergence, 'set_state', side_effect=KeyError('lost')):
            with self.assertRaisesRegex(RuntimeError, 'restore_failed'):
                _restore_fluent_early_stop(session, ['a', 'b'])
        self.assertIs(eqs['b'].check_convergence.get_state(), True)
        with patch.object(eqs['a'].check_convergence, 'set_state', return_value=None):
            with self.assertRaisesRegex(ValueError, 'restore_unverified'):
                _restore_fluent_early_stop(session, ['a', 'b'])

    def test_set_mesh_check_verbosity_prefers_settings_api(self):
        class _VerbosityNode:
            def __init__(self) -> None:
                self.value = 0

            def set_state(self, val: int) -> None:
                self.value = val

        class _MeshSettings:
            def __init__(self) -> None:
                self.check_verbosity = _VerbosityNode()

        session = MagicMock()
        session.settings.mesh = _MeshSettings()
        _set_mesh_check_verbosity(session, 2)
        self.assertEqual(session.settings.mesh.check_verbosity.value, 2)
        session.tui.mesh.check_verbosity.assert_not_called()

        # Fallback when settings.mesh lacks check_verbosity
        legacy = MagicMock()
        legacy.settings.mesh = object()
        _set_mesh_check_verbosity(legacy, 2)
        legacy.tui.mesh.check_verbosity.assert_called_once_with(2)

    def test_audit_run_integrity_includes_ok_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / 'run-v15'
            store = RunStore(run_dir)
            store.init_run(run_id='run-v15', decision='v15 integrity test')
            res = audit_run_integrity(run_dir)
            self.assertTrue(res['ok'])
            self.assertEqual(res['status'], 'ok')

    def test_regional_balance_high_temp_relative_rounding_tolerance(self):
        contract = {
            'regions': {'hot': {'kind': 'solid', 'material': 'm'}},
            'region_bindings': {'hot': 'hot_z'},
            'boundaries': {'wall': {'kind': 'wall', 'region': 'hot'}},
            'bindings': {'wall': {'zone': 'wall_z'}},
            'interfaces': {},
            'interface_bindings': {},
            'metrics': {'tmax': {'scope': 'region', 'field': 'temperature_k', 'reduction': 'max'}},
            'sources': {},
            'tolerances': {'energy_balance_abs_tol_w': 1e-3},
            'dimension': 2,
        }
        # At T = 3000 K, 1e-11 * 3000 = 3e-8 K slack handles IEEE-754 volume-average rounding.
        sample_ok = {
            'regions': {'hot': {'volume_m3': 0.01, 'min_k': 3000.0, 'max_k': 3000.0, 'volume_average_k': 3000.0 + 2e-8}},
            'boundaries': {'wall_z': {'heat_rate_w': 0.0}},
            'interfaces': {},
            'metrics': {'tmax': 3000.0},
        }
        rep = thermal_balance(contract, sample_ok)
        self.assertEqual(rep['overall_verdict'], 'EVIDENCE-COMPLETE')

        # Real physical inconsistency (1e-4 K above max) must still fail closed.
        sample_bad = {
            **sample_ok,
            'regions': {'hot': {'volume_m3': 0.01, 'min_k': 3000.0, 'max_k': 3000.0, 'volume_average_k': 3000.0 + 1e-4}},
        }
        with self.assertRaisesRegex(ValueError, 'invalid_region_state:hot'):
            thermal_balance(contract, sample_bad)

    def test_check_budget_appends_sp0_rss_hint_for_tight_ram_cap(self):
        fake_proc = MagicMock()
        fake_proc.memory_info.return_value = MagicMock(rss=2_100_000_000)
        fake_proc.children.return_value = []
        with tempfile.TemporaryDirectory() as tmp, \
             patch('omp_platform.jobs.supervision.psutil.Process', return_value=fake_proc):
            with self.assertRaises(RunStoreError) as ctx:
                check_budget(Path(tmp), {'max_ram_gb': 2.0, 'max_wall_seconds': 600}, 1.0)
        self.assertIn('memory_budget_exceeded', str(ctx.exception))
        self.assertIn('Fluent 24.2 SP0 baseline RSS', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
