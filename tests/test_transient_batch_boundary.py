"""Transient iteration continuity across physical steps and transcript boundaries."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from omp_platform.post.solve_evidence import _replay_transient_batch
from omp_platform.post.trn_parser import parse_transient_trn
from tests.test_b5_stages import RecordingControl, run_transient_stage


HEADER = "iter continuity energy time/iter\n"
LIMITS = {"continuity": 1e-3, "energy": 1e-6}
CFG = {"time_step_s": .1, "iterations": 2}


def terminal(i):
    return dict(iter=i, columns=list(LIMITS), values={"continuity": 1e-4, "energy": 1e-7})


def step(i, number):
    return (f" {i} 1e-4 1e-7 0:00:01 1\n! {i} solution is converged\n"
            f"Flow time = {number/10}s, time step = {number}\n")


class TransientBatchBoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "second.trn"
        self.row = dict(step_count=1, inner_iterations=1, flow_time_s=.2, last_residuals=terminal(41),
                        all_inner_converged=True, unconverged_steps=[])

    def replay(self, text, **overrides):
        self.path.write_text(HEADER + text, encoding="utf-8")
        return _replay_transient_batch(self.path, self.row | overrides, CFG, LIMITS, previous_step=1,
                                       previous_residuals=terminal(40), rejected=[])

    def test_echo_residuals_and_number_must_match_previous_batch(self):
        echo = " 40 1e-4 1e-7 0:00:00 2\n! 40 solution is converged\n"
        self.assertEqual(self.replay(echo + step(41, 2), repeated_initial_rows=1), 2)
        for altered in (echo.replace("1e-7", "2e-7"), echo.replace("40", "39")):
            with self.subTest(echo=altered), self.assertRaisesRegex(ValueError, "inconsistent_iteration_echo"):
                self.replay(altered + step(41, 2))
        for count in (0, True, None):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "echo_count_mismatch"):
                self.replay(echo + step(41, 2), repeated_initial_rows=count)

    def test_no_echo_still_requires_continuity_and_allows_legacy_missing_counts(self):
        self.assertEqual(self.replay(step(41, 2)), 2)
        self.assertEqual(self.replay(step(41, 2), repeated_initial_rows=0), 2)
        with self.assertRaisesRegex(ValueError, "echo_count_mismatch"):
            self.replay(step(41, 2), repeated_initial_rows=1)
        for first, last in ((40, 42), (42, 43), (41, 43), (41, 41)):
            with self.subTest(first=first, last=last), self.assertRaisesRegex(ValueError, "iteration_sequence"):
                self.replay(step(first, 2) + step(last, 3), step_count=2, inner_iterations=2,
                            flow_time_s=.3, last_residuals=terminal(last))

    def test_previous_terminal_cannot_supply_new_work(self):
        self.path.write_text(HEADER + " 40 1e-4 1e-7 0:00:00 2\n! 40 solution is converged\n")
        parsed = parse_transient_trn(self.path, max_iter_per_step=2, previous_residuals=terminal(40))
        self.assertIsNone(parsed["last_coupled_residuals"])
        self.assertEqual(parsed["residual_row_count"], 0)
        self.assertFalse(parsed["all_steps_converged"])
        self.assertIn("echo_without_new_iteration", parsed["iteration_evidence_errors"])
        self.path.write_text(HEADER + step(42, 2))
        parsed = parse_transient_trn(self.path, previous_residuals=terminal(40))
        self.assertIn("iteration_sequence_mismatch", parsed["iteration_evidence_errors"])

    def test_runner_blocks_inconsistent_second_batch_before_publication(self):
        for reason, second in (
            ("inconsistent_iteration_echo", " 40 1e-4 2e-7 0:00:00 2\n" + step(41, 2)),
            ("iteration_sequence_mismatch", step(40, 2)),
        ):
            run = self.path.parent / reason
            rows = iter((step(40, 1), second))
            guard = RecordingControl()
            session = MagicMock()
            session.application_runtime.is_solution_data_available.return_value = True
            session.settings.solution.run_calculation.transient_controls.time_step_size.get_state.return_value = .1
            session.rp_vars.side_effect = [0., .1, .2]
            session.settings.file.start_transcript.side_effect = lambda file_name: Path(file_name).write_text(
                HEADER + next(rows), encoding="utf-8")
            reports = session.settings.solution.report_definitions
            report = reports.surface.create.return_value
            report.report_type.get_state.return_value = "surface-massflowrate"
            report.surface_names.get_state.return_value = ["inlet"]
            reports.compute.return_value = [{"omp_surface_0": [1.]}]
            settings = dict(physics={"energy": False}, material={}, residual_criteria=LIMITS,
                            conditions={"inlet": {"kind": "pressure-inlet"}})
            with (self.subTest(reason=reason),
                  self.assertRaisesRegex(ValueError, "invalid_transient_iteration_evidence:" + reason)):
                run_transient_stage(
                    None, session, dict(CFG, steps=2, batch_time_steps=1),
                    settings, 0, guard, {}, [], run_dir=run)
            self.assertEqual([sample["flow_time_s"] for sample in guard.published], [.1])
            self.assertEqual(len((run / "solve/time_history.jsonl").read_text().splitlines()), 1)


from types import SimpleNamespace
from pyfluent_mcp_compat.universal import _fluid_inventory_check


class Value:
    def __init__(self, value):
        self.value = value

    def get_state(self):
        return self.value

    def set_state(self, value):
        self.value = value

    def allowed_values(self):
        return ["yz-plane", "surface-areaavg", "surface-massflowrate"]


class Collection(dict):
    def get_object_names(self):
        return list(self)

    def create(self, name):
        self[name] = SimpleNamespace(method=Value(None), x=Value(None), report_type=Value(None),
                                     field=Value(None), surface_names=Value([]))


class TransientVerification(unittest.TestCase):
    def test_time_marker_after_residuals(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dual.trn"
            path.write_text("  iter continuity x-velocity y-velocity time/iter\n" + "".join(
                f" {i} 1e-4 1e-5 1e-6 0:00:01 5\n! {i} solution is converged\n"
                f"Flow time = {i * .1}s, time step = {i}\n" for i in range(1, 4)))
            parsed = parse_transient_trn(path)
            self.assertEqual([s["inner_iterations"] for s in parsed["steps"]], [1, 1, 1])
            self.assertTrue(parsed["all_steps_converged"])

    def test_sp0_reprints_last_residual_at_full_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "continuation.trn"
            path.write_text("".join(
                "  iter continuity x-velocity y-velocity time/iter\n"
                f" {i-1} 1e-3 1e-5 1e-6 0:00:01 1\n"
                f" {i} 1e-3 1e-5 1e-6 0:00:01 0\n"
                f"Flow time = {i * .1}s, time step = {i}\n" for i in (5, 6, 7)))
            parsed = parse_transient_trn(path, max_iter_per_step=1)
            self.assertEqual(parsed["repeated_initial_rows"], 3)
            self.assertEqual(parsed["residual_row_count"], 3)
            self.assertEqual(parsed["unconverged_steps"], [5, 6, 7])

    def test_restart_echo_does_not_certify_a_later_unconverged_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "restart.trn"
            rows = (" iter continuity energy time/iter\n"
                    " 17 1e-7 1e-8 0:00:00 2\n! 17 solution is converged\n"
                    " 18 1e-7 1e-8 0:00:00 1\n! 18 solution is converged\n"
                    " 19 1e1 2e1 0:00:00 0\n")
            for notice in ("", "! 18 solution is converged\n", "! 19 solution is converged\n"):
                path.write_text(rows + notice + "Flow time = 0.01s, time step = 7\n")
                parsed = parse_transient_trn(path, max_iter_per_step=2)
                self.assertEqual(parsed["repeated_initial_rows"], 1)
                self.assertEqual(parsed["all_steps_converged"], notice.startswith("! 19"))
                self.assertEqual(parsed["steps"][0]["last_iter"], 19)
                if not notice:
                    with self.assertRaisesRegex(ValueError, "replay_mismatch"):
                        _replay_transient_batch(
                            path, {"all_inner_converged": True}, {"iterations": 2},
                            limits={"continuity": 1e-5, "energy": 1e-6},
                        )

    def test_damaged_rows_cannot_certify_an_early_inner_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"bad.trn"
            head = "iter continuity energy time/iter\n"
            row = " 18 1e-5 1e-5 0:00:01 1\n! 18 solution is converged\n"
            echo = " 17 1e-5 1e-5 0:00:01 2\n"
            end = "Flow time = 0.01s, time step = 1\n"
            for bad, reason in (
                (row+" 19 1e-5 BAD 0:00:01 0\n", "invalid_residual_row"),
                (row+" 19 1e-5\n", "incomplete_iteration_row"),
                (row+" ??? 1e-5 1e-5 0:00:01 0\n", "incomplete_iteration_row"),
                (row.replace("01 1", "01 0"), "iteration_budget_mismatch"),
                (row+" 19 1e-5 1e-5 0:00:01 1\n! 19 solution is converged\n", "iteration_budget_mismatch"),
                (row+" 21 1e-5 1e-5 0:00:01 0\n! 21 solution is converged\n", "iteration_sequence_mismatch"),
                (echo.replace("17", "15")+row, "iteration_sequence_mismatch"),
                (echo+echo+row, "inconsistent_iteration_echo"),
                (echo, "echo_without_new_iteration"),
                (head.replace("energy", "continuity")+row, "duplicate_residual_column"),
            ):
                path.write_text(head+bad+end)
                parsed = parse_transient_trn(path, max_iter_per_step=2)
                with self.subTest(reason=reason, bad=bad):
                    self.assertIn(reason, parsed["iteration_evidence_errors"])
                    self.assertFalse(parsed["all_steps_converged"])
                    self.assertFalse(parsed["divergence_flags"])
                    with self.assertRaisesRegex(ValueError, "invalid_transient_iteration_evidence"):
                        _replay_transient_batch(path, {}, {"iterations": 2}, rejected=[])

    def test_sp0_echo_must_match_previous_row_and_countdown_is_not_an_iteration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"echo.trn"
            first = ("iter continuity energy time/iter\n"
                     " 18 1e-5 1e-5 0:00:01 1\n! 18 solution is converged\n"
                     "Flow time = 0.01s, time step = 1\n1 more time step\n")
            last = (" 19 1e-5 1e-5 0:00:01 1\n! 19 solution is converged\n"
                    "Flow time = 0.02s, time step = 2\n")
            for value in ("1e-5", "1e-3"):
                path.write_text(first+f" 18 {value} 1e-5 0:00:01 2\n! 18 solution is converged\n"+last)
                parsed = parse_transient_trn(path, max_iter_per_step=2)
                self.assertEqual(parsed["all_steps_converged"], value == "1e-5")
                self.assertEqual(parsed["residual_row_count"], 2)
                self.assertEqual(parsed["repeated_initial_rows"], 1)
                self.assertEqual(parsed["iteration_evidence_errors"],
                                 [] if value == "1e-5" else ["inconsistent_iteration_echo"])

    def test_inventory_probe_cross_checks_total_energy_on_the_fluid_only(self):
        fluid = Collection(gas=object())
        setup = SimpleNamespace(cell_zone_conditions=SimpleNamespace(fluid=fluid),
                                models=SimpleNamespace(energy=SimpleNamespace(enabled=Value(True))))
        fields = {"Density": 2., "Density * SpecificTotalEnthalpy": 10., "AbsolutePressure": 4.,
                  "Density * SpecificTotalEnthalpy - AbsolutePressure": 6., "1": 1.5}
        calls = []

        def integral(*, expression, locations):
            calls.append(locations)
            return fields[expression]

        session = SimpleNamespace(settings=SimpleNamespace(setup=setup),
                                  fields=SimpleNamespace(reduction=SimpleNamespace(volume_integral=integral)))
        result = _fluid_inventory_check(session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["inventory"]["energy_j"], 6.)
        self.assertEqual(calls, [[fluid["gas"]]] * 5)
        fields["AbsolutePressure"] = 3.
        self.assertEqual(_fluid_inventory_check(session)["status"], "unavailable")
        del fields["AbsolutePressure"]
        self.assertEqual(_fluid_inventory_check(session)["status"], "unavailable")
        setup.models.energy.enabled = Value(False)
        self.assertEqual(_fluid_inventory_check(session)["inventory"], {"mass_kg": 2., "volume_m3": 1.5})


import math
from omp_platform.convergence.transient import TransientSample, compute_time_series_stats
from omp_platform.verdicts import Verdict


class TestWave3MultistageTransient(unittest.TestCase):
    def test_parse_transient_trn_steps_convergence_and_faults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            trn = tmp_path / "dual_time.trn"
            trn.write_text(
                "\n".join(
                    [
                        "  iter  continuity  x-velocity  y-velocity  time/iter",
                        "Flow time = 0.005000s, time step = 1",
                        "     1  1.2000e-02  3.4000e-03  2.1000e-03  0:00:01  19",
                        "     2  8.0000e-05  1.1000e-05  9.0000e-06  0:00:01  18",
                        "! 2 solution is converged",
                        "Flow time = 0.010000s, time step = 2",
                        "     3  5.0000e-03  1.0000e-03  8.0000e-04  0:00:01  19",
                        "     4  4.0000e-03  9.0000e-04  7.0000e-04  0:00:01  18",
                        "Flow time = 0.015000s, time step = 3",
                        "     5  5.0000e-05  1.0000e-05  8.0000e-06  0:00:01  19",
                        "! 5 solution is converged",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            parsed = parse_transient_trn(trn)
            self.assertEqual(parsed["time_step_count"], 3)
            self.assertAlmostEqual(parsed["flow_time_start_s"], 0.005)
            self.assertAlmostEqual(parsed["flow_time_end_s"], 0.015)
            self.assertIs(parsed["all_steps_converged"], False)
            self.assertEqual(parsed["unconverged_steps"], [2])
            self.assertEqual(parsed["steps"][0]["inner_iterations"], 2)
            self.assertIs(parsed["steps"][0]["converged"], True)
            self.assertIs(parsed["steps"][1]["converged"], False)
            self.assertEqual(parsed["last_coupled_residuals"]["iter"], 5)

            bad = tmp_path / "nan.trn"
            bad.write_text(
                "  iter  continuity  x-velocity  y-velocity  time/iter\n"
                "Flow time = 0.005s, time step = 1\n"
                "     1  nan  1.0e-03  1.0e-03  0:00:01  9\n",
                encoding="utf-8",
            )
            bad_parsed = parse_transient_trn(bad)
            self.assertEqual(bad_parsed["non_finite_row_count"], 1)
            self.assertTrue(bad_parsed["divergence_flags"])

    def test_compute_time_series_stats_fft_and_strouhal(self) -> None:
        f_true = 2.5
        dt = 0.01
        samples = []
        for k in range(1, 301):
            t = k * dt
            transient_bump = 5.0 * math.exp(-t / 0.05) if t < 0.5 else 0.0
            cl = 0.05 + 0.30 * math.sin(2.0 * math.pi * f_true * t) + transient_bump
            samples.append(TransientSample(time_s=t, inner_converged=True, metrics={"cl": cl}))

        stats = compute_time_series_stats(
            samples,
            "cl",
            burn_in_time_s=0.5,
            characteristic_length_m=0.1,
            characteristic_velocity_m_s=1.5,
        )
        self.assertEqual(stats["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        self.assertLess(abs(stats["time_mean"] - 0.05), 0.02)
        self.assertLess(abs(stats["rms_fluctuation"] - (0.30 / math.sqrt(2.0))), 0.02)
        self.assertLess(abs(stats["dominant_freq_hz"] - f_true), 0.05)
        expected_st = f_true * 0.1 / 1.5
        self.assertLess(abs(stats["strouhal"] - expected_st), 0.005)
