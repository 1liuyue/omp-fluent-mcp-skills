"""Replay numerical checks from the compact public SP0 samples, without Fluent."""
import csv
import hashlib
import json
import math
import unittest
from pathlib import Path

from omp_platform.convergence.transient import TransientSample, TransientStatsWindow, compute_time_series_stats
from omp_platform.tx.simulation_spec import normalize_project

TESTS = Path(__file__).parent


def _load(folder, filename):
    return json.loads((folder / filename).read_bytes())


def _physical_sha(raw):
    _, physical = normalize_project(raw)
    data = json.dumps(physical, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


class TransientVerification(unittest.TestCase):
    def _check_artifacts(self, folder, hashes):
        for filename, expected in hashes.items():
            with self.subTest(artifact=filename):
                self.assertEqual(hashlib.sha256((folder / filename).read_bytes()).hexdigest(), expected)

    def test_cylinder_history_window_and_frequency(self):
        folder = TESTS / "fixtures" / "cylinder_re100"
        summary = _load(folder, "live_comparison.json")
        self._check_artifacts(folder, summary["artifacts_sha256"])
        spec = _load(folder, "spec_light.json")
        spec["source"].update(sha256=summary["mesh_sha256"], cell_count=summary["cell_count"])
        self.assertEqual(_physical_sha(spec), summary["physical_sha256"])
        stage = spec["solution"]["stages"][0]
        monitor = stage["transient_monitor"]
        window = TransientStatsWindow(**{k: monitor[k] for k in (
            "burn_in_time_s", "min_window_s", "min_samples", "mean_rel_tol", "mean_abs_tol")})
        samples = []
        with (folder / "force-history.csv").open(encoding="utf-8", newline="") as stream:
            for index, row in enumerate(csv.DictReader(stream), start=1):
                t = float(row["flow_time_s"])
                self.assertAlmostEqual(t, index * stage["time_step_s"] * monitor["batch_time_steps"])
                self.assertEqual(json.loads(row["unconverged_steps"]), [])
                metrics = {k: float(row[k]) for k in ("cl", "cd", "net_mass_flow_kg_s")}
                window.observe(time_s=t, inner_converged=True, metrics=metrics)
                samples.append(TransientSample(time_s=t, inner_converged=True, metrics=metrics))
        self.assertEqual(len(samples) * monitor["batch_time_steps"], stage["num_time_steps"])
        self.assertEqual(window.evaluate()["verdict"], "EVIDENCE-COMPLETE")
        args = dict(burn_in_time_s=monitor["burn_in_time_s"],
                    characteristic_length_m=spec["characteristic_length"]["value"],
                    characteristic_velocity_m_s=monitor["characteristic_velocity_m_s"])
        lift = compute_time_series_stats(samples, "cl", **args)
        drag = compute_time_series_stats(samples, "cd", **args)
        self.assertEqual(lift["sample_count"], 201)
        self.assertAlmostEqual(lift["strouhal"], summary["cl"]["strouhal"])
        self.assertAlmostEqual(lift["strouhal"], 0.165, delta=0.01)
        self.assertAlmostEqual(drag["dominant_freq_hz"], summary["cd_offline"]["dominant_freq_hz"])
        self.assertLess(abs(drag["dominant_freq_hz"] - 2 * lift["dominant_freq_hz"]), summary["frequency_spacing_hz"])
        for i, interval in enumerate(((100, 150), (150, 200))):
            half = [p for p in samples if interval[0] <= p.time_s <= interval[1]]
            rms = compute_time_series_stats(half, "cl")["rms_fluctuation"]
            self.assertAlmostEqual(rms, summary["cl_rms_halves"][i])
        first, last = summary["cl_rms_halves"]
        self.assertLess(abs(last / first - 1), 0.10)

    def test_nozzle_time_series_pressure_and_storage(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "live_comparison.json")["solve"]
        self._check_artifacts(folder / "assets", summary["assets_sha256"])
        raw = _load(folder, summary["spec"])
        self.assertEqual(_physical_sha(raw), summary["physical_sha256"])
        spec, _ = normalize_project(raw)
        stage = raw["solution"]["stages"][1]
        law = stage["boundary_updates"]["outlet"]["gauge_pressure"]
        step = stage["time_step_s"]
        stats = summary["transient"]
        previous = stats["initial_inventory"]
        errors = []
        with (folder / "assets" / "time-history.csv").open(encoding="utf-8", newline="") as stream:
            for i, row in enumerate(csv.DictReader(stream), start=1):
                self.assertEqual(int(row["step"]), i)
                self.assertEqual(row["converged"], "True")
                self.assertTrue(0 < int(row["inner_iterations"]) <= stage["max_iter_per_step"])
                self.assertLessEqual(float(row["energy_residual"]), spec["solution"]["residual_criteria"]["energy"])
                t = float(row["time_s"])
                self.assertAlmostEqual(t, step * i, places=12)
                pressure = law["mean"] + law["amplitude"] * math.sin(2 * math.pi * law["frequency_hz"] * t)
                self.assertAlmostEqual(float(row["command_pa"]), pressure, places=6)
                self.assertAlmostEqual(float(row["outlet_pa"]), pressure, delta=0.01)
                self.assertGreater(float(row["throat_pa"]), 0.)
                current = {k: float(row[k]) for k in ("mass_kg", "energy_j")}
                inlet, outlet = float(row["inlet_kg_s"]), float(row["outlet_kg_s"])
                self.assertGreater(inlet, 0.)
                self.assertLess(outlet, 0.)
                mass = abs((current["mass_kg"] - previous["mass_kg"]) / step - (inlet + outlet)) / inlet
                energy = abs((current["energy_j"] - previous["energy_j"]) / step - float(row["net_heat_w"]))
                self.assertAlmostEqual(mass, float(row["mass_closure_rel"]), places=9)
                self.assertAlmostEqual(energy, float(row["energy_closure_abs_w"]), places=6)
                errors.append((mass, energy))
                previous = current
        self.assertEqual(len(errors), stage["num_time_steps"])
        self.assertAlmostEqual(max(m for m, _ in errors), stats["max_mass_closure_rel"])
        self.assertAlmostEqual(max(e for _, e in errors), stats["max_energy_closure_abs_w"])
        self.assertEqual(sum(e > raw["acceptance"]["energy_balance_abs_tol_w"] for _, e in errors), stats["steps_above_10_w"])
        self.assertLessEqual(errors[-1][0], raw["acceptance"]["mass_balance_rel_tol"])
        self.assertGreater(errors[-1][1], raw["acceptance"]["energy_balance_abs_tol_w"])
        self.assertEqual(summary["verdict"], "FAIL")
        self.assertEqual(stats["terminal_balance"]["overall_verdict"], "FAIL")
        self.assertEqual(stats["steps_above_10_w"], 28)
        self.assertAlmostEqual(stats["terminal_balance"]["matrix"][1]["observed"], errors[-1][1])
        self.assertEqual([snapshot["step"] for snapshot in stats["symmetry_snapshots"]], [25, 50, 75, 100])
        sensitivity = _load(folder, "live_comparison.json")["energy_sensitivity"]
        checkpoint = stats["symmetry_snapshots"][2]
        for key in ("cas_sha256", "dat_sha256"):
            self.assertEqual(sensitivity["restart_" + key], checkpoint[key])
        self.assertAlmostEqual(sensitivity["start_time_s"], checkpoint["time_s"], places=12)
        self.assertAlmostEqual(sensitivity["end_time_s"], stats["end_s"], places=12)
        trial = sensitivity["energy_closure_abs_w"]
        self.assertEqual(len(trial), len(errors) - checkpoint["step"])
        changes = [abs(a - b) for (_, a), b in zip(errors[checkpoint["step"]:], trial, strict=True)]
        self.assertAlmostEqual(max(changes), sensitivity["largest_change_vs_original_w"])
        self.assertEqual(sum(e > raw["acceptance"]["energy_balance_abs_tol_w"] for e in trial), 15)
        self.assertEqual(sensitivity["verdict"], "FAIL")
