"""Baseline characterization tests for the 2026-12-19 review findings (F1-F6).

Each test pins the behavior observed on main@5e64a07 so later phase PRs can flip
one finding at a time with an explicit before/after signal. These tests use
synthetic inputs only: no Fluent session, license, or repository writes.
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock


def _write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


class F1FieldCoverageBaseline(unittest.TestCase):
    def test_unmatched_planned_ids_still_report_evidence_complete(self) -> None:
        from omp_platform.field_validation import validate_field_vs_cfd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "measured.csv"
            cfd = root / "cfd.csv"
            _write_csv(measured, ["id", "v"], [[1, 10.0], [2, 20.0], [3, 30.0], [4, 40.0]])
            _write_csv(cfd, ["id", "v"], [[1, 10.0], [2, 20.0]])
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
            )
            self.assertNotEqual(result["status"], "EVIDENCE-COMPLETE")
            self.assertEqual(result["status"], "WARN")
            self.assertEqual(result["points_compared"], 2)
            self.assertEqual(result["metrics"]["mape_pct"], 0.0)
            coverage = result["coverage"]
            self.assertEqual(coverage["planned_points"], 4)
            self.assertEqual(coverage["matched_points"], 2)
            self.assertEqual(coverage["coverage_pct"], 50.0)
            self.assertFalse(coverage["meets_requirement"])
            self.assertEqual(coverage["missing_in_cfd"], ["3", "4"])

    def test_duplicate_cfd_id_rejected_by_default(self) -> None:
        from omp_platform.field_validation import validate_field_vs_cfd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "measured.csv"
            cfd = root / "cfd.csv"
            _write_csv(measured, ["id", "v"], [[1, 10.0], [2, 20.0]])
            _write_csv(cfd, ["id", "v"], [[1, 10.0], [1, 999.0], [2, 20.0]])
            with self.assertRaises(ValueError):
                validate_field_vs_cfd(
                    measured_csv=measured,
                    cfd_csv=cfd,
                    measured_col="v",
                    cfd_col="v",
                    id_col="id",
                    max_mape_pct=1e9,
                    warn_mape_pct=1e9,
                )
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                duplicate_policy="mean",
                max_mape_pct=1e9,
                warn_mape_pct=1e9,
            )
            self.assertEqual(result["points"][0]["cfd"], 504.5)

    def test_row_pairing_truncates_to_shorter_table(self) -> None:
        from omp_platform.field_validation import validate_field_vs_cfd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "measured.csv"
            cfd = root / "cfd.csv"
            _write_csv(measured, ["v"], [[1.0], [2.0], [3.0], [4.0]])
            _write_csv(cfd, ["v"], [[1.0], [2.0]])
            with self.assertRaises(ValueError):
                validate_field_vs_cfd(
                    measured_csv=measured,
                    cfd_csv=cfd,
                    measured_col="v",
                    cfd_col="v",
                    max_mape_pct=100,
                    warn_mape_pct=100,
                )
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                max_mape_pct=100,
                warn_mape_pct=100,
                preview=True,
            )
            self.assertEqual(result["points_compared"], 2)
            self.assertEqual(result["status"], "WARN")
            self.assertTrue(result["preview"])

    def test_near_zero_measured_value_explodes_relative_error(self) -> None:
        from omp_platform.field_validation import validate_field_vs_cfd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "measured.csv"
            cfd = root / "cfd.csv"
            _write_csv(measured, ["id", "v"], [[1, 0.0], [2, 0.0]])
            _write_csv(cfd, ["id", "v"], [[1, 1e-6], [2, 1e-6]])
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                abs_tol=1e-5,
            )
            self.assertNotEqual(result["status"], "FAIL")
            self.assertTrue(result["metrics"]["near_zero_ok"])
            self.assertIsNone(result["metrics"]["mape_pct"])
            self.assertIsNone(result["points"][0]["rel_err_pct"])

            scaled = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                reference_scale=0.01,
            )
            self.assertAlmostEqual(scaled["metrics"]["mape_pct"], 0.01, delta=1e-6)

            failed = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                abs_tol=1e-7,
            )
            self.assertEqual(failed["status"], "FAIL")


class F2FigureAcceptanceBaseline(unittest.TestCase):
    def _write_suite(self, root: Path, recipe: dict, *, bind: bool = True) -> None:
        from omp_platform.render.figure_acceptance import build_review_subject

        figures = root / "figures"
        qa = root / "qa"
        figures.mkdir(parents=True, exist_ok=True)
        qa.mkdir(parents=True, exist_ok=True)
        recipe_path = figures / "recipe_fig01.json"
        recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
        (figures / "fig01.png").write_bytes(b"rendered-figure-v1")
        entry = {
            "archetype": "validation_xy",
            "inspection_method": "operator-visual",
            "panels_reviewed": 2,
            "items": {
                "panel_completeness": True,
                "units_and_legend": True,
                "no_blank_or_clipped": True,
                "uncertainty_definition_visible": True,
                "axes_and_ticks_inward": True,
            },
            "notes": "",
        }
        if bind:
            entry["review_subject"] = build_review_subject(recipe, recipe_path, run_revision="legacy")
        acceptance = {"figures": {"fig01": entry}}
        (qa / "acceptance.json").write_text(json.dumps(acceptance), encoding="utf-8")

    def test_recipe_or_artifact_change_stales_bound_checklist(self) -> None:
        from omp_platform.render.figure_acceptance import evaluate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recipe = {
                "fig_id": "fig01",
                "archetype": "validation_xy",
                "output": "fig01.png",
                "panels": [{"id": "a", "series": [1, 2, 3]}, {"id": "b", "series": [4, 5, 6]}],
                "colorbar": {"range": [0, 10]},
            }
            self._write_suite(root, recipe)
            self.assertTrue(evaluate(root)["submission_ready"])

            changed = dict(recipe)
            changed["colorbar"] = {"range": [0, 100]}
            changed["panels"] = [
                {"id": "a", "series": [9, 9, 9]},
                {"id": "b", "series": [8, 8, 8]},
            ]
            (root / "figures" / "recipe_fig01.json").write_text(json.dumps(changed), encoding="utf-8")
            result = evaluate(root)
            self.assertFalse(result["submission_ready"])
            self.assertEqual(result["figures"]["fig01"]["review_status"], "STALE")

            # Restore recipe, swap rendered artifact instead.
            (root / "figures" / "recipe_fig01.json").write_text(json.dumps(recipe), encoding="utf-8")
            (root / "figures" / "fig01.png").write_bytes(b"rendered-figure-v2")
            swapped = evaluate(root)
            self.assertFalse(swapped["submission_ready"])
            self.assertEqual(swapped["figures"]["fig01"]["review_status"], "STALE")

    def test_unverified_checklist_and_missing_artifact_are_not_ready(self) -> None:
        from omp_platform.render.figure_acceptance import evaluate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recipe = {
                "fig_id": "fig01",
                "archetype": "validation_xy",
                "output": "fig01.png",
                "panels": [{"id": "a"}, {"id": "b"}],
            }
            self._write_suite(root, recipe, bind=False)
            legacy = evaluate(root)
            self.assertFalse(legacy["submission_ready"])
            self.assertEqual(legacy["figures"]["fig01"]["review_status"], "UNVERIFIED")

            self._write_suite(root, recipe, bind=True)
            (root / "figures" / "fig01.png").unlink()
            missing = evaluate(root)
            self.assertFalse(missing["submission_ready"])
            self.assertEqual(missing["figures"]["fig01"]["review_status"], "UNVERIFIED")


class F3SetupOverwriteBaseline(unittest.TestCase):
    def test_second_setup_without_optional_flags_resets_values(self) -> None:
        from omp_fluent_mcp.config import load_config
        from omp_fluent_mcp.setup_cli import run_setup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_v242 = root / "ANSYS" / "v242"
            (fake_v242 / "fluent").mkdir(parents=True, exist_ok=True)
            cfg_path = root / "cfg" / "config.toml"
            run_setup(
                ansys_root=str(fake_v242),
                workspace=str(root / "ws1"),
                profile_dir=str(root / "prof"),
                license_file=str(root / "license.dat"),
                policy="strict",
                tool_profile="full",
                dpf_python="D:/envs/dpf/Scripts/python.exe",
                workbench_python="D:/envs/wb/Scripts/python.exe",
                pvpython="D:/pv/bin/pvpython.exe",
                config_path=cfg_path,
            )
            first = load_config(cfg_path)
            self.assertEqual(first.policy_mode, "strict")
            self.assertTrue(first.dpf_python)

            run_setup(
                ansys_root=str(fake_v242),
                workspace=str(root / "ws2"),
                config_path=cfg_path,
            )
            second = load_config(cfg_path)
            self.assertEqual(second.license_file, first.license_file)
            self.assertEqual(second.dpf_python, first.dpf_python)
            self.assertEqual(second.workbench_python, first.workbench_python)
            self.assertEqual(second.pvpython, first.pvpython)
            self.assertEqual(second.policy_mode, "strict")
            self.assertEqual(second.tool_profile, "full")
            self.assertEqual(second.workspace_root, str((root / "ws2").resolve()))


class F4CaseReaderBaseline(unittest.TestCase):
    def _fake_modules(self):
        class _Mesh:
            def get_surface_names(self):
                raise RuntimeError("simulated surface read failure")

        class FakeCaseFile:
            def __init__(self, case_file_name):
                pass

            def precision(self):
                return "double"

            def num_dimensions(self):
                return 3

            def input_parameters(self):
                raise RuntimeError("simulated input-parameter read failure")

            def output_parameters(self):
                return []

            def get_mesh(self):
                return _Mesh()

            def rp_vars(self):
                return {"a": 1}

        class FakeDataFile:
            def __init__(self, data_file_name):
                pass

            def get_phases(self):
                return []

            def get_face_variables(self, phase):
                raise RuntimeError("simulated face-variable read failure")

            def get_cell_variables(self, phase):
                raise RuntimeError("simulated cell-variable read failure")

            def variables(self):
                return {"flow-time": 1.0}

        modules = {
            name: types.ModuleType(name)
            for name in (
                "ansys",
                "ansys.fluent",
                "ansys.fluent.core",
                "ansys.fluent.core.filereader",
                "ansys.fluent.core.filereader.case_file",
                "ansys.fluent.core.filereader.data_file",
            )
        }
        modules["ansys.fluent.core.filereader.case_file"].CaseFile = FakeCaseFile
        modules["ansys.fluent.core.filereader.data_file"].DataFile = FakeDataFile
        return modules, FakeCaseFile

    def test_read_errors_report_ok_and_empty_collections(self) -> None:
        from omp_platform.case_reader_fast import inspect_case_fast

        modules, _ = self._fake_modules()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, modules):
            root = Path(tmp)
            cas = root / "x.cas.h5"
            dat = root / "x.dat.h5"
            cas.write_bytes(b"fake")
            dat.write_bytes(b"fake")
            result = inspect_case_fast(cas, dat)
            self.assertEqual(result["status"], "partial")
            self.assertTrue(result["warnings"])
            self.assertIsNone(result["surfaces"])
            self.assertIsNone(result["surface_count"])
            self.assertIsNone(result["input_parameters"])
            self.assertIsNone(result["face_variables"])
            self.assertEqual(result["phases"], [])
            self.assertEqual(result["probes"]["surfaces"]["state"], "read_error")
            self.assertEqual(result["probes"]["input_parameters"]["state"], "read_error")
            self.assertEqual(result["probes"]["output_parameters"]["state"], "empty")
            self.assertEqual(result["probes"]["phases"]["state"], "empty")
            self.assertEqual(result["probes"]["face_variables"]["state"], "unsupported")

    def test_surface_count_reports_truncated_length(self) -> None:
        from omp_platform.case_reader_fast import inspect_case_fast

        modules, fake_case = self._fake_modules()

        class _ManyMesh:
            def get_surface_names(self):
                return [f"s{i}" for i in range(250)]

        fake_case.get_mesh = lambda self: _ManyMesh()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, modules):
            cas = Path(tmp) / "x.cas.h5"
            cas.write_bytes(b"fake")
            result = inspect_case_fast(cas, max_surfaces=200)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(len(result["surfaces"]), 200)
            self.assertEqual(result["surface_count"], 250)
            probe = result["probes"]["surfaces"]
            self.assertEqual(probe["state"], "available")
            self.assertEqual(probe["returned_count"], 200)
            self.assertEqual(probe["total_count"], 250)
            self.assertTrue(probe["truncated"])


class F5WorkerPoolBaseline(unittest.TestCase):
    class _FakeProc:
        def __init__(self, pid: int):
            self.pid = pid
            self.stdin = None
            self.stdout = None
            self.stderr = None

        def poll(self):
            return None

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    def _fake_worker(self, key, pid: int):
        import pyfluent_mcp_compat._worker_pool as worker_pool

        return worker_pool._WarmWorkerProcess(
            key=key, proc=self._FakeProc(pid), state="IDLE"
        )

    def test_same_key_concurrent_cold_start_spawns_one_worker(self) -> None:
        import pyfluent_mcp_compat._worker_pool as worker_pool

        pool = worker_pool.WarmWorkerPool()
        counter = {"spawns": 0}
        lock = threading.Lock()
        spawn_entered = threading.Event()
        allow_spawn = threading.Event()
        first_leased = threading.Event()
        release_first = threading.Event()

        def fake_spawn(interpreter, worker_file, env, startup_timeout=45.0):
            with lock:
                counter["spawns"] += 1
                pid = counter["spawns"]
            spawn_entered.set()
            allow_spawn.wait(5)
            return self._fake_worker((str(interpreter), str(worker_file), ""), pid)

        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        results: dict[str, int | None] = {}

        def t1():
            w = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=5)
            results["a"] = w.proc.pid if w else None
            first_leased.set()
            release_first.wait(5)
            if w:
                pool._release_worker(w, healthy=True)

        def t2():
            w = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=5)
            results["b"] = w.proc.pid if w else None
            if w:
                pool._release_worker(w, healthy=True)

        ta = threading.Thread(target=t1)
        tb = threading.Thread(target=t2)
        ta.start()
        self.assertTrue(spawn_entered.wait(5))
        tb.start()
        allow_spawn.set()
        self.assertTrue(first_leased.wait(5))
        time.sleep(0.05)
        release_first.set()
        ta.join(5)
        tb.join(5)
        self.addCleanup(pool.shutdown_all)
        self.assertEqual(counter["spawns"], 1)
        self.assertEqual(len(pool._workers), 1)
        self.assertEqual(results, {"a": 1, "b": 1})

    def test_busy_worker_is_not_evicted(self) -> None:
        import pyfluent_mcp_compat._worker_pool as worker_pool

        pool = worker_pool.WarmWorkerPool()
        key = ("py", "viz_runner.py", worker_pool.runtime_fingerprint(Path("py"), Path("viz_runner.py"), {}))
        busy = self._fake_worker(key, pid=10)
        busy.state = "BUSY"
        busy.last_used = time.monotonic() - 10_000
        pool._workers[key] = busy
        pool._evict_idle_locked()
        self.addCleanup(pool.shutdown_all)
        self.assertIs(pool._workers.get(key), busy)
        self.assertFalse(busy.state == "DEAD")
        pool._release_worker(busy, healthy=True)
        busy.last_used = time.monotonic() - 10_000
        pool._evict_idle_locked()
        self.assertNotIn(key, pool._workers)

    def test_pool_key_fingerprints_runtime_environment(self) -> None:
        import pyfluent_mcp_compat._worker_pool as worker_pool

        base = worker_pool.runtime_fingerprint(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "a", "UNRELATED": "1"}
        )
        same = worker_pool.runtime_fingerprint(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "a", "UNRELATED": "2"}
        )
        changed = worker_pool.runtime_fingerprint(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "b"}
        )
        self.assertEqual(base, same)
        self.assertNotEqual(base, changed)


class F6HealthBaseline(unittest.TestCase):
    def _rows(self, qoi_values: list[float]) -> list[dict]:
        return [
            {
                "iteration": 10 + idx,
                "residuals": {"cont": 1e-5},
                "monitors": {"qoi": value},
                "mass_in_kg_s": 1.0,
                "mass_out_kg_s": -1.0,
            }
            for idx, value in enumerate(qoi_values)
        ]

    def test_monitor_zero_and_nonzero_and_gap(self) -> None:
        from omp_platform.workflow.health import simulation_health

        criteria = {
            "residuals": {"cont": 1e-3},
            "monitors": {"qoi": 1e-3},
            "mass_relative_error": 1e-3,
            "window": 2,
            "windows": 2,
        }
        zero = simulation_health(criteria=criteria, samples=self._rows([0.0] * 4), iteration=13)
        self.assertEqual(zero["checks"]["monitors.qoi"]["status"], "UNKNOWN")
        nonzero = simulation_health(criteria=criteria, samples=self._rows([5.0] * 4), iteration=13)
        self.assertEqual(nonzero["checks"]["monitors.qoi"]["status"], "MET")

        gap_rows = self._rows([5.0] * 4)
        gap_rows[2]["iteration"] = 99
        gap = simulation_health(criteria=criteria, samples=gap_rows, iteration=13)
        self.assertEqual(gap["overall"], "UNKNOWN")
        self.assertEqual(gap["reason"], "stale_or_discontinuous_history")

        conservation_rows = self._rows([5.0] * 4)
        for row in conservation_rows:
            row["mass_out_kg_s"] = -1.05
        conservation = simulation_health(criteria=criteria, samples=conservation_rows, iteration=13)
        self.assertEqual(conservation["overall"], "UNMET")

    def test_criteria_without_mass_relative_error_is_accepted(self) -> None:
        from omp_platform.workflow.health import simulation_health

        criteria = {"residuals": {"cont": 1e-3}, "monitors": {"qoi": 1e-3}, "window": 2, "windows": 2}
        report = simulation_health(criteria=criteria, samples=self._rows([1.0] * 4), iteration=13)
        self.assertEqual(report["overall"], "MET")
        self.assertEqual(report["checks"]["monitors.qoi"]["status"], "MET")
        self.assertNotIn("mass", report["checks"])
        self.assertFalse(report["physical_signoff"])


if __name__ == "__main__":
    unittest.main()
