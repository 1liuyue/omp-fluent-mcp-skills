"""Only monitored, replayable final states count toward the public case total."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from demo import replay_live
from omp_platform.jobs.convergence import Convergence
from omp_platform.tx.simulation_spec import normalize_project
from tests.test_b5_stages import RecordingControl


class LiveDemoReplay(unittest.TestCase):
    def test_delivery_requires_all_gates_and_a_current_registered_report(self):
        from omp_platform.store import sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            store = Mock(run_dir=Path(tmp).resolve())
            gates = [dict(gate_id=k, verdict=replay_live.COMPLETE) for k in replay_live.GATES]
            store.list_gates.return_value = gates[:-1]
            self.assertEqual(replay_live.delivery_check(store)["verdict"], "UNKNOWN")
            store.list_gates.return_value = gates
            store.list_artifacts.return_value = []
            self.assertEqual(replay_live.delivery_check(store)["reason"], "missing_report")
            report = store.run_dir / "result/report.md"
            report.parent.mkdir()
            report.write_bytes(b"report")
            store.list_artifacts.return_value = [dict(rel_path="result/report.md", sha256=sha256_file(report), pruned=False)]
            with patch.object(replay_live, "check_report_sync", return_value={"status": "stale"}):
                self.assertEqual(replay_live.delivery_check(store)["reason"], "report_not_current")
            report.write_bytes(b"drift")
            self.assertEqual(replay_live.delivery_check(store)["verdict"], "FAIL")

    def test_linear_solve_cannot_loosen_or_switch_to_an_inactive_control(self):
        from pyfluent_mcp_compat.backends.steady import _coupled_amg
        from omp_platform.tx.spec_fields import Solution

        for coupling, value in (("SIMPLE", .01), ("Coupled", 0.), ("Coupled", 1.)):
            with self.assertRaises(ValueError):
                Solution(initialization="standard", stages=[dict(iterations=100)],
                         coupling=coupling, coupled_amg_termination=value)
        sol = MagicMock()
        mg = sol.controls.advanced.multi_grid.mg_controls
        mg.get_state.return_value = {"flow": {"termination_criteria": .1}}
        with self.assertRaisesRegex(ValueError, "cannot_loosen"):
            _coupled_amg(sol, .2, guard=RecordingControl())
        node = mg["flow"].termination_criteria
        node.get_state.side_effect = [.1, .001, .1]
        self.assertEqual(_coupled_amg(sol, .001, guard=RecordingControl()), dict(equation="flow", value=.001))
        node.set_state.assert_called_once_with(.001)
        with self.assertRaisesRegex(ValueError, "expected"):
            _coupled_amg(sol, .001, guard=None)
        mg.get_state.return_value = {"k": {"termination_criteria": .1}}
        with self.assertRaisesRegex(ValueError, "unavailable"):
            _coupled_amg(sol, .001, guard=RecordingControl())

    def test_farfield_monitor_and_replay_share_reference_flux(self):
        from omp_platform.post.solve_evidence import conservation_metrics
        from omp_platform.tx.case_spec_ir import compile_transaction_plan

        path = replay_live.INDEX.parent / "aero-compressible-transient/08-external-compressible-flow/legacy_spec.json"
        raw = json.loads(path.read_bytes())
        raw["solution"]["stages"][0]["monitor"] = {"observables": {
            "temperature": dict(role="farfield", field="temperature_k", absolute_tol=.01, relative_tol=0.)}}
        raw["characteristic_length"]["value"] = 2.
        raw.pop("measurements")
        for reference in ("complete", "partial", "absent"):
            if reference == "partial":
                raw["reference_values"] = {"length_m": 2.}
            elif reference == "absent":
                raw.pop("reference_values")
            spec, _ = normalize_project(raw)
            plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source=spec["source"]["rel_path"])
            settings = next(op.params for op in plan.ops if op.op_type == "configure_flow")
            policy = spec["solution"]["stages"][0]["monitor"]
            fluxes = {z: dict(heat_rate_w=0.) for z, bc in settings["conditions"].items()
                      if bc["kind"] == "wall"}
            fluxes["farfield"] = dict(mass_flow_kg_s=.01, temperature_k=300., heat_rate_w=0.)
            metrics = conservation_metrics(spec, fluxes)
            if reference == "complete":
                ref = spec["reference_values"]
                self.assertAlmostEqual(metrics["mass_balance_rel_err"],
                                       .01 / (ref["density_kg_m3"] * ref["velocity_m_s"] * ref["area_m2"]))
            for tracker in (Convergence.for_settings(policy, settings), Convergence.from_spec(spec, 0)):
                sample = tracker.sample(dict.fromkeys(policy["residual_limits"], 1.e-9), fluxes, 0., iteration=10)
                self.assertEqual(sample["metrics"], metrics)

    def test_turbulence_relaxation_is_scoped_to_the_active_equations(self):
        path = replay_live.INDEX.parent / "aero-compressible-transient/08-external-compressible-flow/legacy_spec.json"
        raw = json.loads(path.read_bytes())
        stage = raw["solution"]["stages"][0]
        stage.update(monitor={}, relaxation={"k": .4})
        with self.assertRaisesRegex(ValueError, "pseudo time off"):
            normalize_project(raw)
        raw["solution"]["pseudo_time_method"] = "off"
        spec, _ = normalize_project(raw)
        self.assertEqual(spec["solution"]["stages"][0]["relaxation"], {"k": .4})
        for change in ({"epsilon": .3}, {"k": 0.}, {"omega": 1.1}, {}):
            stage["relaxation"] = change
            with self.assertRaises(ValueError):
                normalize_project(raw)
        stage["relaxation"] = {"explicit_pressure": .25, "explicit_momentum": .25, "omega": .5,
                               "turb-viscosity": .6, "density": .6, "temperature": .6}
        normalize_project(raw)
        raw["solution"]["coupling"] = "SIMPLE"
        with self.assertRaisesRegex(ValueError, "active monitored"):
            normalize_project(raw)
        raw = json.loads((replay_live.INDEX.parent / "aero-compressible-transient/07-ahmed-body/legacy_spec.json").read_bytes())
        raw["solution"]["pseudo_time_method"] = "off"
        for key in ("density", "temperature", "omega"):
            raw["solution"]["stages"][0]["relaxation"] = {key: .5}
            with self.assertRaisesRegex(ValueError, "active monitored"):
                normalize_project(raw)

    def test_stage_relaxation_verifies_both_control_groups(self):
        from pyfluent_mcp_compat.backends.steady import apply_stage, check_controls
        session = Mock()
        controls = session.settings.solution.controls
        pv = {"explicit_pressure_under_relaxation": .25, "explicit_momentum_under_relaxation": .25}
        turbulence = {"omega": .5}
        args = dict(equations={}, discretization={},
                    relaxation={"explicit_pressure": .25, "explicit_momentum": .25, **turbulence})
        controls.p_v_controls.get_state.return_value = pv
        controls.under_relaxation.get_state.return_value = turbulence
        apply_stage(session, args, guard=RecordingControl())
        controls.p_v_controls.set_state.assert_called_once_with(pv)
        controls.under_relaxation.set_state.assert_called_once_with(turbulence)
        before = dict(relaxation=dict(p_v_controls={}, under_relaxation={}))
        after = dict(relaxation=dict(p_v_controls=pv, under_relaxation=turbulence))
        check_controls(before, after, {}, "stage", args, False)
        pv["explicit_pressure_under_relaxation"] = .5
        with self.assertRaisesRegex(ValueError, "settings_drift"):
            check_controls(before, after, {}, "reload", args, False)
        with self.assertRaises(ValueError):
            apply_stage(session, args, guard=RecordingControl())
        controls.p_v_controls.is_active.return_value = False
        with self.assertRaisesRegex(ValueError, "unavailable_stage_relaxation"):
            apply_stage(session, args, guard=RecordingControl())

    def test_regional_relaxation_respects_model_and_coupling(self):
        path = replay_live.INDEX.parent / "basic-flow-heat-mixing/05-catalytic-converter/legacy_spec.json"
        raw = json.loads(path.read_bytes())
        solution = raw["solution"]
        stage = solution["stages"][0]
        solution.update(coupling="SIMPLE")
        stage["relaxation"] = {"pressure": .3, "mom": .5}
        normalize_project(raw)
        solution.update(coupling="Coupled", pseudo_time_method="off")
        with self.assertRaises(ValueError):
            normalize_project(raw)
        stage["relaxation"] = {"k": .5, "epsilon": .5, "explicit_momentum": .4}
        spec, _ = normalize_project(raw)
        self.assertEqual(spec["solution"]["stages"][0]["relaxation"], stage["relaxation"])
        for key in ("omega", "density"):
            stage["relaxation"] = {key: .3}
            with self.assertRaises(ValueError):
                normalize_project(raw)

    def test_regional_resume_verifies_pair_and_omits_reinitialization(self):
        from omp_platform.tx.case_spec_ir import compile_transaction_plan
        path = replay_live.INDEX.parent / "basic-flow-heat-mixing/05-catalytic-converter/legacy_spec.json"
        raw = json.loads(path.read_bytes())
        raw["solution"]["initialization"] = "resume"
        with self.assertRaises(ValueError):
            normalize_project(raw)
        raw["source"].update(kind="case_data", rel_path="inputs/geometry/source.cas.h5",
                             data_rel_path="inputs/geometry/source.dat.h5", data_sha256="1" * 64)
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source=raw["source"]["rel_path"])
        self.assertEqual(plan.ops[0].op_type, "load_case_data")
        self.assertEqual(plan.ops[0].params["data_sha256"], "1" * 64)
        self.assertEqual(plan.expected_readback["data_sha256"], "1" * 64)
        self.assertNotIn("initialize", [op.op_type for op in plan.ops])
        raw["source"]["allowed_transitions"] = ["bc_expression_update"]
        with self.assertRaises(ValueError):
            normalize_project(raw)
        raw["source"].pop("allowed_transitions")
        raw["solution"]["initialization"] = "hybrid"
        with self.assertRaises(ValueError):
            normalize_project(raw)

    def test_courant_readback_uses_only_the_active_control(self):
        from pyfluent_mcp_compat.backends.steady import _set_courant
        sol = Mock()
        coupled = sol.controls.p_v_controls
        coupled.is_active.return_value = True
        coupled.get_state.return_value = {"flow_courant_number": 200.}
        coupled.flow_courant_number.get_state.side_effect = [200., 20.]
        request = {"coupling": "Coupled", "courant_number": 20.}
        _set_courant(sol, request, RecordingControl())
        coupled.flow_courant_number.set_state.assert_called_once_with(20.)
        sol.controls.courant_number.set_state.assert_not_called()
        coupled.get_state.return_value = {}
        with self.assertRaisesRegex(ValueError, "inactive_coupled"):
            _set_courant(sol, request, RecordingControl())
        sol.controls.courant_number.get_state.side_effect = [5., 7.]
        _set_courant(sol, {"courant_number": 7.}, RecordingControl())
        sol.controls.courant_number.set_state.assert_called_once_with(7.)

    def test_missing_archive_is_unknown_and_does_not_create_a_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = replay_live.replay_archive(Path(tmp))
            self.assertEqual(result["overall_verdict"], "UNKNOWN")
            self.assertEqual(len(result["cases"]), 9)
            self.assertEqual(result["complete"], 0)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            with self.assertRaises(ValueError):
                replay_live.replay_run(Path(tmp), {"path": "../foreign/runs/test"})

    def test_replay_stops_at_mismatched_pins_and_requires_field_hashes(self):
        pin = dict(path="example/runs/a", spec_sha256="frozen", receipt_sha256="bound")
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay_live, "RunStore") as store, \
                patch.object(replay_live, "audit_run_integrity", return_value=dict(ok=True, run_id="a")), \
                patch.object(replay_live, "verified_solution") as solution, \
                patch.object(replay_live, "evidence_check") as evidence:
            root = Path(tmp).resolve()
            db = root / pin["path"] / ".evidence/state.db"
            db.parent.mkdir(parents=True)
            db.touch()
            store.return_value.verify_spec_snapshot_integrity.return_value = dict(
                ok=True, anchored=True, spec_sha256="frozen", spec={})
            result = replay_live.replay_run(root, dict(pin, spec_sha256="other"))
            self.assertEqual(result["verdict"], "FAIL")
            solution.assert_not_called()
            solution.return_value = ({}, {"receipt_sha256": "other"})
            result = replay_live.replay_run(root, pin)
            self.assertEqual(result["verdict"], "FAIL")
            solution.assert_called_once_with(store.return_value, verify_fields=True)
            evidence.assert_not_called()

    def test_both_independent_design_points_are_required(self):
        pins = json.loads(replay_live.INDEX.read_bytes())
        self.assertEqual(set(pins), set(replay_live.CASES))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pins.json"
            with patch.object(replay_live, "INDEX", path), patch.object(
                    replay_live, "replay_run", return_value={"verdict": "EVIDENCE-COMPLETE"}):
                path.write_text(json.dumps(pins), encoding="utf8")
                self.assertEqual(replay_live.replay_archive(Path(tmp))["complete"], 9)
                points = pins["03-parametric-static-mixer"]
                points.pop()
                path.write_text(json.dumps(pins), encoding="utf8")
                self.assertEqual(replay_live.replay_archive(Path(tmp))["complete"], 8)
                points.append(points[0])
                path.write_text(json.dumps(pins), encoding="utf8")
                self.assertEqual(replay_live.replay_archive(Path(tmp))["complete"], 8)
        self.assertEqual(replay_live.aggregate(["UNKNOWN", "FAIL"]), "FAIL")

    def test_selected_force_must_be_finite_and_stable(self):
        path = replay_live.INDEX.parent / "aero-compressible-transient/07-ahmed-body/legacy_spec.json"
        raw = json.loads(path.read_bytes())
        monitor = raw["solution"]["stages"][0]["monitor"]
        for invalid in (["absent"], ["cd_ahmed", "cd_ahmed"], ["cl_ahmed"]):
            monitor["measurements"] = invalid
            with self.assertRaises(ValueError):
                normalize_project(raw)
        monitor["measurements"] = ["cd_ahmed"]
        spec, _ = normalize_project(raw)
        tracker = Convergence.from_spec(spec, 0)
        fluxes = {tracker.roles[role]: dict(mass_flow_kg_s=rate, pressure_pa=pressure)
                  for role, rate, pressure in (("inlet", 1., 12.), ("outlet", -1., 10.))}
        residuals = dict.fromkeys(tracker.policy["residual_limits"], 1.e-9)
        with self.assertRaisesRegex(ValueError, "invalid_monitored_measurement"):
            tracker.sample(residuals, fluxes, 0., iteration=1)
        for i in range(1, 21):
            sample = tracker.sample(residuals, fluxes, 0., iteration=i * 25,
                                    measurements={"cd_ahmed": .3 + (.01 * (i % 2) if i <= 10 else 0.)})
            if i == 10:
                self.assertIn("unstable_observables", sample["reasons"])
        self.assertEqual(sample["decision"], "converged")


class DemoReplay(unittest.TestCase):
    def test_physical_spec_and_ordered_plan(self):
        import hashlib
        from omp_platform.tx.plan_compiler import compile_transaction_plan
        from omp_platform.tx.simulation_spec import physical_intent

        def _digest(value):
            canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
            return hashlib.sha256(canonical.encode()).hexdigest()

        tests_dir = Path(__file__).parent
        baseline = json.loads((tests_dir / "demo_physical_sha256.json").read_bytes())
        for name, expected in baseline.items():
            with self.subTest(spec=name):
                raw = json.loads((tests_dir.parent / "demo" / name.replace("/spec.json", "/legacy_spec.json")).read_bytes())
                spec, physical = normalize_project(raw)
                self.assertEqual(_digest(physical_intent(spec, projection_version=1)), expected["physical_sha256"])
                self.assertEqual(_digest(physical), expected.get("physical_v2_sha256", expected["physical_sha256"]))
                solve = spec.get("solution") and spec["source"]["kind"] not in ("step", "cad")
                patch_req = {"solve_spec" if solve else "build_mesh": True}
                plan = compile_transaction_plan(spec, patch_req, registered_source="input")
                self.assertTrue(plan.ops)
                operations = [[op.op_type, op.order, op.params] for op in plan.ops]
                self.assertEqual(_digest([*operations, plan.expected_readback]), expected["plan_sha256"])
