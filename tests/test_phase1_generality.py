"""Cross-schema regression checks for general solver preflight and evidence."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from omp_platform.post.solve_evidence import conservation_metrics, transient_conservation_audit
from omp_platform.meshing.h5_audit import audit_mesh_h5, check_coordinate_metadata
from omp_platform.project import ProjectError, check_project, compute_required_actions, init_project_run
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx import SagaError, SagaExecutor
from omp_platform.tx.measurements import verify_measurement_receipt
from omp_platform.tx.permissions import required_solve_actions
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.measurements import configure_measurements, evaluate_measurements
from pyfluent_mcp_compat.backends.meshing import checked_mesh_import
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.profile import _OPERATIONS
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project
from tests.test_regional_spec import conduction
from tests.test_transient_verification import Collection, Value
from tests.test_wave1_universal_kernel import _external_aero_v2_spec
from tests.test_wave3_multistage_transient import _base_v2_nozzle_spec


def compile_solve(spec):
    return compile_transaction_plan(spec, {"solve_spec": True}, registered_source=spec["source"]["rel_path"])


class Generality(unittest.TestCase):
    def test_independent_energy_limits(self):
        base, _ = normalize_project(_base_v2_nozzle_spec())
        fluxes = {"pressure_inlet": dict(mass_flow_kg_s=1., heat_rate_w=90.),
                  "pressure_outlet": dict(mass_flow_kg_s=-1., heat_rate_w=-70.),
                  "nozzle_wall": dict(heat_rate_w=0.)}
        for absolute, relative, ref, storage, expected in (
            (10., .01, 5000., 4., "FAIL"), (20., .01, 100., 4., "FAIL"),
            (16., .16, 100., 4., "EVIDENCE-COMPLETE"), (10., None, None, 4., "FAIL"),
            (None, .2, 100., 4., "EVIDENCE-COMPLETE"), (16., .1, 0., 4., "UNKNOWN"),
            (10., .1, 0., 4., "FAIL"), (10., .01, 5000., None, "UNKNOWN"),
            (None, None, None, 4., "UNKNOWN"),
        ):
            with self.subTest(absolute=absolute, relative=relative, ref=ref, storage=storage):
                limits = dict(mass_balance_rel_tol=.001, energy_balance_abs_tol_w=absolute,
                              energy_balance_rel_tol=relative, energy_reference_w=ref)
                spec = dict(base, tolerances={k:v for k,v in limits.items() if v is not None})
                out = transient_conservation_audit(spec, fluxes, storage_rate_kg_s=0.,
                                                   storage_energy_rate_w=storage)
                self.assertEqual(out["overall_verdict"], expected)
                if absolute is not None and relative is not None:
                    self.assertEqual({r["metric"] for r in out["matrix"][1:]},
                                     {"transient_energy_closure_abs_err_w", "transient_energy_closure_rel_err"})

    def test_reacting_flux_retains_both_explicit_energy_limits(self):
        spec, _ = normalize_project(_base_v2_nozzle_spec())
        spec["physics"]["reactions"] = "eddy-dissipation"
        spec["tolerances"].update(energy_balance_abs_tol_w=10., energy_balance_rel_tol=.01, energy_reference_w=5000.)
        fluxes = {"pressure_inlet": dict(mass_flow_kg_s=1., heat_rate_w=90.),
                  "pressure_outlet": dict(mass_flow_kg_s=-1., heat_rate_w=-70.),
                  "nozzle_wall": dict(heat_rate_w=0.)}
        result = conservation_metrics(spec, fluxes)
        self.assertEqual(result["energy_balance_abs_err_w"], 20.)
        self.assertEqual(result["energy_balance_rel_err"], .004)

    def test_generated_mesh_and_restart_do_not_share_scale_controls(self):
        from omp_platform.tx.spec_fields import validate_coordinate_scaling
        source = dict(kind="cad", coord_unit="mm")
        recipe = dict(workflow_type="Watertight Geometry", scale_to_m=.001)
        validate_coordinate_scaling(source, recipe)
        validate_coordinate_scaling(dict(kind="case", coord_unit="m"))
        for cfg, mesh in ((dict(source, coord_unit="m"), recipe), (source, dict(recipe, scale_to_m=1000.)),
                          (dict(source, scale_factor=.001), recipe), (dict(kind="case", coord_unit="m"), recipe)):
            with self.assertRaisesRegex(ValueError, "scale"):
                validate_coordinate_scaling(cfg, mesh)

    def test_coordinate_metadata_cannot_be_overridden(self):
        import h5py
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "geometry.msh.h5"
            with h5py.File(path, "w") as hf:
                hf.attrs["coord_unit"] = b"mm"
                hf.create_dataset("coords", data=[[0., 0.], [100., 200.]])
            check_coordinate_metadata(path, "mm")
            for check in (check_coordinate_metadata, lambda f, u: audit_mesh_h5(f, declared_unit=u)):
                with self.assertRaisesRegex(ValueError, "coord_unit"):
                    check(path, "m")

    def test_solver_scale_contract_applies_to_frozen_specs(self):
        spec, _ = normalize_project(_external_aero_v2_spec())
        for kind, unit, factor in (("mesh", "m", .001), ("mesh", "mm", 1000.), ("mesh", "mm", 1.),
                                   ("case", "mm", .001), ("case_data", "m", .001)):
            with self.subTest(kind=kind, unit=unit, factor=factor), self.assertRaises(ValueError):
                compile_solve(dict(spec, source=dict(spec["source"], kind=kind, coord_unit=unit, scale_factor=factor)))
        spec["source"].update(coord_unit="mm", scale_factor=.001)
        self.assertEqual(compile_solve(spec).ops[1].params["scale_factor"], .001)

    def test_measurement_validation_before_execution(self):
        for field, reduction, kind, role in (
            ("temperature_k", "volume_average", "volume", "fluid"),
            ("y_plus", "area_average", "surface", "ground"),
            ("pressure_pa", "sum", "surface", "outlet"),
            ("mass_flow_kg_s", "min", "volume", "fluid"),
        ):
            raw = _external_aero_v2_spec()
            raw["measurements"] = {"sample": dict(kind=kind, role=role, field=field, reduction=reduction)}
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "measurement"):
                compile_solve(normalize_project(raw)[0])

    def test_planar_integral_only_scales_extensive_quantities(self):
        raw = _base_v2_nozzle_spec()
        raw["measurements"] = {
            "p": dict(kind="surface", role="outlet", field="pressure_pa", reduction="max"),
            "flow": dict(kind="surface", role="outlet", field="mass_flow_kg_s", reduction="integral"),
        }
        spec, _ = normalize_project(raw)
        spec["source"]["integral_scale"] = .25
        targets = compile_solve(spec).ops[1].params["measurements"]
        reports = SimpleNamespace(compute=lambda report_defs: [{"p": [8.], "flow": [4.]}])
        session = SimpleNamespace(settings=SimpleNamespace(solution=SimpleNamespace(report_definitions=reports)))
        self.assertEqual(evaluate_measurements(session, targets), {"p": 8., "flow": 1.})
        self.assertNotIn("integral_scale", spec["measurements"]["flow"])

    def test_volume_does_not_disappear(self):
        raw = _base_v2_nozzle_spec()
        raw["measurements"] = {"mean_t": dict(kind="volume", role="fluid", field="temperature_k",
                                               reduction="volume_average")}
        spec, _ = normalize_project(raw)
        targets = compile_solve(spec).ops[1].params["measurements"]
        reports = SimpleNamespace(compute=lambda report_defs: [{"mean_t": [314.]}])
        session = SimpleNamespace(settings=SimpleNamespace(solution=SimpleNamespace(report_definitions=reports)))
        self.assertEqual(evaluate_measurements(session, targets), {"mean_t": 314.})
        reports.compute = lambda report_defs: [{}]
        with self.assertRaisesRegex(ValueError, "missing_measurement"):
            evaluate_measurements(session, targets)

    def test_mixed_schedule_requires_qualification_even_for_incompressible_flow(self):
        raw = _external_aero_v2_spec()
        self.assertNotIn("qualify", compute_required_actions(raw))
        raw["solution"]["stages"].append(dict(time_mode="transient", monitor=None, inherit_solution=True,
                                              time_step_s=.01, num_time_steps=8, max_iter_per_step=30))
        spec, _ = normalize_project(raw)
        for item in (raw, spec, compile_solve(spec).spec_ir.extras):
            self.assertIn("qualify", compute_required_actions(item))

    def test_bounds_from_native_reports_before_and_after_scaling(self):
        mesh = Mock()
        session = SimpleNamespace(settings=SimpleNamespace(mesh=mesh))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "native.trn"
            for dimension in (2, 3):
                def capture(_, file):
                    scale = applied if file == path else 1.
                    file.write_text("".join(
                        f"  {axis}-coordinate: min (m) = {-25*scale:.6e}, max (m) = {300*scale:.6e}\n"
                        for axis in "xyz"[:dimension]), encoding="ascii")
                    return {"ok": True}

                with patch("pyfluent_mcp_compat.backends.meshing.capture_mesh_check", side_effect=capture):
                    applied = .001
                    mesh.reset_mock()
                    native, result = checked_mesh_import(session, dimension, .001, path)
                    self.assertTrue(native["ok"])
                    self.assertEqual(result["bbox_raw"][0], [-25.] * dimension)
                    self.assertEqual(result["bbox_m"][1], [.3] * dimension)
                    mesh.scale.assert_called_once_with(**{f"{axis}_scale": .001 for axis in "xyz"[:dimension]})
                    applied = 1.
                    with self.assertRaisesRegex(ValueError, "scale_readback"):
                        checked_mesh_import(session, dimension, .001, path)
                    mesh.reset_mock()
                    self.assertIsNone(checked_mesh_import(session, dimension, None, path)[1])
                    mesh.scale.assert_not_called()
            with patch("pyfluent_mcp_compat.backends.meshing.capture_mesh_check",
                       side_effect=lambda _, file: file.write_text("Done.")):
                with self.assertRaisesRegex(ValueError, "incomplete_native"):
                    checked_mesh_import(session, 3, .001, path)
                mesh.scale.assert_not_called()

    def test_invalid_conversion_does_not_reach_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = prepare_synthetic_project(Path(tmp), "01-mixing-elbow")
            path = project / "project.json"
            spec = json.loads(path.read_bytes())
            for unit, factor in (("m", .001), ("mm", 1000.), ("mm", 1.)):
                spec["source"].update(coord_unit=unit, scale_factor=factor)
                path.write_text(json.dumps(spec), encoding="utf8")
                with self.assertRaisesRegex(ValueError, "scale_factor"):
                    normalize_project(spec)
                for validate in (check_project, lambda p: init_project_run(p, decision="invalid")):
                    with self.assertRaises(ProjectError):
                        validate(project)
            spec["source"].update(coord_unit="mm", scale_factor=.001)
            frozen, _ = normalize_project(spec)
            load = compile_transaction_plan(frozen, {"load_source": True}, registered_source="test")
            self.assertEqual(load.ops[0].params["scale_factor"], .001)

    def test_scaled_mesh_qualification_needs_all_three_coordinate_checks(self):
        from omp_platform.tx.capabilities import extract_spec_capabilities
        from pyfluent_mcp_compat.backends.meshing import verify_scaled_grid
        def transcript(x, y):
            return (f"x-coordinate: min (m) = 0, max (m) = {x}\n"
                    f"y-coordinate: min (m) = 0, max (m) = {y}\n")
        source = dict(kind="mesh", coord_unit="mm", scale_factor=.001)
        self.assertIn("mesh.scale_mm_to_m", extract_spec_capabilities(dict(source=source)))
        self.assertNotIn("mesh.scale_mm_to_m", extract_spec_capabilities(dict(source=dict(kind="case"))))
        item = dict(source, bbox_raw=[[0, 0], [20, 30]], bbox_m=[[0, 0], [.02, .03]],
                    before_transcript=transcript(20, 30), reload_transcript=transcript(.02, .03))
        record = dict(coordinate_scale=item, transcript=transcript(.02, .03))
        verify_scaled_grid(record, 2)
        for field, changed in (("before_transcript", transcript(20, 3)), ("reload_transcript", transcript(.02, .3)),
                               ("reload_transcript", ""), ("scale_factor", 1.), ("bbox_raw", [[0, 0], [20, 3]])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify_scaled_grid(dict(record, coordinate_scale=dict(item, **{field: changed})), 2)

    def test_volume_qualification_needs_fresh_solver_and_correct_units(self):
        from pyfluent_mcp_compat.operation_qualification import _keys
        raw = _base_v2_nozzle_spec()
        raw["measurements"] = {"temp": dict(kind="volume", role="fluid", field="temperature_k",
                                            reduction="volume_average")}
        spec, _ = normalize_project(raw)
        obs = {spec["bindings"][k]["zone"] + ".kind": b["kind"] for k, b in spec["boundaries"].items()}
        obs["volume_reports"] = {"temp": dict(field="temperature", report_type="volume-average",
                                              zones=spec["measurements"]["temp"]["zones"])}
        methods = dict(settings_audit=[dict(phase="final_reload", observed_setup=obs)],
                       measurements={"temp": 320.}, measurement_units={"temp": "K"})
        check = dict(verdict="EVIDENCE-COMPLETE", balance=dict(overall_verdict="EVIDENCE-COMPLETE"))
        for fresh, unit, expected in ((False, "K", False), (True, "Pa", False), (True, "K", True)):
            with self.subTest(fresh=fresh, unit=unit):
                methods.update(fresh_solver_reload=fresh, measurement_units={"temp": unit})
                keys = _keys(spec, dict(methods=methods, stages=[]), check)
                self.assertEqual("measurement_volume" in keys, expected)

    def test_volume_write_reload_and_evidence_consistency(self):
        class Volumes(Collection):
            def create(self, name):
                super().create(name)
                self[name].cell_zones = Value([])
                self[name].report_type.allowed_values = lambda: ["volume-average", "volume-min", "volume-max"]

        groups = Volumes()
        reports = SimpleNamespace(volume=groups)
        session = SimpleNamespace(settings=SimpleNamespace(solution=SimpleNamespace(report_definitions=reports)))
        raw = conduction()
        raw["measurements"] = {"solid_t": dict(kind="volume", role="body", field="temperature_k", reduction="max")}
        targets = normalize_project(raw)[0]["measurements"]
        observed = configure_measurements(session, targets, write=True)
        self.assertEqual(observed, configure_measurements(session, targets, write=False))
        self.assertEqual(groups["solid_t"].cell_zones.get_state(), ["cell-1"])
        self.assertEqual(groups["solid_t"].report_type.get_state(), "volume-max")
        methods = dict(measurements={"solid_t": 310.}, measurement_units={"solid_t": "K"},
                       settings_audit=[dict(observed_setup=observed)])
        verify_measurement_receipt(targets, methods)
        for changes in (dict(measurements={}), dict(measurements={"solid_t": float("nan")}),
                        dict(measurements={"solid_t": False}), dict(measurement_units={"solid_t": "Pa"}),
                        dict(settings_audit=[dict(observed_setup={})])):
            with self.assertRaisesRegex(ValueError, "measurement"):
                verify_measurement_receipt(targets, dict(methods, **changes))
        groups["solid_t"].cell_zones.set_state(["other"])
        with self.assertRaisesRegex(ValueError, "zones"):
            configure_measurements(session, targets, write=False)
        raw["measurements"]["solid_t"]["field"] = "pressure_pa"
        with self.assertRaisesRegex(ValueError, "measurement"):
            normalize_project(raw)

    def test_no_silent_unsupported_frozen_reports_or_duplicate_values(self):
        spec, _ = normalize_project(_external_aero_v2_spec())
        bad = dict(kind="surface", zones=["out"], field="heat_rate_w", reduction="sum")
        for entry in (bad, dict(bad, kind="unknown"), dict(bad, kind="volume", field="pressure_pa",
                                                          reduction="volume_average", zones=["other"])):
            with self.assertRaisesRegex(ValueError, "measurement"):
                compile_solve(dict(spec, measurements={"result": entry}))
        reports = SimpleNamespace(compute=lambda report_defs: [{"p": [1.]}, {"p": [2.]}])
        session = SimpleNamespace(settings=SimpleNamespace(solution=SimpleNamespace(report_definitions=reports)))
        with self.assertRaisesRegex(ValueError, "duplicate_measurement"):
            evaluate_measurements(session, {"p": dict(bad, field="pressure_pa", reduction="area_average")})

    def test_stage_permissions_on_restarts_and_recovery(self):
        raw = dict(schema_version=2, source={"dimension": 2}, physics={"reactions": "off"},
                   solution={"stages": [{}]})
        self.assertEqual(compute_required_actions(raw), ["solve"])
        raw["source"].update(kind="case_data", allowed_transitions=["steady_to_transient"])
        self.assertEqual(compute_required_actions(raw), ["solve", "qualify"])
        raw["solution"]["stages"][0]["monitor"] = {"recovery": [{"urf_pressure": .3}]}
        self.assertEqual(compute_required_actions(raw), ["solve", "qualify", "recover"])
        self.assertEqual(required_solve_actions(dict(raw, mesh={}, figures=["plot"])), ["solve", "qualify", "recover"])

    def test_running_guard_rejects_loss_of_one_granted_action(self):
        from omp_platform.jobs.supervision import SolveGuard
        store = Mock()
        grant = dict(scope="write-approved", grant_id="bound", allow_actions=["solve", "qualify"])
        guard = SolveGuard(store, None, grant, {}, "tx")
        store.get_recovery_state.return_value = None
        store.verify_spec_snapshot_integrity.return_value = dict(
            ok=True, anchored=True, spec={"schema_version": 2, "physics": {"time_mode": "transient"}})
        store.get_active_grant.return_value = dict(grant, allow_actions=["solve"])
        with self.assertRaisesRegex(RunStoreError, "permission_denied"):
            guard()

    def test_worker_does_not_connect_after_qualification_is_lost(self):
        from contextlib import nullcontext
        from omp_fluent_mcp.worker import process_job

        spec = dict(schema_version=2, physics={"time_mode": "steady"}, solution={
            "stages": [{}, {"time_mode": "transient"}]})
        store = Mock(run_dir=Path("work/runs/check"))
        store.get_kv.return_value = dict(state="queued", job_id="test", grant_id="bound", preview_sha256="plan")
        store.verify_spec_snapshot_integrity.return_value = dict(ok=True, anchored=True, spec=spec)
        store.get_active_grant.return_value = dict(scope="write-approved", grant_id="bound", allow_actions=["solve"])
        store.has_unresolved_transactions.return_value = False
        store.transition_solve_job.side_effect = lambda key, action, **kw: dict(state=action, **kw)
        server = Mock()
        server.backend.connected = False
        server.call_tool.side_effect = [{"status": "ok", "memory": []}, {"status": "preview", "preview_sha256": "plan"}]
        with patch("omp_fluent_mcp.worker.RunStore", return_value=store), patch(
                "omp_fluent_mcp.worker.OmpMcpServer", return_value=server), patch(
                "omp_fluent_mcp.worker.workstation_slot", return_value=nullcontext()), patch(
                "omp_fluent_mcp.worker.renewing", return_value=nullcontext()):
            terminal = process_job(store.run_dir)
        self.assertEqual((terminal["state"], terminal["detail"]), ("blocked", "permission_denied"))
        self.assertEqual([c.args[0] for c in server.call_tool.call_args_list], ["set_workflow_phase", "cfd_transaction"])

    def test_grant_enforced_before_queue_and_transaction_even_with_generic_operations_verified(self):
        matrix = dict(profile_status="matched_receipts", dimension=3, operations=[
            dict(operation=k, state="verified_live", available=True, values=values)
            for k, (_, _, values) in _OPERATIONS.items()])
        backend = PyFluentBackend(launcher=Mock(side_effect=AssertionError("unexpected launch")))
        with tempfile.TemporaryDirectory() as tmp, patch(
                "pyfluent_mcp_compat.server.create_backend", return_value=backend), patch(
                "pyfluent_mcp_compat.handlers_solve.capability_matrix", return_value=matrix):
            root = Path(tmp)
            project = prepare_synthetic_project(root, "01-mixing-elbow")
            path = project / "project.json"
            raw = json.loads(path.read_bytes())
            raw["solution"]["stages"].append(dict(time_mode="transient", monitor=None, inherit_solution=True,
                                                  time_step_s=.01, num_time_steps=8, max_iter_per_step=30))
            path.write_text(json.dumps(raw), encoding="utf8")
            required = check_project(project)["required_actions"]
            self.assertEqual(required, ["solve", "qualify", "deliver"])
            run = init_project_run(project, decision="test")
            args = dict(run_dir=run["run_dir"])
            store = RunStore(run["run_dir"])
            server = OmpMcpServer(backend_mode="pyfluent", allowed_roots=[root])
            server.call_tool("set_workflow_phase", dict(args, layer="solve"))
            request = dict(args, patch={"solve_spec": True})
            unavailable = dict(matrix, profile_status="profile_lock_missing", operations=[
                dict(op, state="declared_offline", available=False) for op in matrix["operations"]])
            with patch("pyfluent_mcp_compat.handlers_solve.capability_matrix", return_value=unavailable):
                result = server.call_tool("cfd_transaction", dict(request, dry_run=True))
                self.assertEqual(result.get("error_code"), "operation_not_verified", result)
            preview = server.call_tool("cfd_transaction", dict(request, dry_run=True))
            self.assertEqual(preview["status"], "preview", preview)
            self.assertEqual(preview["context"]["required_actions"], ["solve", "qualify"])
            self.assertEqual(set(preview["stage_qualifications"]), {"stage_steady_to_transient", "solve_transient_dual_time"})
            self.assertEqual(set(preview["stage_qualifications"].values()), {"declared_offline"})

            def activate(actions):
                proposal = store.propose_grant(scope="write-approved", allow_actions=actions)
                return store.approve_grant_oob(nonce=proposal["challenge_nonce"], grantor="test")

            grant = activate(["solve", "deliver"])
            denied = server.call_tool("cfd_transaction", dict(request, idempotency_key="test",
                                      preview_sha256=preview["preview_sha256"]))
            self.assertEqual(denied.get("error_code"), "permission_denied", denied)
            for action in ("submit", "retry"):
                denied = server.call_tool("solve_control", dict(args, action=action))
                self.assertEqual(denied.get("error_code"), "permission_denied", denied)
            plan = compile_solve(store.verify_spec_snapshot_integrity()["spec"])
            executor = SagaExecutor(store, backend)
            digest = executor.dry_run(layer="solve", plan=plan)["preview_sha256"]
            with self.assertRaisesRegex(SagaError, "qualify"):
                executor.execute(idempotency_key="test", layer="solve", plan=plan, preview_sha256=digest)
            with self.assertRaisesRegex(RunStoreError, "grant"):
                store.transition_solve_job("job", "submit", grant_id=grant["grant_id"], preview_sha256=digest)
            self.assertIsNone(store.get_kv("solve_job"))
            self.assertFalse(store.list_transactions())
            store.revoke_active_grant(reason="test")
            activate(required)
            queued = server.call_tool("solve_control", dict(args, action="submit"))
            self.assertEqual(queued["status"], "ok", queued)
            self.assertEqual(queued["job"]["preview_sha256"], preview["preview_sha256"])
            store.revoke_active_grant(reason="changed")
            with self.assertRaisesRegex(RunStoreError, "grant"):
                store.transition_solve_job(queued["job"]["job_id"], "claim", worker="test")
