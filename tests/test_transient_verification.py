"""Offline replay of transient observations. No solver or license required."""
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from omp_platform.post.port_transport import estimate_port_transport
from omp_platform.post.solve_evidence import _first_order_balances, _replay_transient_batch
from omp_platform.post.trn_parser import parse_transient_trn
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.transient_runner import _checkpoint_batches, _inventory, _storage_rate
from pyfluent_mcp_compat.backends.measurements import configure_measurements, evaluate_measurements
from pyfluent_mcp_compat.backends.shared_expressions import boundary_value
from pyfluent_mcp_compat.backends.shared_physics import energy_options
from pyfluent_mcp_compat.backends.steady import _pseudo_time_node, _retain_coupled_controls
from pyfluent_mcp_compat.universal import _fluid_inventory_check


ROOT = Path(__file__).resolve().parents[1]
NOZZLE = ROOT / "demo/aero-compressible-transient/09-transient-compressible-nozzle"
CYLINDER = ROOT / "tests/fixtures/cylinder_re100"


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
    def test_time_switch_retains_audited_coupled_settings(self):
        flow = Value("PISO")
        pv = Value({"flow_courant_number": 50.})
        sol = SimpleNamespace(methods=SimpleNamespace(p_v_coupling=SimpleNamespace(flow_scheme=flow)),
                              controls=SimpleNamespace(p_v_controls=pv))
        controls = {"relaxation": {"p_v_controls": {"flow_courant_number": 200.}}}
        _retain_coupled_controls(sol, controls)
        self.assertEqual(flow.value, "Coupled")
        self.assertEqual(pv.value, controls["relaxation"]["p_v_controls"])
        pv.value = {"flow_courant_number": 50.}
        pv.set_state = lambda _: None
        with self.assertRaisesRegex(ValueError, "flow_courant_number"):
            _retain_coupled_controls(sol, controls)

    def test_port_estimator_recovers_linear_heat_and_normal_stress_on_unit_cell(self):
        points = np.array([[x, y, z] for z in (0., 1.) for y in (0., 1.) for x in (0., 1.)])
        faces = [np.array(face) for face in ([0, 2, 6, 4], [1, 5, 7, 3], [0, 4, 5, 1],
                                             [2, 3, 7, 6], [0, 1, 3, 2], [4, 6, 7, 5])]
        zones = {"left": (slice(0, 1), False), "right": (slice(1, 2), False)}
        topology = points, faces, zones, np.zeros(6, int), -np.ones(6, int)
        x = points[faces].mean(axis=1)[:, 0]
        surface = dict(T=300 + 2*x, U=1 + 3*x, V=0*x, W=0*x)
        cells = dict(T=[301.], U=[2.5], V=[0.], W=[0.], MU_LAM=[1.], MU_T=[.5])
        def estimate():
            return estimate_port_transport(topology, cells, surface, zones,
                                           cp=4., conductivity=2., turbulent_prandtl=1.)
        results = estimate()
        for scheme in ("least_squares", "green_gauss"):
            self.assertAlmostEqual(results["left"][scheme]["conduction_w"], -8.)
            self.assertAlmostEqual(results["right"][scheme]["conduction_w"], 8.)
            self.assertAlmostEqual(results["left"][scheme]["viscous_work_w"], -6.)
            self.assertAlmostEqual(results["right"][scheme]["viscous_work_w"], 24.)
        surface["T"][0] = np.nan
        with self.assertRaisesRegex(ValueError, "gradient_sample"):
            estimate()

    def test_first_order_handoff_imbalance_is_not_hidden_by_passing_last_step(self):
        spec = dict(physics={"energy": True}, tolerances=dict(mass_balance_rel_tol=.005,
                    energy_balance_abs_tol_w=10.), bindings={"a": {"zone": "port"}},
                    boundaries={"a": {"kind": "pressure-inlet"}})
        batches = [dict(inventory=dict(mass_kg=i, energy_j=i*5.), fluxes={
            "port": dict(mass_flow_kg_s=1., heat_rate_w=5.)}) for i in (2, 3)]
        start = dict(mass_kg=1., energy_j=30.)
        stage = dict(initial_inventory=start, batches=batches)
        def results():
            return [b["overall_verdict"] for b in _first_order_balances(spec, stage, {"time_step_s": 1.})]
        self.assertEqual(results(), ["FAIL", "EVIDENCE-COMPLETE"])
        del start["energy_j"]
        self.assertEqual(results(), ["UNKNOWN", "EVIDENCE-COMPLETE"])

    def test_pressure_based_heating_requires_readback_and_active_selector(self):
        raw = json.loads((NOZZLE / "spec_extended.json").read_bytes())
        raw["physics"]["viscous_heating"] = True
        with self.assertRaisesRegex(ValueError, "pressure-based"):
            normalize_project(raw)
        raw["physics"]["solver"] = "pressure-based"
        del raw["solution"]["flux_type"]
        spec, _ = normalize_project(raw)
        self.assertIs(spec["physics"]["viscous_heating"], True)
        heating = Value(False)
        heating.is_active = lambda: True
        heating.is_read_only = lambda: False
        off = SimpleNamespace(is_active=lambda: False)
        opts = SimpleNamespace(is_active=lambda: True, viscous_heating=heating)
        energy = SimpleNamespace(is_active=lambda: True, viscous_dissipation=off,
                                 pressure_work=off, kinetic_energy=off, inlet_diffusion=off)
        models = SimpleNamespace(viscous=SimpleNamespace(options=opts), energy=energy)
        with self.assertRaisesRegex(ValueError, "unverified"):
            energy_options(models, write=False)
        self.assertFalse(heating.value)
        self.assertEqual(energy_options(models, write=True), {"viscous_heating": True})
        heating.value = False
        heating.is_read_only = lambda: True
        with self.assertRaisesRegex(ValueError, "unverified"):
            energy_options(models, write=True)
        opts.viscous_heating = off
        with self.assertRaisesRegex(ValueError, "unverified"):
            energy_options(models, write=False)
        group = SimpleNamespace(coupled_solver=heating, segregated_solver=off)
        self.assertIs(_pseudo_time_node(group), heating)
        group.segregated_solver = heating
        with self.assertRaisesRegex(ValueError, "one_active"):
            _pseudo_time_node(group)

    def test_sampling_and_intermediate_checkpoints_are_independent(self):
        self.assertEqual(_checkpoint_batches(12000, 8), {375, 750, 1125})
        self.assertEqual(_checkpoint_batches(100, 1), {25, 50, 75})
        self.assertEqual(_checkpoint_batches(5, 5), set())
        self.assertEqual(_checkpoint_batches(11, 5), {1, 2})

    def test_official_pressure_and_frozen_surfaces(self):
        raw = json.loads((NOZZLE / "spec.json").read_bytes())
        spec, _ = normalize_project(raw)
        cad, _ = normalize_project(json.loads((NOZZLE / "mesh_spec.json").read_bytes()))
        mesh = compile_transaction_plan(cad, {"build_mesh": True}, registered_source=cad["source"]["rel_path"])
        solve = compile_transaction_plan(spec, {"solve_spec": True}, registered_source=spec["source"]["rel_path"])
        self.assertEqual(solve.expected_readback["boundary_zones"]["solid:1"], "wall")
        self.assertEqual(solve.ops[1].params["conditions"]["solid:1"]["heat_flux_w_m2"], 0.)
        self.assertEqual(mesh.ops[0].op_type, "build_mesh")
        self.assertEqual(spec["physics"]["operating_pressure_pa"], 0.)
        self.assertEqual(spec["boundaries"]["outlet"]["gauge_pressure_pa"], 74666.3925)
        stage = spec["solution"]["stages"][1]
        law = stage["boundary_updates"]["outlet"]["expressions"]["gauge_pressure_pa"]
        update = stage["boundary_updates"]["outlet"]
        self.assertEqual(boundary_value(update, "gauge_pressure_pa"),
                         "(74676.525 + 12159.0*sin(2200.0[Hz]*t))*1.0[Pa]")
        self.assertEqual(update["gauge_pressure_pa"], law["compiled_expression"])
        with self.assertRaisesRegex(ValueError, "mismatch"):
            boundary_value(dict(update, gauge_pressure_pa="0[Pa]"), "gauge_pressure_pa")
        for k in range(101):
            t = k * stage["time_step_s"]
            p = law["mean_si"] + law["amplitude_si"] * math.sin(math.tau * law["frequency_hz"] * t)
            self.assertAlmostEqual(p, (0.12 * math.sin(2200 * t) + 0.737) * 101325.)
        self.assertAlmostEqual(t * law["frequency_hz"], 1., places=4)
        self.assertEqual(stage["batch_time_steps"], 1)
        reports = SimpleNamespace(surface=Collection(), compute=lambda report_defs: [{n: [float(i+1)]}
                                                                         for i, n in enumerate(report_defs)])
        surfaces = SimpleNamespace(plane_surface=Collection())
        session = SimpleNamespace(settings=SimpleNamespace(results=SimpleNamespace(surfaces=surfaces),
                                     solution=SimpleNamespace(report_definitions=reports)))
        targets = spec["measurements"]
        receipt = configure_measurements(session, targets, write=True)
        self.assertEqual(receipt, configure_measurements(session, targets, write=False))
        self.assertEqual(set(evaluate_measurements(session, targets)), set(targets))
        surfaces.plane_surface["omp_plane_throat_p"].x.set_state(.14)
        with self.assertRaisesRegex(ValueError, "position"):
            configure_measurements(session, targets, write=False)
        raw["measurements"]["throat_p"]["role"] = "outlet"
        with self.assertRaisesRegex(ValueError, "one target"):
            normalize_project(raw)

    def test_re100_sampling_and_dimensionless_reference(self):
        raw = json.loads((CYLINDER / "spec.json").read_bytes())
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source=spec["source"]["rel_path"])
        ref = spec["reference_values"]
        self.assertEqual(ref["density_kg_m3"] * ref["velocity_m_s"] * ref["length_m"] /
                         spec["fluid"]["viscosity_pa_s"], 100.)
        stage = plan.ops[-2].params
        policy = stage["transient_monitor"]
        self.assertEqual(policy["fft_measurement"], "cl")
        self.assertEqual(spec["measurements"]["cl"]["zones"], ["cylinder"])
        self.assertEqual(spec["measurements"]["cd"]["force_vector"], [1., 0.])
        self.assertAlmostEqual(stage["time_step_s"] * policy["batch_time_steps"], .2)
        self.assertGreater(stage["time_step_s"] * stage["num_time_steps"] - policy["burn_in_time_s"],
                           policy["min_window_s"])

    def test_light_re100_keeps_flow_and_records_complete_window(self):
        original, _ = normalize_project(json.loads((CYLINDER / "spec.json").read_bytes()))
        light, _ = normalize_project(json.loads((CYLINDER / "spec_light.json").read_bytes()))
        for key in ("physics", "fluid", "boundaries", "measurements", "reference_values", "tolerances"):
            self.assertEqual(original[key], light[key], key)
        stage = light["solution"]["stages"][0]
        tm = stage["transient_monitor"]
        self.assertEqual(stage["num_time_steps"] / tm["batch_time_steps"], 400)
        self.assertEqual(stage["time_step_s"] * tm["batch_time_steps"], .5)
        self.assertEqual(stage["time_step_s"] * stage["num_time_steps"] - tm["burn_in_time_s"], 100.)
        self.assertEqual(_checkpoint_batches(stage["num_time_steps"], tm["batch_time_steps"]), {100, 200, 300})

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
                            path, {"all_inner_converged": True}, {"max_iter_per_step": 2},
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
                        _replay_transient_batch(path, {}, {"max_iter_per_step": 2}, rejected=[])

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

    def test_storage_cannot_be_inferred_from_boundary_flux(self):
        settings = {"regions": ["gas"], "physics": {"energy": True}}
        values = iter([2., 10., 3., 14., 5., 22.])
        zone = object()

        def reduce_field(*, expression, locations):
            self.assertEqual(locations, [zone])
            self.assertIn(expression, ("Density", "Density * SpecificTotalEnthalpy - AbsolutePressure"))
            return next(values)

        reduction = SimpleNamespace(volume_integral=reduce_field)
        setup = SimpleNamespace(cell_zone_conditions=SimpleNamespace(fluid={"gas": zone}))
        session = SimpleNamespace(fields=SimpleNamespace(reduction=reduction), settings=SimpleNamespace(setup=setup))
        rows = [dict(step_count=1, time_step_s=.5, inventory=_inventory(session, settings)) for _ in range(3)]
        first = _storage_rate(rows, "first-order-implicit")
        second = _storage_rate(rows, "second-order-implicit")
        self.assertEqual(first["storage_rate_kg_s"], 4.)
        self.assertEqual(first["storage_energy_rate_w"], 16.)
        self.assertEqual(second["storage_rate_kg_s"], 5.)
        self.assertEqual(second["storage_energy_rate_w"], 20.)
        rows[-1]["inventory"] = _inventory(object(), settings)
        self.assertNotIn("storage_rate_kg_s", _storage_rate(rows, "first-order-implicit"))
        rows[-1]["step_count"] = 2
        self.assertFalse(_storage_rate(rows, "first-order-implicit"))
        reduction.volume_integral = lambda **kwargs: math.nan
        with self.assertRaisesRegex(ValueError, "invalid_inventory"):
            _inventory(session, settings)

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
