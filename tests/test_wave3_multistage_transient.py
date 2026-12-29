"""Wave 3 tests: multistage steady->transient, shared expressions/sinusoidal BCs, transient runner, FFT/Strouhal, and conservation audit."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

from omp_platform.convergence.transient import TransientSample, compute_time_series_stats
from omp_platform.post.solve_evidence import transient_conservation_audit
from omp_platform.post.trn_parser import parse_transient_trn
from omp_platform.store import RunStore
from omp_platform.tx.capabilities import extract_spec_capabilities
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.expressions import NamedExpression, SinusoidalLaw
from omp_platform.tx.regional_spec import NamedExpression as RegionalNamedExpression
from omp_platform.tx.regional_spec import RegionalSpec
from omp_platform.tx.simulation_spec import SimulationSpec, normalize_project
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends.shared_expressions import (
    apply_named_expressions,
    apply_scalar_or_expression,
)
from pyfluent_mcp_compat.backends.steady import apply_restart_transitions, apply_stage
from tests.test_b5_stages import RecordingControl, run_transient_stage
from pyfluent_mcp_compat.server import OmpMcpServer


def _base_v2_nozzle_spec() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "source": {
            "kind": "mesh",
            "rel_path": "inputs/mesh/nozzle.msh.h5",
            "sha256": "a" * 64,
            "dimension": 2,
            "coord_unit": "m",
            "planar_depth": {"value": 1.0, "unit": "m", "origin": "test", "confirmed": True},
        },
        "physics": {
            "time_mode": "steady",
            "solver": "density-based-implicit",
            "turbulence": "sst-k-omega",
            "energy": True,
            "compressible": True,
            "operating_pressure_pa": 101325.0,
        },
        "materials": {
            "air": {
                "name": "air",
                "density_law": "ideal-gas",
                "molecular_weight_kg_kmol": 28.966,
                "viscosity_law": "sutherland",
                "specific_heat_j_kg_k": 1006.43,
                "thermal_conductivity_w_m_k": 0.0242,
            }
        },
        "regions": {"fluid": "air"},
        "boundaries": {
            "inlet": {
                "kind": "pressure-inlet",
                "zone": "pressure_inlet",
                "total_pressure": {"value": 101325.0, "unit": "Pa", "origin": "test", "confirmed": True},
                "temperature_k": 300.0,
                "turbulence_intensity": 0.05,
                "viscosity_ratio": 10.0,
            },
            "outlet": {
                "kind": "pressure-outlet",
                "zone": "pressure_outlet",
                "gauge_pressure": {"value": -26648.475, "unit": "Pa", "origin": "test", "confirmed": True},
                "temperature_k": 300.0,
                "turbulence_intensity": 0.05,
                "viscosity_ratio": 10.0,
            },
            "wall": {
                "kind": "wall",
                "zone": "nozzle_wall",
                "heat_flux_w_m2": 0.0,
            },
        },
        "solution": {
            "initialization": "hybrid",
            "flux_type": "Roe-FDS",
            "courant_number": 5.0,
            "stages": [
                {
                    "iterations": 100,
                    "monitor": None,
                },
                {
                    "time_mode": "transient",
                    "transient_formulation": "second-order-implicit",
                    "inherit_solution": True,
                    "time_step_s": 2.85596e-5,
                    "num_time_steps": 20,
                    "max_iter_per_step": 10,
                    "batch_time_steps": 5,
                    "monitor": None,
                    "boundary_updates": {
                        "outlet": {
                            "gauge_pressure": {
                                "type": "sinusoidal",
                                "mean": -26.648475,
                                "amplitude": 12.159,
                                "frequency_hz": 2200.0,
                                "unit": "kPa",
                            }
                        }
                    },
                },
            ],
        },
        "characteristic_length": {"value": 0.1, "unit": "m", "origin": "test", "confirmed": True},
        "acceptance": {
            "mass_balance_rel_tol": 0.005,
            "energy_balance_abs_tol_w": 10.0,
        },
        "resources": {"max_cores": 2, "max_ram_gb": 8.0},
        "confirmed": True,
        "origin": "wave3-test",
    }


class _FakeValueNode:
    def __init__(self, initial: Any = 0.0) -> None:
        self._val = initial

    def get_state(self) -> Any:
        return self._val

    def set_state(self, val: Any) -> None:
        self._val = val


class _FakeNamedExprGroup:
    def __init__(self) -> None:
        self._items: dict[str, Any] = {}

    def get_object_names(self) -> list[str]:
        return list(self._items.keys())

    def create(self, name: str) -> None:
        self._items[name] = type("ExprObj", (), {"definition": _FakeValueNode("")})()

    def __getitem__(self, name: str) -> Any:
        return self._items[name]


class _FakeSession:
    def __init__(self, *, time_state: str = "steady", p_out: Any = -26648.475) -> None:
        self.dual_time_calls: list[dict[str, Any]] = []
        self._flow_time = 0.0
        self._dt = 0.001
        self._transcript_path: Path | None = None
        self._step_counter = 0
        self._iteration_counter = 0

        po = type(
            "PO",
            (),
            {"momentum": type("M", (), {"gauge_pressure": type("GP", (), {"value": _FakeValueNode(p_out)})()})()},
        )()
        bc_group = {"pressure_outlet": po}
        bcs = type("BCs", (), {"pressure_outlet": bc_group})()
        solver_node = type("Solver", (), {"time": _FakeValueNode(time_state)})()
        general = type("General", (), {"solver": solver_node})()
        self._ne = _FakeNamedExprGroup()
        setup = type("Setup", (), {"general": general, "boundary_conditions": bcs, "named_expressions": self._ne})()

        eq_state = _FakeValueNode({"flow": True, "energy": True})
        disc_state = _FakeValueNode({"mom": "second-order-upwind"})
        tc = type("TC", (), {"time_step_size": _FakeValueNode(self._dt)})()

        def _dual_time_iterate(*, time_step_count: int, max_iter_per_step: int) -> None:
            dt = float(tc.time_step_size.get_state())
            self.dual_time_calls.append({"time_step_count": time_step_count, "max_iter_per_step": max_iter_per_step, "dt": dt})
            lines = ["  iter  continuity  x-velocity  y-velocity  energy  time/iter\n"]
            for _ in range(time_step_count):
                self._step_counter += 1
                self._flow_time += dt
                lines.append(f"Flow time = {self._flow_time:.8e}s, time step = {self._step_counter}\n")
                for inner in range(1, min(4, max_iter_per_step) + 1):
                    self._iteration_counter += 1
                    lines.append(f"  {self._iteration_counter}  1.0e-05  2.0e-06  3.0e-06  1.0e-07  0:00:01  {max_iter_per_step - inner}\n")
                lines.append(f"! {self._iteration_counter} solution is converged\n")
            if self._transcript_path is not None:
                self._transcript_path.write_text("".join(lines), encoding="utf-8")

        rc = type("RC", (), {"transient_controls": tc, "dual_time_iterate": staticmethod(_dual_time_iterate)})()
        controls = type("Controls", (), {"equations": eq_state})()
        methods = type("Methods", (), {"discretization_scheme": disc_state})()
        solution = type("Solution", (), {"run_calculation": rc, "controls": controls, "methods": methods})()
        self.settings = type("Settings", (), {"setup": setup, "solution": solution})()
        self.application_runtime = type("RT", (), {"is_solution_data_available": staticmethod(lambda: True)})()

        outer = self

        class _File:
            def start_transcript(self, *, file_name: str) -> None:
                outer._transcript_path = Path(file_name)

            def stop_transcript(self) -> None:
                outer._transcript_path = None

        self.settings.file = _File()

    def rp_vars(self, name: str) -> Any:
        if name == "flow-time":
            return self._flow_time
        raise KeyError(name)


class TestWave3MultistageTransient(unittest.TestCase):
    # W3-1: Stage-level time_mode, inherit_solution, allowed_transitions & Wave 0 strictness
    def test_multistage_steady_to_transient_spec_and_plan(self) -> None:
        raw = _base_v2_nozzle_spec()
        spec, _ = normalize_project(raw)
        stages = spec["solution"]["stages"]
        self.assertEqual(len(stages), 2)
        self.assertNotIn("time_mode", stages[0])
        self.assertEqual(stages[1]["time_mode"], "transient")
        self.assertIs(stages[1]["inherit_solution"], True)
        self.assertEqual(stages[1]["batch_time_steps"], 5)
        upd = stages[1]["boundary_updates"]["outlet"]
        self.assertIsInstance(upd["gauge_pressure_pa"], str)
        self.assertIn("2200.0[Hz]*t", upd["gauge_pressure_pa"])
        self.assertIn("-26648.475", upd["gauge_pressure_pa"])
        self.assertIn("12159.0", upd["gauge_pressure_pa"])
        self.assertEqual(upd["expressions"]["gauge_pressure_pa"]["type"], "sinusoidal")

        caps = extract_spec_capabilities(spec)
        for cid in (
            "time.steady",
            "time.transient",
            "time.multistage_steady_to_transient",
            "expression.sinusoidal_bc",
            "conservation.transient_storage",
        ):
            self.assertIn(cid, caps)

        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source="inputs/mesh/nozzle.msh.h5")
        solve_ops = [op for op in plan.ops if op.op_type == "solve_stage"]
        self.assertEqual(len(solve_ops), 2)
        self.assertIn("pressure_outlet", solve_ops[1].params["boundary_updates"])
        self.assertEqual(solve_ops[1].params["boundary_updates"]["pressure_outlet"]["kind"], "pressure-outlet")

    def test_wave0_steady_strictness_still_enforced(self) -> None:
        raw = _base_v2_nozzle_spec()
        raw["solution"]["stages"] = [
            {
                "time_step_s": 0.001,
                "num_time_steps": 10,
                "max_iter_per_step": 5,
                "monitor": None,
            }
        ]
        with self.assertRaisesRegex(ValueError, "steady physics forbids transient time-step fields"):
            SimulationSpec.model_validate(raw).normalize()

        raw2 = _base_v2_nozzle_spec()
        raw2["solution"]["stages"][1]["monitor"] = {"batch_iterations": 10}
        with self.assertRaisesRegex(ValueError, "transient_steady_monitor_unsupported"):
            SimulationSpec.model_validate(raw2).normalize()

    def test_source_allowed_transitions_restricted_to_case_data(self) -> None:
        raw = _base_v2_nozzle_spec()
        raw["source"]["allowed_transitions"] = ["steady_to_transient"]
        with self.assertRaisesRegex(ValueError, "allowed_transitions applies only to case_data"):
            SimulationSpec.model_validate(raw)

        raw_cd = _base_v2_nozzle_spec()
        raw_cd["source"] = {
            "kind": "case_data",
            "rel_path": "inputs/case/nozzle.cas.h5",
            "sha256": "a" * 64,
            "data_rel_path": "inputs/case/nozzle.dat.h5",
            "data_sha256": "b" * 64,
            "dimension": 2,
            "coord_unit": "m",
            "planar_depth": {"value": 1.0, "unit": "m", "origin": "test", "confirmed": True},
            "allowed_transitions": ["steady_to_transient", "bc_expression_update"],
        }
        raw_cd["physics"]["time_mode"] = "transient"
        raw_cd["solution"]["initialization"] = "resume"
        raw_cd["solution"]["stages"] = [raw_cd["solution"]["stages"][1]]
        spec, _ = normalize_project(raw_cd)
        self.assertEqual(spec["source"]["allowed_transitions"], ["steady_to_transient", "bc_expression_update"])

    def test_regional_stage_steady_vs_explicit_transient_validation(self) -> None:
        self.assertIs(NamedExpression, RegionalNamedExpression)
        base = {
            "schema_version": 3,
            "execution": "regional_solve",
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/mesh/box.msh.h5",
                "sha256": "a" * 64,
                "dimension": 2,
                "coord_unit": "m",
                "planar_depth": {"value": 1.0, "unit": "m", "origin": "t", "confirmed": True},
            },
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": True, "operating_pressure_pa": 101325.0},
            "materials": {"air": {"kind": "fluid", "name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5, "specific_heat_j_kg_k": 1006.0, "thermal_conductivity_w_m_k": 0.025}},
            "regions": {"fluid": {"kind": "fluid", "zone": "fluid", "material": "air"}},
            "boundaries": {"w": {"kind": "wall", "zone": "w", "region": "fluid", "heat_flux_w_m2": 0.0}},
            "closed_sections": [
                {"name": "cx", "axis": 0, "origin_m": [0.5, 0.5]},
                {"name": "cy", "axis": 1, "origin_m": [0.5, 0.5]},
            ],
            "metrics": {
                "t_avg": {"scope": "region", "role": "fluid", "field": "temperature_k", "reduction": "volume_average", "absolute_tol": 1e-3, "relative_tol": 1e-3}
            },
            "solution": {
                "initialization": "hybrid",
                "stages": [{"time_step_s": 0.01, "num_time_steps": 5, "max_iter_per_step": 5, "monitor": None}],
            },
            "characteristic_length": {"value": 1.0, "unit": "m", "origin": "t", "confirmed": True},
            "acceptance": {"energy_balance_abs_tol_w": 1.0, "closed_section_abs_tol_kg_s": 1e-5},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0},
            "confirmed": True,
            "origin": "test",
        }
        # Steady stage (no time_mode="transient") still forbids transient fields
        with self.assertRaisesRegex(ValueError, "regional steady stage forbids transient"):
            RegionalSpec.model_validate(base).normalize()

        # Explicit stage-level steady-to-transient handoff in v3 now validates cleanly
        import copy as _copy
        multi = _copy.deepcopy(base)
        multi["solution"]["stages"] = [
            {"iterations": 50},
            {"time_mode": "transient", "time_step_s": 0.01, "num_time_steps": 5, "max_iter_per_step": 5, "monitor": None},
        ]
        norm = RegionalSpec.model_validate(multi).normalize()
        self.assertEqual(norm["solution"]["stages"][1]["time_mode"], "transient")
        self.assertNotIn("monitor", norm["solution"]["stages"][1])

    # W3-2: Shared NamedExpression, ExpressionRef, SinusoidalLaw, and Backend Adapter
    def test_expression_validation_blocks_injection_and_undeclared_names(self) -> None:
        with self.assertRaisesRegex(ValueError, "forbidden token"):
            NamedExpression(definition="100[Pa]; exec('rm')")
        with self.assertRaisesRegex(ValueError, "unbalanced parentheses"):
            NamedExpression(definition="(100 + 10*sin(2*pi*t)")
        with self.assertRaisesRegex(ValueError, "incompatible"):
            SinusoidalLaw(type="sinusoidal", mean=1.0, amplitude=0.1, frequency_hz=10.0, unit="m/s").compile_si(
                "Pa", field_path="boundaries.outlet.gauge_pressure"
            )

        raw = _base_v2_nozzle_spec()
        raw["boundaries"]["outlet"]["gauge_pressure"] = {"type": "expression", "expression": "missing_expr_name"}
        with self.assertRaisesRegex(ValueError, "undeclared named expression"):
            SimulationSpec.model_validate(raw).normalize()

        raw["named_expressions"] = {
            "p_out_law": {"definition": "(0.12*sin(2200[Hz]*t) + 0.737)*101325.0[Pa]"}
        }
        raw["boundaries"]["outlet"]["gauge_pressure"] = {"type": "expression", "expression": "p_out_law"}
        spec, _ = normalize_project(raw)
        self.assertEqual(spec["boundaries"]["outlet"]["gauge_pressure_pa"], "p_out_law")
        self.assertTrue(spec["named_expressions"]["p_out_law"]["definition"].startswith("(0.12*sin"))

    def test_time_switch_restores_frozen_monitors_without_repairing_later_drift(self) -> None:
        session = _FakeSession()
        energy = SimpleNamespace(monitor=_FakeValueNode(False), check_convergence=_FakeValueNode(False),
                                 absolute_criteria=_FakeValueNode(1e-3))
        session.settings.solution.monitor = SimpleNamespace(residual=SimpleNamespace(equations={"energy": energy}))
        settings = {"physics": {"time_mode": "steady"}, "residual_criteria": {"energy": 1e-6}}
        params = {"time_mode": "transient", "equations": {}, "discretization": {}}
        apply_stage(session, params, settings=settings, guard=RecordingControl())
        self.assertIs(energy.monitor.get_state(), True)
        self.assertIs(energy.check_convergence.get_state(), True)
        self.assertEqual(energy.absolute_criteria.get_state(), 1e-6)
        energy.absolute_criteria.set_state(1e-3)
        apply_stage(session, params, settings=settings, guard=RecordingControl())
        self.assertEqual(energy.absolute_criteria.get_state(), 1e-3)

    def test_shared_expression_and_stage_transition_adapters(self) -> None:
        session = _FakeSession(time_state="steady", p_out=-26648.475)
        observed: dict[str, Any] = {}
        guard = RecordingControl()
        apply_named_expressions(
            session,
            {"p_out_sin": {"definition": "(-26648.475 + 12159.0*sin(2*pi*2200.0[Hz]*t))[Pa]"}},
            guard=guard,
            observed=observed,
        )
        self.assertTrue(observed["named_expression.p_out_sin"].startswith("(-26648.475"))
        apply_named_expressions(
            session,
            {"p_out_sin": {"definition": "(-26648.475 + 12159.0*sin(2*pi*2200.0[Hz]*t))[Pa]"}},
            guard=None,
        )
        node = session.settings.setup.boundary_conditions.pressure_outlet["pressure_outlet"].momentum.gauge_pressure.value
        self.assertEqual(apply_scalar_or_expression(node, "p_out_sin", guard=guard, key="p_out"), "p_out_sin")
        self.assertEqual(apply_scalar_or_expression(node, "p_out_sin", guard=None, key="p_out"), "p_out_sin")

        session2 = _FakeSession(time_state="steady", p_out=-26648.475)
        settings = {
            "physics": {"time_mode": "steady"},
            "conditions": {"pressure_outlet": {"kind": "pressure-outlet", "gauge_pressure_pa": -26648.475}},
        }
        methods: dict[str, Any] = {}
        apply_stage(
            session2,
            {
                "time_mode": "transient",
                "transient_formulation": "second-order-implicit",
                "boundary_updates": {
                    "pressure_outlet": {
                        "kind": "pressure-outlet",
                        "role": "outlet",
                        "gauge_pressure_pa": "(-26648.475 + 12159.0*sin(2*pi*2200.0[Hz]*t))[Pa]",
                    }
                },
                "equations": {},
                "discretization": {},
            },
            settings=settings,
            methods=methods,
            guard=guard,
        )
        self.assertEqual(session2.settings.setup.general.solver.time.get_state(), "unsteady-2nd-order")
        self.assertEqual(settings["physics"]["time_mode"], "transient")
        self.assertEqual(len(methods["stage_transitions"]), 2)
        self.assertEqual(methods["stage_transitions"][0]["transition"], "steady_to_transient")
        self.assertEqual(methods["stage_transitions"][1]["transition"], "bc_expression_update")

        session3 = _FakeSession(time_state="steady", p_out=-26648.475)
        restart_settings = {
            "allowed_transitions": ["steady_to_transient", "bc_expression_update"],
            "physics": {"time_mode": "transient", "transient_formulation": "second-order-implicit"},
            "named_expressions": {"p_wave": {"definition": "(-26648.475 + 12159.0*sin(2*pi*2200.0[Hz]*t))[Pa]"}},
            "conditions": {
                "pressure_outlet": {
                    "kind": "pressure-outlet",
                    "gauge_pressure_pa": "p_wave",
                    "expressions": {"gauge_pressure_pa": {"type": "named_expression_ref", "name": "p_wave"}},
                }
            },
        }
        rt_methods: dict[str, Any] = {}
        trs = apply_restart_transitions(session3, restart_settings, rt_methods, guard=guard)
        self.assertEqual(len(trs), 2)
        self.assertEqual(session3.settings.setup.general.solver.time.get_state(), "unsteady-2nd-order")
        self.assertEqual(
            session3.settings.setup.boundary_conditions.pressure_outlet["pressure_outlet"].momentum.gauge_pressure.value.get_state(),
            "p_wave",
        )

    # W3-3: Dedicated transient .trn parser, FFT/Strouhal, batch runner, solve_monitor, and conservation audit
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

    def test_run_transient_stage_batches_cfl_history_and_solve_monitor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            run_dir = tmp_path / "run_tr"
            store = RunStore(run_dir)
            store.init_run(decision="wave3_transient_test")

            session = _FakeSession(time_state="unsteady-2nd-order")
            checkpoints: list[str] = []

            class _FakeBackend:
                _explicit_work_dir = run_dir

                def checkpoint(self, label: str) -> str:
                    checkpoints.append(label)
                    return f"ckpt-{label}"

            class _FakeGuard(RecordingControl):
                tx_id = "tx-w3"
                segmented = False

            report_events = []

            class Objects(dict):
                def get_object_names(self):
                    return list(self)

                def create(self, name):
                    if not self:
                        report_events.append(("start", len(checkpoints)))
                    self[name] = SimpleNamespace(report_type=_FakeValueNode(None), surface_names=_FakeValueNode([]))
                    return self[name]

                def __delitem__(self, key):
                    super().__delitem__(key)
                    if not self:
                        report_events.append(("stop", len(checkpoints)))

            # Supply native SDK nodes, not a replacement verifier or a prepared sample.
            node, val = SimpleNamespace, _FakeValueNode
            setup, sol = session.settings.setup, session.settings.solution
            setup.general.solver.type = val("pressure-based")
            setup.general.operating_conditions = node(operating_pressure=val(101325.))
            setup.models = node(viscous=node(model=val("laminar")), energy=node(enabled=val(False)),
                                species=node(model=node(option=val("off"))))
            setup.reference_values = node(length=val(.1), velocity=val(1.))
            setup.cell_zone_conditions = node(fluid=Objects(core=node(general=node(material=val("gas")))), solid=Objects())
            setup.materials = node(fluid=Objects(gas=node(density=node(option=val("constant"), value=val(1.)),
                                                         viscosity=node(option=val("constant"), value=val(.001)))))
            setup.boundary_conditions.pressure_inlet = Objects(inlet=node(momentum=node(gauge_total_pressure=node(value=val(2.)))))
            setup.boundary_conditions.pressure_outlet = Objects(outlet=node(momentum=node(gauge_pressure=node(value=val(0.)))))
            setup.boundary_conditions.wall = Objects(body=node(momentum=node(shear_condition=val("No Slip"))))
            session.fields = node(reduction=node(volume_integral=lambda **kw: 1.))
            sol.monitor = node(residual=node(equations=val({})))
            sol.methods.p_v_coupling = node(is_active=lambda: False)
            sol.controls.under_relaxation = node(is_active=lambda: True, get_state=lambda: {"mom": .7})
            sol.controls.relaxation_factor = sol.controls.p_v_controls = sol.controls.pseudo_time_explicit_relaxation_factor = node(is_active=lambda: False)
            lift = node(zones=val(["body"]), scaled=val(True), force_vector=val([0., 1., 0.]))
            surface = Objects()

            def compute(report_defs):
                if report_defs == ["lift_coeff"]:
                    return [{"lift_coeff": [.25 * math.sin(math.tau * 5. * session._flow_time), 0]}]
                flux = {"inlet": .5, "outlet": -.5}
                return [{name: [flux[surface[name].surface_names.get_state()[0]]]} for name in report_defs]

            guard = _FakeGuard()
            settings = {
                "physics": dict(solver="pressure-based", time_mode="transient", energy=False,
                                operating_pressure_pa=101325., turbulence="laminar"),
                "material": dict(name="gas", density_kg_m3=1., viscosity_pa_s=.001),
                "regions": ["core"],
                "conditions": dict(inlet=dict(kind="pressure-inlet", total_pressure_pa=2.),
                                   outlet=dict(kind="pressure-outlet", gauge_pressure_pa=0.), body=dict(kind="wall")),
                "reference_values": {"length_m": 0.1, "velocity_m_s": 1.0},
                "measurements": {"lift_coeff": dict(kind="force", quantity="lift_coefficient",
                                                    zones=["body"], force_vector=[0., 1., 0.])},
            }
            params = {
                "time_step_s": 0.01,
                "num_time_steps": 40,
                "max_iter_per_step": 10,
                "batch_time_steps": 5,
                "transient_monitor": {
                    "batch_time_steps": 5,
                    "burn_in_time_s": 0.0,
                    "min_window_s": 0.10,
                    "min_samples": 4,
                    "mean_rel_tol": 0.5,
                    "mean_abs_tol": 0.5,
                    "max_cfl": 2.0,
                    "min_cell_size_m": 0.01,
                    "characteristic_velocity_m_s": 1.0,
                    "fft_measurement": "lift_coeff",
                },
            }
            reports = node(lift=Objects(lift_coeff=lift), surface=surface, compute=compute)
            with patch.object(sol, "report_definitions", reports, create=True):
                methods = {}
                res = run_transient_stage(_FakeBackend(), session, params, settings, 0, guard, methods, [], run_dir=run_dir, final=True)
                self.assertEqual(methods["settings_audit"][-1]["observed_setup"]["force_reports"]["lift_coeff"]["zones"], ["body"])

                self.assertEqual([c["time_step_count"] for c in session.dual_time_calls], [5] * 8)
                self.assertEqual(len(checkpoints), 3)
                self.assertEqual(report_events, [(event, i) for i in range(4) for event in ("start", "stop")])
                self.assertEqual(res["mode"], "transient")
                self.assertEqual(res["steps_completed"], 40)
                self.assertIs(res["all_steps_converged"], True)
                self.assertEqual(res["cfl_check"]["verdict"], Verdict.EVIDENCE_COMPLETE.value)
                self.assertAlmostEqual(res["cfl_check"]["cfl"], 1.0)
                self.assertEqual(res["stats_window"]["verdict"], Verdict.EVIDENCE_COMPLETE.value)
                th_file = run_dir / res["time_history_rel_path"]
                self.assertTrue(th_file.is_file())
                lines = [json.loads(ln) for ln in th_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual(len(lines), 8)
                self.assertAlmostEqual(lines[-1]["flow_time_s"], 0.40, places=6)

                server = OmpMcpServer(allowed_roots=[tmp_path])
                mon = server.call_tool("solve_monitor", {"run_dir": str(run_dir)})
                self.assertEqual(mon["status"], "ok")
                self.assertEqual(mon["transient"]["sample_count"], 8)
                self.assertAlmostEqual(mon["transient"]["latest"]["flow_time_s"], 0.40, places=6)

                bad_params = {**params, "transient_monitor": {**params["transient_monitor"], "max_cfl": 0.5}}
                with self.assertRaisesRegex(ValueError, "cfl_budget_exceeded"):
                    run_transient_stage(_FakeBackend(), session, bad_params, settings, 1, guard, {}, [], run_dir=run_dir)

                # A truncated SP0 batch can have the expected number of residual
                # groups yet lack its final physical-time marker.
                truncated = _FakeSession(time_state="unsteady-2nd-order")
                stop = truncated.settings.file.stop_transcript

                def close_truncated():
                    path = truncated._transcript_path
                    stop()
                    path.write_text(
                        "  iter  continuity  x-velocity  y-velocity  energy  time/iter\n"
                        "  1  1.0e-05  2.0e-06  3.0e-06  1.0e-07  0:00:01  4\n",
                        encoding="utf-8",
                    )

                truncated.settings.file.stop_transcript = close_truncated
                incomplete = tmp_path / "incomplete"
                one = dict(params, num_time_steps=1, batch_time_steps=1)
                with self.assertRaisesRegex(ValueError, "incomplete_transient_transcript"):
                    run_transient_stage(_FakeBackend(), truncated, one, settings, 0, guard, {}, [], run_dir=incomplete)
                self.assertFalse((incomplete / "solve/time_history.jsonl").exists())

                def close_missing_iterations():
                    path = truncated._transcript_path
                    close_truncated()
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write("! 1 solution is converged\nFlow time = 0.02s, time step = 2\n")

                truncated.settings.file.stop_transcript = close_missing_iterations
                missing = tmp_path / "missing-iterations"
                with self.assertRaisesRegex(ValueError, "invalid_transient_iteration_evidence:iteration_budget"):
                    run_transient_stage(_FakeBackend(), truncated, one, settings, 0, guard, {}, [], run_dir=missing)
                self.assertFalse((missing / "solve/time_history.jsonl").exists())

    def test_transient_conservation_audit_honest_unknown_and_closure(self) -> None:
        spec, _ = normalize_project(_base_v2_nozzle_spec())
        fluxes = {
            "pressure_inlet": {"mass_flow_kg_s": 0.52, "heat_rate_w": 120.0},
            "pressure_outlet": {"mass_flow_kg_s": -0.50, "heat_rate_w": -100.0},
            "nozzle_wall": {"heat_rate_w": 0.0},
        }
        unk = transient_conservation_audit(spec, fluxes)
        self.assertEqual(unk["overall_verdict"], Verdict.UNKNOWN.value)
        self.assertEqual(unk["reason"], "missing_transient_storage_evidence")
        self.assertAlmostEqual(unk["boundary_net_mass_kg_s"], 0.02, places=12)
        self.assertIsNone(unk["storage_rate_kg_s"])

        ok = transient_conservation_audit(
            spec,
            fluxes,
            storage_rate_kg_s=0.0201,
            storage_energy_rate_w=22.0,
            time_window_s=0.001,
        )
        self.assertEqual(ok["overall_verdict"], Verdict.EVIDENCE_COMPLETE.value)
        self.assertEqual(ok["reason"], "transient_conservation_verified")

        fail = transient_conservation_audit(
            spec,
            fluxes,
            storage_rate_kg_s=-0.05,
            storage_energy_rate_w=20.0,
        )
        self.assertEqual(fail["overall_verdict"], Verdict.FAIL.value)
        self.assertEqual(fail["reason"], "transient_conservation_imbalance")


if __name__ == "__main__":
    unittest.main()
