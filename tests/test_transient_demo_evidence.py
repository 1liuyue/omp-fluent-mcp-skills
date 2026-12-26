"""Replay numerical checks from the compact public SP0 samples, without Fluent."""
import csv
import hashlib
import json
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
