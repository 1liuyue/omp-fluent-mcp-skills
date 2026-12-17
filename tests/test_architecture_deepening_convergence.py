"""AR3 architecture contracts: one portable convergence kernel, two adapters.

M7  production facade calls ``evidence_checks.convergence`` directly;
M8  live and saved adapters agree under ``1.#QNAN`` and an ``at_iter=50`` cursor;
M9  ``transcript_core`` delegates to the kernel for GBK + 8-equation logs.
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.evidence_checks.convergence import SOLVE_OUTCOMES, adjudicate_rows, parse_residual_table  # noqa: E402
from omp_platform import autopilot, transcript_core  # noqa: E402
from omp_platform.convergence_verdict import (  # noqa: E402
    evaluate_live_convergence,
    evaluate_saved_convergence,
)

_HEADER = "  iter  continuity  x-velocity  time/iter\n"


def _write_transcript(path: Path, rows: list[str], *, prefix: str = "", encoding: str = "utf-8") -> Path:
    path.write_bytes((prefix + _HEADER + "".join(rows)).encode(encoding))
    return path


def _residual_row(iteration: int, continuity: str | float, *, velocity: str = "5.0e-3") -> str:
    value = f"{continuity:.4e}" if isinstance(continuity, float) else continuity
    return f"  {iteration}  {value}  {velocity}  0:00:01\n"


def _live_rows(values: dict[int, float | None]) -> list[dict[str, float | None]]:
    return [
        {"iter": iteration, "continuity": value, "x-velocity": 5.0e-3}
        for iteration, value in values.items()
    ]


def _write_monitor(path: Path, values: dict[int, float]) -> Path:
    path.write_text(
        '("Iteration" "dp")\n' + "".join(f"{i} {v}\n" for i, v in values.items()),
        encoding="utf-8",
    )
    return path


def _without_clock(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key != "observed_utc"}


class M7KernelWiringTests(unittest.TestCase):
    def test_M7_production_facade_calls_portable_kernel(self) -> None:
        import omp_platform.checks.evidence_checks.convergence as kernel
        import omp_platform.convergence_verdict as facade

        self.assertIn("evidence_checks/convergence.py", Path(kernel.__file__).as_posix())
        self.assertIs(facade.adjudicate_rows, kernel.adjudicate_rows)
        self.assertIs(facade.parse_residual_table, kernel.parse_residual_table)
        self.assertIs(facade.SOLVE_OUTCOMES, kernel.SOLVE_OUTCOMES)
        self.assertIs(transcript_core._kernel_rows, kernel.parse_residual_table)
        self.assertIs(transcript_core._kernel_decode, kernel.decode_transcript_bytes)

        payload = evaluate_live_convergence(
            [{"iter": 1, "continuity": 1.0e-4}],
            valid_from_iter=0,
            continuity_target=1.0e-3,
            monitor_files=None,
            transcript_path=None,
        )
        self.assertEqual(set(payload), {"convergence_check", "series", "residual_rows"})
        self.assertEqual(payload["convergence_check"]["solve_outcome"], "converged")
        json.dumps(payload["convergence_check"], allow_nan=False)
        json.dumps(payload["series"], allow_nan=False)

    def test_M7_autopilot_shares_the_monitor_audit_drift(self) -> None:
        from omp_platform.monitor_audit import relative_drift

        self.assertIs(autopilot.relative_drift, relative_drift)
        values = [100.0 + index for index in range(10)]
        self.assertEqual(relative_drift(values), relative_drift(values[::-1]))


class M8LiveSavedParityTests(unittest.TestCase):
    def _pair(self, base: Path, *, values: dict[int, float | None], cursor: int,
              monitor: Path | None = None) -> tuple[dict, dict]:
        rows = [
            _residual_row(i, "1.#QNAN" if value is None else value)
            for i, value in values.items()
        ]
        transcript = _write_transcript(base / "fluent-1.trn", rows)
        monitor_files = [monitor] if monitor is not None else None
        live = evaluate_live_convergence(
            _live_rows(values),
            valid_from_iter=cursor,
            continuity_target=1.0e-3,
            monitor_files=monitor_files,
            transcript_path=transcript,
        )
        saved = evaluate_saved_convergence(
            transcript,
            valid_from_iter=cursor,
            monitor_files=monitor_files,
        )
        return live, saved

    def _assert_parity(self, live: dict, saved: dict) -> None:
        for key in ("solve_outcome", "valid_from_iter", "monitor_audits",
                    "active_iteration_count", "outcome_detail"):
            self.assertEqual(live["convergence_check"][key], saved["convergence_check"][key], key)
        self.assertEqual(
            _without_clock(live["convergence_check"]),
            _without_clock(saved["convergence_check"]),
        )
        self.assertEqual(
            _without_clock(live["series"]),
            _without_clock(saved["series"]),
        )
        self.assertEqual(live["residual_rows"], saved["residual_rows"])
        json.dumps(live["convergence_check"], allow_nan=False)
        json.dumps(saved["convergence_check"], allow_nan=False)
        json.dumps(live["series"], allow_nan=False)
        json.dumps(saved["series"], allow_nan=False)

    def test_M8_parity_with_pre_cursor_qnan_and_at_iter_50(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            values = {i: (None if i == 20 else 1.0e-2) for i in range(1, 61)}
            monitor = _write_monitor(base / "monitor.out", {i: 100.0 + i for i in range(1, 61)})
            live, saved = self._pair(base, values=values, cursor=50, monitor=monitor)
            self._assert_parity(live, saved)
            self.assertEqual(live["convergence_check"]["valid_from_iter"], 50)
            self.assertEqual(live["convergence_check"]["active_iteration_count"], 10)
            self.assertEqual(live["convergence_check"]["nonfinite_residual_count"], 0)
            self.assertEqual(live["convergence_check"]["solve_outcome"], "unconverged")
            self.assertEqual(
                live["convergence_check"]["outcome_detail"],
                "monitor_drifting_or_nonfinite",
            )

    def test_M8_parity_with_post_cursor_qnan_is_diverged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            values = {i: (None if i == 55 else 1.0e-5) for i in range(1, 61)}
            live, saved = self._pair(base, values=values, cursor=50)
            self._assert_parity(live, saved)
            self.assertEqual(live["convergence_check"]["solve_outcome"], "diverged")
            self.assertEqual(
                live["convergence_check"]["outcome_detail"],
                "nonfinite_or_transcript_divergence",
            )

    def test_M8_parity_with_cursor_past_last_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            values = {i: 1.0e-5 for i in range(1, 51)}
            live, saved = self._pair(base, values=values, cursor=50)
            self._assert_parity(live, saved)
            self.assertEqual(live["convergence_check"]["solve_outcome"], "unconverged")
            self.assertEqual(
                live["convergence_check"]["outcome_detail"],
                "no_post_mutation_iterations",
            )

    def test_M8_saved_reads_continuity_target_from_run_doc(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            values = {i: 5.0e-4 for i in range(1, 11)}
            transcript = _write_transcript(
                base / "run.trn",
                [_residual_row(i, value) for i, value in values.items()],
            )
            strict = evaluate_saved_convergence(
                transcript,
                run_doc={"criteria": [{"id": "crit_continuity",
                                       "metric_id": "continuity_residual",
                                       "threshold": 1.0e-4}]},
            )
            default = evaluate_saved_convergence(transcript)
            self.assertNotEqual(strict["convergence_check"]["solve_outcome"], "converged")
            self.assertEqual(default["convergence_check"]["solve_outcome"], "converged")

    def test_M8_rising_residual_below_target_stays_converged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            values = {i: float(f"{1.0e-8 * i:.4e}") for i in range(1, 11)}
            live, saved = self._pair(base, values=values, cursor=0)
            self._assert_parity(live, saved)
            self.assertEqual(live["convergence_check"]["solve_outcome"], "converged")
            self.assertEqual(live["convergence_check"]["outcome_detail"], "criteria_met")

    def test_M8_pre_cursor_qnan_is_ignored_when_post_cursor_is_flat(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            values = {i: (None if i == 20 else 1.0e-2) for i in range(1, 61)}
            live, saved = self._pair(base, values=values, cursor=50)
            self._assert_parity(live, saved)
            self.assertEqual(live["convergence_check"]["solve_outcome"], "stalled")
            self.assertEqual(live["convergence_check"]["outcome_detail"], "limit_cycle_plateau")
            self.assertEqual(live["convergence_check"]["nonfinite_residual_count"], 0)


class M9TranscriptCoreTests(unittest.TestCase):
    _EIGHT = (
        "  iter  continuity  x-velocity  y-velocity  z-velocity  k  epsilon  energy  co2  time/iter\n"
        "  1  1.0e-01  5.0e-02  4.0e-02  3.0e-02  1.0e-02  2.0e-02  3.0e-03  1.0e-04  0:00:01\n"
        "  2  1.#QNAN  -1.#IND  1.#INF  1.0e-03  1.0e-03  1.0e-03  2.0e-04  1.0e-05  0:00:02\n"
        "  3  1.0e-03  1.0e-04  1.0e-04  1.0e-04  1.0e-04  1.0e-04  1.0e-04  1.0e-05  0:00:03\n"
    )

    def test_M9_gbk_eight_equation_transcript_matches_kernel(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gbk.trn"
            path.write_bytes(("求解日志\n" + self._EIGHT).encode("gbk"))
            text, encoding = transcript_core.decode_transcript_bytes(path.read_bytes())
            self.assertIn("求解日志", text)
            self.assertIn(encoding, {"mbcs", "gbk", "utf-8"})

            columns, rows = transcript_core.parse_residual_rows(path)
            kernel_columns, kernel_rows, non_finite = parse_residual_table(text)
            self.assertEqual(columns, kernel_columns)
            self.assertEqual(rows, kernel_rows)
            self.assertEqual(len(columns), 8)
            self.assertEqual(rows[1]["continuity"], None)
            self.assertEqual(rows[1]["x-velocity"], None)
            self.assertEqual(rows[1]["y-velocity"], None)
            self.assertEqual(
                [item["token"] for item in non_finite],
                ["1.#QNAN", "-1.#IND", "1.#INF"],
            )

            parsed = transcript_core.parse_residual_table(path)
            self.assertIsNotNone(parsed)
            parsed_rows, clips = parsed
            self.assertEqual(parsed_rows, kernel_rows)
            self.assertEqual(clips, [])

            series = autopilot.parse_fluent_transcript_residuals(path)
            self.assertEqual(len(series), 8)
            self.assertTrue(math.isnan(series["continuity"][1]))
            self.assertTrue(math.isnan(series["y-velocity"][1]))
            self.assertEqual(series["continuity"][0], 1.0e-1)
            self.assertEqual(series["energy"][1], 2.0e-4)
            self.assertEqual(series["co2"][-1], 1.0e-5)

    def test_M9_kernel_dedupes_iterations_and_honours_cursor(self) -> None:
        text = self._EIGHT + (
            "  3  2.0e-02  1.0e-04  1.0e-04  1.0e-04  1.0e-04  1.0e-04  1.0e-04  1.0e-05  0:00:04\n"
        )
        columns, rows, _ = parse_residual_table(text)
        self.assertEqual([row["iteration"] for row in rows], [1, 2, 3])
        self.assertEqual(rows[-1]["continuity"], 2.0e-2)
        _, cursor_rows, cursor_non_finite = parse_residual_table(text, valid_from_iter=1)
        self.assertEqual([row["iteration"] for row in cursor_rows], [2, 3])
        self.assertEqual(len(cursor_non_finite), 3)
        report = adjudicate_rows(
            columns,
            cursor_rows,
            cursor_non_finite,
            [{"id": "c", "kind": "residual", "metric_id": "continuity",
              "operator": "<", "threshold": 1.0e-3, "window": 1}],
            text=text,
        )
        self.assertEqual(report["solve_outcome"], "diverged")
        monitor_report = adjudicate_rows(
            columns,
            cursor_rows,
            [],
            [{"id": "m", "kind": "monitor", "metric_id": "dp",
              "operator": "rel<=", "threshold": 1.0e-2, "window": 3}],
            monitors={"dp": [100.0, 100.0, 100.0]},
        )
        self.assertTrue(monitor_report["monitors"][0]["met"])
        self.assertIn(monitor_report["solve_outcome"], SOLVE_OUTCOMES)

    def test_M10_autopilot_offline_path_consumes_saved_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = _write_transcript(
                Path(directory) / "offline.trn",
                [
                    _residual_row(1, 1.0e-1),
                    _residual_row(2, 1.0e-2),
                    _residual_row(3, 1.0e-3),
                    _residual_row(4, 1.0e-4),
                ],
            )
            verdict = evaluate_saved_convergence(path)
            plan = autopilot.evaluate_transcript_and_plan(
                transcript_path=path, probe_host_commit=False
            )
            saved_check = plan.get("convergence_check")
            self.assertIsInstance(saved_check, dict)
            self.assertEqual(
                _without_clock(saved_check),
                _without_clock(verdict["convergence_check"]),
            )
            self.assertEqual(plan["iterations_parsed"], len(verdict["residual_rows"]))
            series = autopilot.parse_fluent_transcript_residuals(path)
            columns = verdict["convergence_check"]["columns"]
            for column in columns:
                self.assertEqual(
                    len(series[column.lower()]),
                    len(verdict["residual_rows"]),
                    column,
                )
            self.assertIn("continuity", series)

    def test_M9_transcript_core_decodes_gbk_and_arbitrary_equations(self) -> None:
        import omp_platform.checks.evidence_checks.convergence as kernel

        self.assertIs(transcript_core._kernel_rows, kernel.parse_residual_table)
        self.assertIs(transcript_core._kernel_decode, kernel.decode_transcript_bytes)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fluent-1.trn"
            text = (
                "  iter  continuity  x-velocity  y-velocity  z-velocity  k  epsilon  omega  tke-1\n"
                "   50   1.0e-4      2.0e-4      3.0e-4      4.0e-4    5.0e-4  6.0e-4  7.0e-4  8.0e-4\n"
            )
            path.write_bytes(text.encode("gbk"))
            columns, rows = transcript_core.parse_residual_rows(path)
        self.assertEqual(len(columns), 8)
        self.assertEqual(rows[0]["iteration"], 50)
        self.assertEqual(rows[0]["omega"], 7.0e-4)
        self.assertEqual(rows[0]["tke-1"], 8.0e-4)


if __name__ == "__main__":
    unittest.main()
