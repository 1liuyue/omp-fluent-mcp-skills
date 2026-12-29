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
CFG = {"time_step_s": .1, "max_iter_per_step": 2}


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
                    None, session, dict(CFG, num_time_steps=2, batch_time_steps=1),
                    settings, 0, guard, {}, [], run_dir=run)
            self.assertEqual([sample["flow_time_s"] for sample in guard.published], [.1])
            self.assertEqual(len((run / "solve/time_history.jsonl").read_text().splitlines()), 1)
