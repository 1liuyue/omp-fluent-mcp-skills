"""Offline C2 acceptance cases. No solver or transaction executor required."""
from dataclasses import replace
import unittest

import numpy as np

from omp_platform.convergence.spectral import (
    MonitorSeries, TransientPolicy, evaluate_three_spectrum_convergence,
)
from omp_platform.recovery.playbook import (
    Advance, CollectDiagnostics, EnableEquation, ReadbackSettings, RecoveryBudget,
    RecoveryEvent as Event, RecoveryEvidence, RecoveryPhase as Phase, RecoveryPlaybook,
    RestoreBaseline, RestoreCheckpoint, SetAMG, SetCFL, SetPseudoTransient, SetScheme,
    SetURF, SolverBaseline, Stop,
)
from omp_platform.verdicts import Verdict


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.schemes = {"momentum": "second-order-upwind", "energy": "second-order"}
        self.base = SolverBaseline(
            schemes=self.schemes, tolerances={"x-velocity": 1e-3, "energy": 1e-6, "species": 1e-5},
            equations=("x-velocity", "energy", "species"), urf={"momentum": 0.8}, cfl=4.0,
            pseudo_transient=False, amg_settings={"pressure": "default"}, time_step_s=None,
            settings_sha256="a" * 64,
        )
        self.book = RecoveryPlaybook(self.base)
        self.e = RecoveryEvidence(
            residuals={"x-velocity": 1e-4, "energy": 1e-7, "species": 1e-6},
            monitor_values={"outlet": 300.0}, observed_schemes=self.schemes,
            observed_tolerances=self.base.tolerances, observed_equations=self.base.equations,
            settings_sha256=self.base.settings_sha256, checkpoint_id="clean",
        )

    def test_baseline_needs_no_recovery_and_is_frozen(self):
        self.schemes.clear()
        self.assertEqual(self.base.schemes["energy"], "second-order")
        with self.assertRaises(TypeError):
            self.e.observed_tolerances["energy"] = 1
        for event in (Event.STABLE, Event.FINAL_CRITERIA_MET):
            result = self.book.step(event, self.e)
            self.assertEqual((result.phase, result.actions, result.attempts), (Phase.BASELINE, (), 0))

    def test_invalid_frozen_inputs(self):
        with self.assertRaisesRegex(ValueError, "REC_BASELINE_NOT_SECOND_ORDER"):
            replace(self.base, schemes=dict(self.schemes, energy="first-order-upwind"))
        for v in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(tolerance=v), self.assertRaisesRegex(ValueError, "REC_BASELINE_INVALID"):
                replace(self.base, tolerances=dict(self.base.tolerances, energy=v))
        for bad in (dict(max_attempts=-1), dict(worsening_factor=1), dict(final_validation_iterations=0),
                    dict(max_wall_s=float("nan")), dict(max_extra_iterations=True)):
            with self.assertRaises(ValueError):
                RecoveryBudget(**bad)
        with self.assertRaises(ValueError):
            RecoveryPlaybook(self.base, staged_equations=("x-velocity",))

    def test_l1_damping_uses_frozen_values_and_explicit_options(self):
        book = RecoveryPlaybook(self.base, allow_pseudo_transient=True, allow_conservative_amg=True)
        first = book.step(Event.DIVERGED, self.e)
        self.assertEqual(first.phase, Phase.L1_DAMP)
        self.assertEqual(first.actions, (SetURF("momentum", 0.8 * 0.75), SetCFL(2),
                                         SetPseudoTransient(True), SetAMG("pressure", "conservative"), Advance(1)))
        second = first.step(Event.STAGNATED, self.e)
        self.assertIn(SetURF("momentum", 0.4), second.actions)
        self.assertIn(SetCFL(1), second.actions)
        self.assertEqual(first, book.step(Event.DIVERGED, self.e))
        self.assertEqual(book.attempts, 0)

    def restore(self):
        return self.book.step(Event.DIVERGED, self.e).step(Event.STABLE, self.e)

    def verify(self):
        return self.restore().step(Event.READBACK_OK, self.e)

    def test_l1_recovery_requires_readback_and_real_final_solve(self):
        restore = self.restore()
        self.assertEqual(restore.phase, Phase.RESTORE)
        self.assertEqual(restore.actions, (RestoreBaseline(self.base), ReadbackSettings()))
        verify = restore.step(Event.READBACK_OK, self.e)
        self.assertEqual((verify.phase, verify.actions), (Phase.VERIFY_FINAL, (Advance(10),)))
        result = verify.step(Event.FINAL_CRITERIA_MET, replace(self.e, solved_iterations_after_restore=10))
        self.assertEqual((result.phase, result.attempts, result.extra_iterations), (Phase.RECOVERED, 1, 11))
        self.assertFalse(result.actions)
        with self.assertRaisesRegex(ValueError, "REC_TERMINAL"):
            result.step(Event.DIVERGED, self.e)

    def test_l2_rollback_dependency_order_and_final_restore(self):
        book = RecoveryPlaybook(self.base, RecoveryBudget(max_l1_attempts=1, max_extra_iterations=14),
                                staged_equations=("energy", "species"))
        l1 = book.step(Event.STAGNATED, self.e)
        l2 = l1.step(Event.DIVERGED, replace(self.e, checkpoint_id="latest"))
        self.assertEqual(l2.phase, Phase.L2_FIRST_ORDER)
        self.assertEqual(l2.actions, (
            RestoreCheckpoint("latest"), SetScheme("energy", "first-order-upwind"),
            SetScheme("momentum", "first-order-upwind"), EnableEquation("species", False),
            EnableEquation("energy", False), Advance(1),
        ))
        warm = replace(self.e, observed_schemes={k: "first-order-upwind" for k in self.schemes})
        for equation in ("energy", "species"):
            l2 = l2.step(Event.STABLE, warm)
            self.assertEqual(l2.phase, Phase.L2_ENABLE_EQUATIONS)
            self.assertEqual(l2.actions, (EnableEquation(equation), Advance(1)))
        restore = l2.step(Event.STABLE, warm)
        self.assertEqual(restore.actions, (RestoreBaseline(self.base), ReadbackSettings()))
        verify = restore.step(Event.READBACK_OK, self.e)
        self.assertEqual(verify.actions, (Advance(10),))
        result = verify.step(Event.FINAL_CRITERIA_MET, replace(self.e, solved_iterations_after_restore=10))
        self.assertEqual((result.phase, result.attempts, result.extra_iterations), (Phase.RECOVERED, 2, 14))

    def test_accuracy_attacks_on_both_readbacks(self):
        for reason, fields in (
            ("FINAL_SCHEME_DOWNGRADED", dict(observed_schemes={k: "first-order" for k in self.schemes})),
            ("FINAL_SCHEME_DOWNGRADED", dict(observed_schemes=dict(self.schemes, energy="first-order-upwind"))),
            ("TOLERANCE_RELAXED", dict(observed_tolerances={k: 2*v for k, v in self.base.tolerances.items()})),
            ("TOLERANCE_RELAXED", dict(observed_tolerances=dict(self.base.tolerances, energy=1.01e-6))),
            ("REC_RESTORE_MISMATCH", dict(settings_sha256="b"*64)),
            ("REC_RESTORE_MISMATCH", dict(observed_equations=("x-velocity",))),
            ("REC_RESTORE_MISMATCH", dict(observed_schemes={"energy": "second-order"})),
            ("REC_RESTORE_MISMATCH", dict(observed_tolerances={})),
        ):
            for state, event, n in ((self.restore(), Event.READBACK_OK, 0),
                                    (self.verify(), Event.FINAL_CRITERIA_MET, 10)):
                with self.subTest(event=event, fields=fields):
                    blocked = state.step(event, replace(self.e, solved_iterations_after_restore=n, **fields))
                    self.assertEqual((blocked.phase, blocked.reason), (Phase.L3_DIAGNOSE, reason))
                    self.assertEqual(blocked.actions, (CollectDiagnostics(),))

    def test_final_event_cannot_replace_evidence_or_skip_steps(self):
        solved = replace(self.e, solved_iterations_after_restore=10)
        for state, evidence in (
            (self.restore(), solved), (self.verify(), self.e),
            (self.verify(), replace(solved, solved_iterations_after_restore=9)),
            (self.verify(), replace(solved, solved_iterations_after_restore=11)),
            (self.verify(), replace(solved, residuals={})),
            (self.verify(), replace(solved, residuals=dict(self.e.residuals, energy=2e-6))),
        ):
            blocked = state.step(Event.FINAL_CRITERIA_MET, evidence)
            self.assertEqual(blocked.reason, "FINAL_ACCURACY_UNVERIFIED")
        self.assertEqual(self.restore().step(Event.READBACK_OK, solved).phase, Phase.L3_DIAGNOSE)
        self.assertEqual(self.restore().step(Event.READBACK_MISMATCH, self.e).reason, "REC_RESTORE_MISMATCH")

    def test_warmup_cannot_continue_under_relaxed_tolerances(self):
        book = RecoveryPlaybook(self.base, RecoveryBudget(max_l1_attempts=0), staged_equations=("energy",))
        warm = book.step(Event.STAGNATED, self.e)
        relaxed = replace(self.e, observed_tolerances=dict(self.base.tolerances, energy=1e-3))
        rejected = warm.step(Event.STABLE, relaxed)
        self.assertEqual((rejected.phase, rejected.reason), (Phase.L3_DIAGNOSE, "TOLERANCE_RELAXED"))
        self.assertEqual(rejected.actions, (CollectDiagnostics(),))

    def test_failure_after_final_advance_cannot_reuse_spent_iterations(self):
        book = RecoveryPlaybook(self.base, RecoveryBudget(max_extra_iterations=20))
        verify = book.step(Event.DIVERGED, self.e).step(Event.STABLE, self.e).step(Event.READBACK_OK, self.e)
        retry = verify.step(Event.STAGNATED, replace(self.e, solved_iterations_after_restore=10))
        self.assertEqual((retry.phase, retry.extra_iterations), (Phase.L3_DIAGNOSE, 11))

    def test_zero_and_insufficient_iteration_budget_do_not_authorize_warmup(self):
        for budget in (RecoveryBudget(max_attempts=0), RecoveryBudget(max_extra_iterations=10),
                       RecoveryBudget(max_l1_attempts=0, max_extra_iterations=11)):
            book = RecoveryPlaybook(self.base, budget, staged_equations=("energy",))
            result = book.step(Event.DIVERGED, self.e)
            self.assertEqual((result.phase, result.attempts, result.history),
                             (Phase.L3_DIAGNOSE, 0, (CollectDiagnostics(),)))

    def test_global_attempt_limit_survives_l2(self):
        book = RecoveryPlaybook(self.base, RecoveryBudget(max_attempts=2, max_l1_attempts=1, max_l2_attempts=3))
        for phase in (Phase.L1_DAMP, Phase.L2_FIRST_ORDER, Phase.L3_DIAGNOSE):
            book = book.step(Event.DIVERGED, self.e)
            self.assertEqual(book.phase, phase)
        self.assertEqual((book.attempts, book.reason), (2, "REC_ATTEMPTS_EXHAUSTED"))

    def test_missing_checkpoint_wall_limit_and_executor_failure(self):
        book = RecoveryPlaybook(self.base, RecoveryBudget(max_l1_attempts=0))
        self.assertEqual(book.step(Event.DIVERGED, replace(self.e, checkpoint_id=None)).reason,
                         "REC_CHECKPOINT_MISSING")
        for event in (Event.ACTION_FAILED, Event.BUDGET_EXHAUSTED):
            self.assertEqual(book.step(event, self.e).phase, Phase.L3_DIAGNOSE)
        active = book.step(Event.DIVERGED, replace(self.e, elapsed_wall_s=2))
        for time in (1, 600, float("inf")):
            self.assertEqual(active.step(Event.STABLE, replace(self.e, elapsed_wall_s=time)).reason,
                             "REC_BUDGET_EXHAUSTED")

    def test_individual_worsening_despite_falling_total_and_reset_on_improvement(self):
        def fault(book, flow, energy):
            return book.step(Event.DIVERGED, replace(self.e, residuals={"x-velocity": flow, "energy": energy}))
        first = fault(self.book, 100, 1)
        second = fault(first, 50, 2)
        stopped = fault(second, 10, 3)
        self.assertEqual((stopped.phase, stopped.reason), (Phase.L3_DIAGNOSE, "REC_RESIDUAL_WORSENING"))
        improved = fault(second, 10, 1.5)
        self.assertEqual(improved.phase, Phase.L2_FIRST_ORDER)
        self.assertEqual(improved.step(Event.STABLE, replace(self.e, residuals={"energy": 2})).phase,
                         Phase.RESTORE)

    def test_nonfinite_evidence_stops_immediately(self):
        for bad in (float("nan"), float("inf"), -float("inf"), -1):
            result = self.book.step(Event.DIVERGED, replace(self.e, residuals={"energy": bad}))
            self.assertEqual((result.phase, result.attempts), (Phase.L3_DIAGNOSE, 0))
        bad_monitor = replace(self.e, monitor_values={"outlet": float("nan")})
        self.assertEqual(self.verify().step(Event.FINAL_CRITERIA_MET, bad_monitor).reason, "REC_INVALID_MONITOR")

    def test_diagnosis_preserves_first_location_and_history(self):
        xyz = (1.25, -3.0, 2.1)
        l1 = self.book.step(Event.DIVERGED, replace(self.e, divergence_xyz=xyz))
        diag = l1.step(Event.ACTION_FAILED, replace(self.e, divergence_xyz=(5., 5., 5.)))
        stopped = diag.step(Event.STABLE, RecoveryEvidence(worst_cell_id="42", worst_cell_zone="fluid",
                                                         worst_cell_quality=0.004))
        self.assertEqual((stopped.phase, stopped.actions), (Phase.STOPPED, (Stop("REC_ACTION_FAILED"),)))
        self.assertEqual(stopped.history, l1.actions + (CollectDiagnostics(),) + stopped.actions)
        d = stopped.diagnostics
        self.assertEqual((d.divergence_xyz, d.worst_cell_id, d.worst_cell_zone, d.worst_cell_quality,
                          d.checkpoint_id, d.location_status), (xyz, "42", "fluid", 0.004, "clean", "LOCATED"))
        for event in Event:
            with self.assertRaisesRegex(ValueError, "REC_TERMINAL"):
                stopped.step(event, self.e)

    def test_unknown_location_never_invents_coordinates_or_id(self):
        diag = self.book.step(Event.BUDGET_EXHAUSTED, RecoveryEvidence(divergence_xyz=(1., 2., float("nan"))))
        result = diag.step(Event.ACTION_FAILED, RecoveryEvidence())
        self.assertEqual(result.phase, Phase.STOPPED)
        d = result.diagnostics
        self.assertEqual((d.location_status, d.location_verdict), ("LOCATION_UNAVAILABLE", Verdict.UNKNOWN.value))
        self.assertIsNone(d.divergence_xyz)
        self.assertIsNone(d.worst_cell_id)


class ThreeSpectrumTests(unittest.TestCase):
    def setUp(self):
        self.t = 0.01 * np.arange(1000)
        self.wave = np.sin(2 * np.pi * 5 * self.t)
        self.x = 10 + self.wave
        self.s = MonitorSeries("x", self.t, self.x, 1, source_sha256="f" * 64)
        self.policy = TransientPolicy(2, 7.9, ("x",), (2, 12), {"x": 0.1})

    def evaluate(self, *series, start=0, end=9.99, **policy):
        return evaluate_three_spectrum_convergence(
            series or [self.s], replace(self.policy, **policy), accepted_start_s=start, accepted_end_s=end,
        )

    def rejected(self, reason, *series, **kwargs):
        result = self.evaluate(*series, **kwargs)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["verdict"], Verdict.UNKNOWN.value)
        return result

    def test_periodic_reference(self):
        result = self.evaluate()
        self.assertTrue(result["eligible"])
        self.assertEqual(result["regime"], "periodic_stationary")
        self.assertEqual(result["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        self.assertTrue(all(result[k]["met"] for k in ("duration", "half_window", "fft_period")))
        self.assertEqual(result["duration"], dict(met=True, start_s=2., end_s=9.99, span_s=7.99))
        m = result["metrics"]["x"]
        self.assertEqual(m["samples_per_half"], (400, 400))
        for peak in m["fft_period"]["peaks"]:
            self.assertAlmostEqual(peak["frequency_hz"], 5)
            self.assertAlmostEqual(peak["period_s"], 0.2)
            self.assertAlmostEqual(peak["amplitude"], 1, places=4)
            self.assertEqual(peak["cycles"], 20)
            self.assertAlmostEqual(peak["resolution_hz"], 0.25)
            self.assertGreaterEqual(peak["peak_power_ratio"], 5)

    def test_burn_in_never_counts_for_duration_or_statistics(self):
        self.rejected("TR_BURN_IN_PENDING", end=1.99)
        polluted = self.x.copy()
        polluted[self.t < 2] = 1e9
        result = self.evaluate(replace(self.s, values=polluted))
        self.assertTrue(result["eligible"])
        self.assertEqual(result["metrics"], self.evaluate()["metrics"])
        short = self.rejected("TR_DURATION_INSUFFICIENT", min_physical_time_s=8)
        self.assertFalse(short["duration"]["met"])
        self.assertTrue(short["half_window"]["met"] and short["fft_period"]["met"])
        later = self.rejected("TR_DURATION_INSUFFICIENT", start=4)
        self.assertAlmostEqual(later["duration"]["span_s"], 5.99)

    def test_real_sample_boundary_no_padding(self):
        self.rejected("TR_INSUFFICIENT_SAMPLES", end=9.98, min_samples_per_half=400)
        self.assertTrue(self.evaluate(min_samples_per_half=400)["eligible"])
        # Also check 399 vs 400 total observations, with 200 required per half.
        limits = dict(min_samples_per_half=200, frequency_relative_tol=0.1, min_physical_time_s=3.9)
        self.rejected("TR_INSUFFICIENT_SAMPLES", end=5.98, **limits)
        self.assertTrue(self.evaluate(end=5.99, **limits)["eligible"])

    def test_bad_clock_and_jitter(self):
        for time in (self.t[15], self.t[14]):
            times = self.t.copy()
            times[16] = time
            self.rejected("TR_INVALID_TIME_AXIS", replace(self.s, times_s=times))
        times = self.t.copy()
        times[1::2] -= 0.005
        self.rejected("TR_SAMPLING_IRREGULAR", replace(self.s, times_s=times), end=times[-1])
        times = self.t.copy()
        times[500] += 0.000005
        self.assertTrue(self.evaluate(replace(self.s, times_s=times))["eligible"])

    def test_time_weighting_uses_physical_midpoint_even_between_samples(self):
        times = self.t.copy()
        times[400] += 0.000005
        result = self.evaluate(replace(self.s, times_s=times, values=times))
        stats = result["metrics"]["x"]["half_window"]
        # Integral of a linear ramp divided by each half's duration.
        self.assertAlmostEqual(stats["means"][0], 3.9975, places=12)
        self.assertAlmostEqual(stats["means"][1], 7.9925, places=12)

    def test_nonfinite_anywhere_even_before_burn_in(self):
        for index in (4, 568):
            for bad in (np.nan, np.inf, -np.inf):
                for field in ("values", "times_s"):
                    data = list(getattr(self.s, field))
                    data[index] = bad
                    self.rejected("TR_NONFINITE_SIGNAL", replace(self.s, **{field: data}))

    def test_growth_with_constant_frequency_fails_fft_independently(self):
        growth = replace(self.s, values=10 + (1 + 0.2 * self.t) * self.wave)
        result = self.rejected("TR_FFT_INSUFFICIENT", growth, rms_relative_tol=0.5)
        self.assertTrue(result["half_window"]["met"])
        fft = result["metrics"]["x"]["fft_period"]
        self.assertAlmostEqual(fft["frequency_drift"], 0)
        self.assertGreater(fft["amplitude_drift"], 0.30)
        self.assertFalse(fft["met"])

    def test_decay_mean_drift_and_chirp(self):
        decay = replace(self.s, values=10 + np.exp(-0.1 * self.t) * self.wave)
        result = self.rejected("TR_HALF_WINDOW_DRIFT", decay)
        self.assertGreater(result["metrics"]["x"]["half_window"]["rms_drift"], 0.3)
        self.assertFalse(result["fft_period"]["met"])
        drift = replace(self.s, values=self.x + 0.2 * self.t)
        result = self.rejected("TR_HALF_WINDOW_DRIFT", drift)
        self.assertGreater(result["metrics"]["x"]["half_window"]["mean_drift"], 0.02)
        self.assertTrue(result["fft_period"]["met"])
        chirp = replace(self.s, values=10 + np.sin(2 * np.pi * (5*self.t + 0.2*self.t**2)))
        result = self.rejected("TR_FFT_INSUFFICIENT", chirp)
        fft = result["metrics"]["x"]["fft_period"]
        self.assertGreater(fft["frequency_drift"], 0.05)
        self.assertGreater(fft["period_drift"], 0.05)

    def test_band_nyquist_cycles_resolution_and_peak_strength(self):
        for policy in (dict(expected_frequency_band_hz=(2, 50)), dict(expected_frequency_band_hz=(6, 10)),
                       dict(min_cycles_per_half=21), dict(frequency_relative_tol=0.049),
                       dict(min_peak_power_ratio=1000)):
            with self.subTest(policy=policy):
                result = self.rejected("TR_FFT_INSUFFICIENT", **policy)
                self.assertTrue(result["duration"]["met"] and result["half_window"]["met"])

    def test_zero_mean_and_static_constant(self):
        self.assertTrue(self.evaluate(replace(self.s, values=self.wave))["eligible"])
        for value in (0., 10.):
            constant = replace(self.s, values=np.full_like(self.t, value))
            result = self.rejected("TR_FFT_INSUFFICIENT", constant)
            self.assertEqual(result["regime"], "static_constant")
            self.assertEqual(result["metrics"]["x"]["half_window"]["rms"], (0., 0.))
            self.assertTrue(self.evaluate(constant, mode="stationary")["eligible"])

    def test_every_monitor_must_converge_now_on_the_same_window(self):
        others = [replace(self.s, monitor_id=k) for k in ("y", "z")]
        options = dict(monitor_ids=("x", "y", "z"), absolute_scales={"x": 1, "y": 1, "z": 1})
        self.assertTrue(self.evaluate(self.s, *others, **options)["eligible"])
        drifting = replace(others[1], values=self.x + 0.2 * self.t)
        self.rejected("TR_HALF_WINDOW_DRIFT", self.s, others[0], drifting, **options)
        self.rejected("TR_MISSING_MONITOR", self.s, others[0], **options)
        self.rejected("TR_EPOCH_MISMATCH", self.s, others[0], replace(others[1], accepted_epoch=2), **options)
        partial = replace(others[1], values=self.x[:-1], times_s=self.t[:-1])
        self.rejected("TR_WINDOW_INCOMPLETE", self.s, others[0], partial, **options)

    def test_warmup_restart_and_spliced_history(self):
        self.rejected("TR_RECOVERY_WARMUP", replace(self.s, from_recovery_warmup=True))
        self.rejected("TR_DISCONTINUOUS", replace(self.s, continuous_from_start=False))
        self.rejected("TR_DUPLICATE_MONITOR", self.s, replace(self.s, accepted_epoch=2))
        self.rejected("TR_INVALID_EPOCH", replace(self.s, accepted_epoch=(1, 2)))
        self.rejected("TR_INVALID_SOURCE", replace(self.s, source_sha256=""))

    def test_policy_requires_finite_scales_and_nonempty_monitors(self):
        for bad in (dict(absolute_scales={}), dict(absolute_scales={"x": 0}), dict(monitor_ids=()),
                    dict(sampling_jitter_tol=np.nan), dict(expected_frequency_band_hz=(10, 5))):
            with self.assertRaisesRegex(ValueError, "TR_INVALID_POLICY"):
                replace(self.policy, **bad)
