"""Replay numerical checks from the compact public SP0 samples, without Fluent."""
import csv
import hashlib
import json
import math
import unittest
from pathlib import Path

from omp_platform.convergence.transient import TransientSample, TransientStatsWindow, compute_time_series_stats
from omp_platform.tx.simulation_spec import normalize_project, physical_intent

TESTS = Path(__file__).parent


def _load(folder, filename):
    return json.loads((folder / filename).read_bytes())


def _physical_sha(raw, summary):
    spec, _ = normalize_project(raw)
    physical = physical_intent(spec, projection_version=summary.get("physical_projection_version", 1))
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
        self.assertEqual(_physical_sha(spec, summary), summary["physical_sha256"])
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

    def test_independent_steady_run_preserves_the_original_first_stage(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "steady-verification.json")
        raw = _load(folder, summary["spec"])
        self.assertEqual(_physical_sha(raw, summary), summary["physical_sha256"])
        original = _load(folder, "spec_extended.json")
        original["project_slug"] = raw["project_slug"]
        original["solution"]["stages"] = original["solution"]["stages"][:1]
        self.assertEqual(raw, original)
        self.assertTrue(summary["reloaded"])
        self.assertFalse(summary["physical_pass_signed"])
        self.assertEqual(summary["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(summary["flux_verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(summary["flux_type"], raw["solution"]["flux_type"])
        self.assertEqual(summary["solver"], raw["physics"]["solver"])
        flows = summary["fluxes"]
        mass = abs(flows["inlet"]["mass_flow_kg_s"] + flows["outlet"]["mass_flow_kg_s"])
        heat = abs(math.fsum(q["heat_rate_w"] for q in flows.values()))
        self.assertLessEqual(heat, raw["acceptance"]["energy_balance_abs_tol_w"])
        self.assertLessEqual(mass / flows["inlet"]["mass_flow_kg_s"], raw["acceptance"]["mass_balance_rel_tol"])
        for zone in ("inlet", "outlet"):
            self.assertTrue(summary["ports"][zone]["matches"])
            self.assertAlmostEqual(summary["ports"][zone]["net_kg_s"], flows[zone]["mass_flow_kg_s"])

    def test_nozzle_transport_estimates_do_not_change_audit(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        run = _load(folder, "live_comparison.json")["solve"]
        data = _load(folder, "port-transport.json")
        self.assertEqual(data["time_history_sha256"], run["transient"]["time_history_sha256"])
        self.assertFalse(data["included_in_balance"])
        self.assertEqual(data["verdict"], "FAIL")
        self.assertEqual([s["step"] for s in data["samples"]], [0, 25, 50, 75, 100])
        snapshots = [run["steady"], *run["transient"]["symmetry_snapshots"]]
        for row, archive in zip(data["samples"], snapshots, strict=True):
            for name in ("cas_sha256", "dat_sha256"):
                self.assertEqual(row[name], archive[name])
            delta = row["energy_rate_w"] - row["boundary_heat_rate_w"]
            self.assertAlmostEqual(row["signed_defect_w"], delta)
            for port in row["port_diagnostics"].values():
                self.assertLess(port["max_abs_convective_defect_w"], 1e-12)
        self.assertAlmostEqual(delta, run["transient"]["terminal_balance"]["matrix"][1]["observed"])
        self.assertGreater(delta, 10.)

    def test_coupled_run_closes_at_both_enthalpy_references(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "coupled-verification.json")["solve"]
        raw = _load(folder, summary["spec"])
        self.assertEqual(_physical_sha(raw, summary), summary["physical_sha256"])
        original = _load(folder, "spec_extended.json")
        for name in ("source", "materials", "regions", "measurements", "acceptance"):
            self.assertEqual(raw[name], original[name])
        self.assertEqual(raw["acceptance"]["energy_balance_abs_tol_w"], 10.)
        self.assertEqual(raw["physics"]["solver"], "pressure-based")
        self.assertIs(raw["physics"]["viscous_heating"], True)
        self.assertEqual(summary["coupling"], "Coupled")
        self.assertEqual(summary["step_balance_counts"], {"EVIDENCE-COMPLETE": 100})
        self.assertEqual(summary["verdict"], "EVIDENCE-COMPLETE")
        self.assertTrue(summary["reloaded"])
        self.assertFalse(summary["physical_pass_signed"])
        self.assertIs(summary["energy_options"]["viscous_heating"], True)
        self.assertIs(summary["energy_options"]["viscous_dissipation"], True)
        self.assertIs(summary["energy_options"]["inlet_diffusion"], True)
        self._check_artifacts(folder / "coupled", summary["assets_sha256"])
        cfg = raw["solution"]["stages"][1]
        baseline = original["solution"]["stages"][1]
        for name in ("num_time_steps", "time_step_s", "boundary_updates", "transient_formulation"):
            self.assertEqual(cfg[name], baseline[name])
        ref = summary["reference_check"]
        cp = raw["materials"]["air"]["specific_heat_j_kg_k"]
        shift = ref["shift_j_kg"]
        self.assertAlmostEqual(shift / cp, ref["zero_temperature_k"])
        dt = cfg["time_step_s"]
        previous = summary["transient"]["initial_inventory"]
        mass, energy = previous["mass_kg"], previous["energy_j"]
        errors = []
        with (folder / "coupled" / "time-history.csv").open(encoding="utf-8", newline="") as stream:
            for step, row in enumerate(csv.DictReader(stream), 1):
                self.assertEqual(step, int(row["step"]))
                self.assertEqual(row["converged"], "True")
                self.assertLessEqual(float(row["energy_residual"]), 1e-6)
                self.assertLessEqual(int(row["inner_iterations"]), cfg["max_iter_per_step"])
                self.assertAlmostEqual(float(row["time_s"]), step * dt, places=12)
                command = 74676.525 + 12159. * math.sin(2200. * step * dt)
                self.assertAlmostEqual(float(row["outlet_pa"]), command, delta=0.01)
                m, e = float(row["mass_kg"]), float(row["energy_j"])
                net = float(row["inlet_kg_s"]) + float(row["outlet_kg_s"])
                q = float(row["net_heat_w"])
                native = (e - energy) / dt - q
                shifted = ((e + shift * m) - (energy + shift * mass)) / dt - (q + shift * net)
                effect = shift * ((m - mass) / dt - net)
                self.assertAlmostEqual(shifted - native, effect, delta=2e-7)
                self.assertAlmostEqual(abs(native), float(row["energy_closure_abs_w"]), places=6)
                self.assertLessEqual(max(abs(native), abs(shifted)), 10.)
                self.assertLessEqual(abs((m - mass) / dt - net) / float(row["inlet_kg_s"]), .005)
                errors.append((abs(native), abs(shifted), abs(effect)))
                mass, energy = m, e
        self.assertEqual(len(errors), cfg["num_time_steps"])
        for i, key in enumerate(("native_defect_w", "shifted_defect_w", "reference_effect_w")):
            values = [e[i] for e in errors]
            self.assertAlmostEqual(max(values), ref["peaks"][key]["value"], delta=2e-7)
            self.assertEqual(values.index(max(values)) + 1, ref["peaks"][key]["step"])

    def test_nozzle_time_series_pressure_and_storage(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "live_comparison.json")["solve"]
        self._check_artifacts(folder / "assets", summary["assets_sha256"])
        raw = _load(folder, summary["spec"])
        self.assertEqual(_physical_sha(raw, summary), summary["physical_sha256"])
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
