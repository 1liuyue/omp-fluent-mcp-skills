"""Behavioural checks for time-coincident internal-flow observations."""
from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from omp_platform.convergence.transient import TransientStatsWindow, compute_time_series_stats
from omp_platform.convergence.transient_metrics import port_metrics, replay_statistics, scalar_metrics
from omp_platform.meshing.internal_flow import sst_spec
from omp_platform.post.transient_flow import _compare, _identity, _sample_stats, _schedule
from omp_platform.tx import compute_preview_sha256
from omp_platform.tx.case_spec_ir import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.operation_qualification import _keys, _replay


def network(*, raw_spec=False):
    recipe = dict(inlets={"left": 1., "rear": 2.}, outlets={"up": 0., "down": 1.}, density_kg_m3=997.,
                  viscosity_pa_s=.001, intensity=.05, viscosity_ratio=10., diameter_m=.04, iterations=80,
                  residual_limit=.001)
    raw = sst_spec(dict(rel_path="inputs/geometry/base.cas.h5", sha256="a" * 64, cell_count=900), recipe, {},
                   resources=dict(max_cores=1, max_ram_gb=2., max_wall_seconds=3600, min_free_disk_gb=1.))
    raw["source"].update(kind="case_data", data_rel_path="inputs/geometry/base.dat.h5", data_sha256="b" * 64,
                         allowed_transitions=["steady_to_transient"])
    raw["physics"].update(time_mode="transient", transient_formulation="second-order-implicit")
    policy = dict(port_statistics="flow-and-pressure", burn_in_time_s=.25, min_samples=8,
                  min_window_s=.7, batch_time_steps=1, mean_abs_tol=0., mean_rel_tol=.02)
    raw["solution"].update(initialization="resume", stages=[
        dict(time_step_s=.1, num_time_steps=10, max_iter_per_step=40, transient_monitor=policy, monitor=None)])
    raw["boundaries"]["left"]["zone"] = "west"
    return raw if raw_spec else normalize_project(raw)[0]


def history():
    spec = network()
    cfg = spec["solution"]["stages"][0]
    zones = {spec["bindings"][k]["zone"]: v for k, v in spec["boundaries"].items()}
    fluxes = {name: dict(mass_flow_kg_s=q, pressure_pa=p)
              for name, q, p in (("west", 1., 15.), ("rear", 2., 18.), ("down", -1., 1.), ("up", -2., 0.))}
    values, _ = port_metrics(zones, fluxes)
    rows = [dict(fluxes=deepcopy(fluxes), measurements={}, metrics=values.copy(), inventory=dict(mass_kg=.75),
                 flow_time_s=i / 10, all_inner_converged=True) for i in range(1, 11)]
    stage = dict(batches=rows, initial_inventory=dict(mass_kg=.75), flow_time_start_s=0.,
                 stats_window=dict(verdict="EVIDENCE-COMPLETE"))
    return spec, cfg, stage, zones


class PortStatistics(unittest.TestCase):
    def test_ir_binds_all_native_zones_without_persistent_reports(self):
        spec = network()
        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source=spec["source"]["rel_path"])
        setup, = [op.params for op in plan.ops if op.op_type == "verify_setup"]
        self.assertEqual(set(map(tuple, setup["extra_reports"])),
                         {(z, "pressure_pa") for z in ("west", "rear", "up", "down")})
        self.assertFalse(setup.get("measurements"))
        self.assertNotIn("initialize", [op.op_type for op in plan.ops])

    def test_all_inlet_outlet_pairs_and_measured_inventory(self):
        spec, cfg, stage, zones = history()
        proof = replay_statistics(spec, cfg, stage)
        self.assertEqual(proof["port_balance"], dict(within_limit=True, max_relative_imbalance=0., samples=10))
        stats = _sample_stats(stage, cfg, zones)
        self.assertEqual(len(stats["metrics"]), 10)
        self.assertAlmostEqual(stats["metrics"]["split:up"]["mean"], 2/3)
        self.assertNotIn("split:up", stage["batches"][-1]["metrics"])
        self.assertAlmostEqual(stats["metrics"]["drop_pa:west:down"]["mean"], 14)
        self.assertAlmostEqual(stats["turnover_s"], .25)
        self.assertTrue(stats["sufficient_duration"])

    def test_bad_preburn_port_not_masked_by_perfect_tail(self):
        for field, bad in (("pressure_pa", math.nan), ("mass_flow_kg_s", True), ("pressure_pa", None)):
            spec, cfg, stage, _ = history()
            stage["batches"][0]["fluxes"]["up"][field] = bad
            with self.assertRaisesRegex(ValueError, "invalid_transient"):
                replay_statistics(spec, cfg, stage)
        spec, cfg, stage, _ = history()
        del stage["batches"][0]["fluxes"]["up"]
        with self.assertRaisesRegex(ValueError, "port_set"):
            replay_statistics(spec, cfg, stage)

    def test_recompute_sign_mass_and_inventory_for_every_batch(self):
        for q in (1., -1.8):
            spec, cfg, stage, zones = history()
            bad = stage["batches"][1]
            bad["fluxes"]["up"]["mass_flow_kg_s"] = q
            bad["metrics"], _ = port_metrics(zones, bad["fluxes"])
            if q > 0:
                with self.assertRaisesRegex(ValueError, "direction"):
                    replay_statistics(spec, cfg, stage)
            else:
                self.assertFalse(replay_statistics(spec, cfg, stage)["port_balance"]["within_limit"])
        spec, cfg, stage, _ = history()
        stage["batches"][3]["inventory"]["mass_kg"] = .7
        with self.assertRaisesRegex(ValueError, "mass_changed"):
            replay_statistics(spec, cfg, stage)

    def test_roundoff_at_burn_in_does_not_drop_first_sample(self):
        spec, cfg, stage, zones = history()
        cfg["transient_monitor"]["burn_in_time_s"] = .3
        stage["batches"][2]["flow_time_s"] = math.nextafter(.3, 0.)
        self.assertEqual(replay_statistics(spec, cfg, stage)["window"]["active_samples"], 8)
        self.assertEqual(_sample_stats(stage, cfg, zones)["active_samples"], 8)
        stage["batches"][2]["flow_time_s"] = .299
        with self.assertRaisesRegex(ValueError, "statistics_unverified"):
            replay_statistics(spec, cfg, stage)

    def test_balanced_redistribution_breaks_stationarity_and_cached_success(self):
        spec, cfg, stage, zones = history()
        for row in stage["batches"][6:]:
            row["fluxes"]["up"]["mass_flow_kg_s"] = -1.
            row["fluxes"]["down"]["mass_flow_kg_s"] = -2.
        with self.assertRaisesRegex(ValueError, "metric_replay"):
            replay_statistics(spec, cfg, stage)
        for row in stage["batches"][6:]:
            row["metrics"], _ = port_metrics(zones, row["fluxes"])
        with self.assertRaisesRegex(ValueError, "statistics_unverified"):
            replay_statistics(spec, cfg, stage)

    def test_midpoint_integration_not_sample_count(self):
        window = TransientStatsWindow(burn_in_time_s=0, min_window_s=1, min_samples=4,
                                       mean_abs_tol=.01, mean_rel_tol=0)
        for t, y in ((0, 0), (.1, 0), (.2, 1), (1, -.5)):
            window.observe(time_s=t, inner_converged=True, metrics=dict(x=y))
        result = window.evaluate()
        self.assertEqual(result["verdict"], "UNKNOWN")
        self.assertAlmostEqual(result["metrics"]["x"]["first_half_mean"], .53125)
        self.assertAlmostEqual(result["metrics"]["x"]["second_half_mean"], -.03125)

    def test_constant_reports_do_not_create_roundoff_fluctuations(self):
        value = .4260561839437295
        series = [dict(time_s=.0015 * i, measured=value) for i in range(5, 13)]
        self.assertEqual(compute_time_series_stats(series, "measured")["rms_fluctuation"], 0.)
        tracker = TransientStatsWindow(burn_in_time_s=0, min_window_s=.01)
        for row in series:
            tracker.observe(time_s=row["time_s"], inner_converged=True, metrics={"measured": value})
        metrics = tracker.evaluate()["metrics"]["measured"]
        self.assertEqual(metrics["first_half_rms"], 0.)
        self.assertEqual(metrics["second_half_rms"], 0.)

    def test_dropouts_and_metric_collisions_are_not_zero(self):
        for v in (None, math.inf, "0", False, {"value": None}):
            with self.assertRaises(ValueError):
                scalar_metrics({}, {"drag": v})
        with self.assertRaisesRegex(ValueError, "set_mismatch"):
            scalar_metrics({}, {}, required={"drag"})
        with self.assertRaisesRegex(ValueError, "port_set"):
            scalar_metrics({"port": {}}, {}, conditions={"port": {"kind": "pressure-outlet"}})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            scalar_metrics({"in": {"mass_flow_kg_s": 1.}}, {"net_mass_flow_kg_s": 0.})
        with self.assertRaises(ValueError):
            compute_time_series_stats([dict(time_s=1., x=1.), dict(time_s=2.)], "x")
        self.assertEqual(compute_time_series_stats([dict(time_s=1., x=1.)], "x")["verdict"], "UNKNOWN")

    def test_real_restart_shape_replays_only_with_bound_pair_and_delegation(self):
        spec = network()
        bound = {spec["bindings"][r]["zone"]: bc for r, bc in spec["boundaries"].items()}
        obs = {z + ".kind": bc["kind"] for z, bc in bound.items()}
        obs.update(time="unsteady-2nd-order")
        methods = dict(settings_audit=[dict(phase="final_reload", observed_setup=obs)],
                       restart_transitions=[dict(transition="steady_to_transient", before="steady", after=obs["time"])])
        receipt = dict(methods=methods, stages=[dict(mode="transient")], setup_verified=True)
        check = dict(verdict="EVIDENCE-COMPLETE", balance=dict(overall_verdict="EVIDENCE-COMPLETE"))
        store = Mock(run_dir=Path("parent"))
        store.qualification_method.return_value = "oob-cli"
        store.verify_spec_snapshot_integrity.return_value = dict(
            ok=True, anchored=True, spec=spec, spec_sha256="a" * 64, snapshot_file_sha256="snapshot")
        load = dict(op_type="load_case_data", params={k: spec["source"][k] for k in ("sha256", "data_sha256", "dimension")})
        setup = dict(op_type="verify_setup", params=dict(conditions=bound, material=spec["fluid"], physics=spec["physics"],
                                                        allowed_transitions=["steady_to_transient"]))
        store.get_run_meta.return_value = dict(run_id="parent")
        def bind(ops):
            req = dict(context=dict(capabilities=dict(mode="solver", dimension=3)), patch=dict(solve_spec=True),
                       backend="pyfluent-24.2.0", snapshot_sha256="snapshot", compiled_ops=ops)
            preview = compute_preview_sha256(dict(req, layer="solve", run_id="parent", spec_sha256="a" * 64))
            store.get_kv.return_value = dict(state="completed", job_id="j", detail="tx", preview_sha256=preview)
            store.list_transactions.return_value = [dict(tx_id="tx", idempotency_key="j", preview_sha256=preview,
                                                        request_json=json.dumps(req))]
        src = dict(tx_id="tx", recorded_utc="time", receipt_sha256="digest")
        module = "pyfluent_mcp_compat.operation_qualification"
        with (patch(module + ".verified_solution", return_value=(receipt, src)),
              patch(module + ".evidence_check", return_value=check)):
            bind([load, setup])
            with self.assertRaisesRegex(ValueError, "independent_solve"):
                _replay(store, {})
            self.assertIn("stage_steady_to_transient", _replay(store, {}, delegated=True)["operations"])
            for ops in ([load, dict(setup, op_type="configure_flow")], [load, setup, dict(op_type="initialize")],
                        [dict(load, params=dict(load["params"], data_sha256="wrong")), setup], [load, load, setup]):
                bind(ops)
                with self.assertRaisesRegex(ValueError, "frozen_setup|unverified_restart"):
                    _replay(store, {}, delegated=True)

    def test_markers_replayed_even_for_rejected_warmup_step(self):
        from omp_platform.post.solve_evidence import _replay_transient_batch
        from omp_platform.post.trn_parser import parse_transient_trn
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transient.trn"
            path.write_text(" iter continuity time/iter\n 1 2e-3 0:00:01 0\nFlow time = 0.1s, time step = 1\n")
            data = parse_transient_trn(path, max_iter_per_step=1)
            row = dict(inner_iterations=1, step_count=1, flow_time_s=.1, all_inner_converged=False,
                       unconverged_steps=[1], last_residuals=data["last_coupled_residuals"])
            cfg = dict(max_iter_per_step=1, time_step_s=.1)
            rejected = []
            _replay_transient_batch(path, row, cfg, dict(continuity=.001), rejected=rejected)
            self.assertEqual(rejected, [1])
            with self.assertRaisesRegex(ValueError, "marker_mismatch"):
                _replay_transient_batch(path, dict(row, unconverged_steps=[]), cfg, dict(continuity=.001), rejected=[])
            from omp_platform.post.solve_evidence import _check_warnings
            warnings = []
            path.write_text("Reversed flow on 2 faces of pressure-outlet 10.\n"+path.read_text())
            _replay_transient_batch(path, row, cfg, dict(continuity=.001), rejected=[], warnings=warnings)
            self.assertEqual(warnings[0]["reversed_flow"]["count"], 1)
            for recorded in (None, [], warnings * 2):
                with self.assertRaisesRegex(ValueError, "warning_mismatch"):
                    _check_warnings(warnings, recorded)

    def test_restart_evidence_requires_authorized_and_observed_transition(self):
        spec = network()
        obs = {"time": "unsteady-2nd-order"}
        for role, bc in spec["boundaries"].items():
            zone = spec["bindings"][role]["zone"]
            obs[zone + ".kind"] = bc["kind"]
            for k in ("velocity_m_s", "gauge_pressure_pa"):
                if k in bc:
                    obs[zone + "." + k] = bc[k]
        methods = dict(settings_audit=[dict(phase="final_reload", observed_setup=obs)],
                       restart_transitions=[dict(transition="steady_to_transient", before="steady", after=obs["time"])])
        receipt = dict(methods=methods, stages=[dict(mode="transient")])
        check = dict(verdict="EVIDENCE-COMPLETE", balance=dict(overall_verdict="EVIDENCE-COMPLETE"))
        key = "stage_steady_to_transient"
        self.assertIn(key, _keys(spec, receipt, check))
        self.assertNotIn(key, _keys(spec, receipt, dict(check, verdict="UNKNOWN")))
        methods["restart_transitions"][0]["before"] = "unknown"
        self.assertNotIn(key, _keys(spec, receipt, check))
        methods["restart_transitions"][0]["before"] = "steady"
        spec["source"]["allowed_transitions"] = []
        self.assertNotIn(key, _keys(spec, receipt, check))


class Refinement(unittest.TestCase):
    def levels(self):
        spec, cfg, stage, zones = history()
        proof = replay_statistics(spec, cfg, stage)
        stats = _sample_stats(stage, cfg, zones)
        return [(_identity(spec), {}, deepcopy(cfg),
                 dict(run_id=str(n), requested_cores=4, time_step_s=.1 / n, steps=10 * n,
                      drift=deepcopy(proof["window"]["metrics"]),
                      samples_s=[r["flow_time_s"] for r in stage["batches"]], **deepcopy(stats))) for n in (1, 2, 4)]

    def test_three_levels_need_duration_and_fluctuation_stability(self):
        levels = self.levels()
        self.assertEqual(_compare(levels)["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(_compare(levels[:2])["blockers"], ["need_three_time_steps"])
        levels[1][-1]["sufficient_duration"] = False
        levels[2][-1]["drift"]["mass_flow_kg_s:up"]["first_half_rms"] += 1
        self.assertEqual(_compare(levels)["blockers"], ["insufficient_turnovers", "fluctuation_drift"])

    def test_endpoint_drift_despite_adjacent_agreement(self):
        levels = self.levels()
        for i, level in enumerate(levels):
            level[-1]["metrics"]["mass_flow_kg_s:up"]["rms"] = .03 * i
        self.assertEqual(_compare(levels)["blockers"], ["time_step_sensitivity"])

    def test_missing_same_split_in_every_level_is_not_full_sampling(self):
        levels = self.levels()
        for *_, row in levels:
            del row["sampling"]["split:up"]
        with self.assertRaisesRegex(ValueError, "inconsistent_fluctuation"):
            _compare(levels)

    def test_plot_recomputes_response_extremes_and_rejects_changed_pair_and_half(self):
        from scripts.plot_time_refinement import _maxima
        levels = self.levels()
        for i, (*_, row) in enumerate(levels):
            row["unconverged_steps"] = []
            for name in row["sampling"]:
                row["metrics"][name]["rms"] = .01*(i+1)
                drift = row["split_drift"] if name.startswith("split:") else row["drift"]
                drift[name].update(first_half_rms=.01, second_half_rms=.02)
        report = _compare(levels)
        self.assertAlmostEqual(_maxima(report, halves=False)[-1][2][1][0], 200/3)
        self.assertAlmostEqual(_maxima(report, halves=True)[0][2][1][0], 50.)
        report["comparisons"][1]["runs"].reverse()
        with self.assertRaisesRegex(ValueError, "changed_time_step_pair"):
            _maxima(report, halves=False)
        report["levels"][0]["half_rms_relative"]["split:up"] = .3
        with self.assertRaisesRegex(ValueError, "changed_half_rms"):
            _maxima(report, halves=True)
        report["levels"][2]["requested_cores"] = 3
        with self.assertRaisesRegex(ValueError, "matched_time_levels"):
            _maxima(report, halves=True)

    def test_a_flat_port_or_zero_scale_cannot_certify_relative_rms(self):
        levels = self.levels()
        for _, _, _, row in levels:
            row["metrics"]["split:up"]["rms"] = math.ulp(1.)
        result = _compare(levels)
        self.assertEqual(result["rms_relative_verdict"], "UNKNOWN")
        self.assertIn("unresolved_rms_scale", result["rms_blockers"])
        self.assertIn("unresolved_half_rms_scale", result["rms_blockers"])
        self.assertNotIn("mass_flow_kg_s:west", result["rms_responses"])
        for pair in result["comparisons"]:
            self.assertIsNone(pair["rms_relative_max"])
            self.assertIn("split:up", pair["rms_unresolved"])
        for *_, row in levels:
            row["metrics"]["drop_pa:west:up"]["mean"] = 0.
        self.assertIn("time_step_sensitivity", _compare(levels)["blockers"])

    def test_resolved_responses_need_equal_cores_and_every_split_window(self):
        levels = self.levels()
        for *_, row in levels:
            for name in row["sampling"]:
                row["metrics"][name]["rms"] = .01
                drift = row["split_drift"] if name.startswith("split:") else row["drift"]
                drift[name].update(first_half_rms=.01, second_half_rms=.01)
        baseline = _compare(levels)
        self.assertEqual(baseline["rms_relative_verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(baseline["long_window_verdict"], "UNKNOWN")
        for cores, reason in [(1, "different_core_requests"), (None, "missing_core_requests"),
                              (True, "missing_core_requests"), (0, "missing_core_requests")]:
            levels[0][-1]["requested_cores"] = cores
            report = _compare(levels)
            self.assertEqual(report["blockers"], [reason])
            self.assertEqual(report["rms_blockers"], [reason])
            for key in ("verdict", "rms_relative_verdict", "long_window_verdict"):
                self.assertEqual(report[key], "UNKNOWN")
        levels[0][-1]["requested_cores"] = 4
        split = levels[1][-1]["split_drift"]["split:down"]
        split.update(second_half_rms=.011, ok=False)
        self.assertEqual(_compare(levels)["rms_blockers"], ["split_mean_drift", "relative_rms_drift"])
        del levels[1][-1]["split_drift"]["split:down"]
        with self.assertRaisesRegex(ValueError, "missing_half"):
            _compare(levels)

    def test_rms_not_certified_by_a_large_mean(self):
        levels = self.levels()
        levels[0][-1]["metrics"]["mass_flow_kg_s:up"]["rms"] = .01
        self.assertEqual(_compare(levels)["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(_compare(levels)["rms_relative_verdict"], "UNKNOWN")
        levels = self.levels()
        for _, _, _, row in levels:
            row["drift"]["mass_flow_kg_s:up"]["first_half_rms"] = .001
        self.assertEqual(_compare(levels)["rms_relative_verdict"], "UNKNOWN")
        for _, _, _, row in levels:
            row["metrics"]["mass_flow_kg_s:up"]["mean"] = 0.
        levels[0][-1]["metrics"]["mass_flow_kg_s:up"]["rms"] = .1
        self.assertIn("time_step_sensitivity", _compare(levels)["blockers"])

    def test_extension_never_shortens_a_longer_frozen_policy(self):
        _, cfg, _, _ = history()
        cfg["transient_monitor"].update(burn_in_time_s=3., min_window_s=10.)
        cfg["num_time_steps"] = 200
        ext = _schedule(cfg, refine=False, turnover=.5, stride=7)
        self.assertGreaterEqual(ext["num_time_steps"], 200)
        self.assertEqual(ext["transient_monitor"]["burn_in_time_s"], 3.)
        self.assertEqual(ext["transient_monitor"]["min_window_s"], 10.)

    def test_reject_different_initial_field_clocks_or_controls(self):
        for change in ("dt", "pair", "readback", "clock"):
            levels = self.levels()
            fixed, observed, _, row = levels[-1]
            if change == "dt":
                row["time_step_s"] *= .25
            elif change == "pair":
                fixed["source"]["data_sha256"] = "c" * 64
            elif change == "readback":
                observed["coupling"] = "SIMPLE"
            else:
                row["samples_s"][2] *= .9
            with self.assertRaises(ValueError):
                _compare(levels)

    def test_failed_active_window_allows_only_refinement(self):
        from omp_platform.post.transient_flow import time_step_study
        spec, _, stage, _ = history()
        parent = (Path("parent"), Mock(), dict(spec=spec, snapshot_file_sha256="abc"),
                  dict(stages=[stage]), dict(receipt_sha256="def"), {}, "oob-cli")
        audit = dict(reason="transient_statistics_unverified", verdict="UNKNOWN",
                     balance=dict(overall_verdict="EVIDENCE-COMPLETE"), stages=[dict(unconverged_steps=[6])])
        with (patch("omp_platform.post.transient_flow._load", return_value=parent),
              patch("omp_platform.post.transient_flow.evidence_check", return_value=audit)):
            plan = time_step_study(["parent"])
            self.assertEqual(plan["verdict"], "UNKNOWN")
            self.assertAlmostEqual(plan["proposed_stage"]["time_step_s"], .05)
            self.assertNotIn("metrics", plan["levels"][0])
            with self.assertRaisesRegex(ValueError, "refine_before"):
                time_step_study(["parent"], extend_stride=3)
            audit["reason"] = "transient_batch_transcript_mismatch"
            with self.assertRaisesRegex(ValueError, "transcript_mismatch"):
                time_step_study(["parent"])

    def test_sibling_uses_original_pair_new_run_no_inherited_grant(self):
        from omp_platform.project import init_project, init_project_run, register_input_file
        from omp_platform.studies.time_refinement import prepare_time_level
        from omp_platform.store import RunStore
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = Path(init_project(root, "first")["project_dir"])
            raw = network(raw_spec=True)
            raw.update(project_slug="first")
            for prefix, ext in (("", "cas"), ("data_", "dat")):
                path = root / ("base." + ext + ".h5")
                path.write_bytes(ext.encode())
                item = register_input_file(project, path, category="geometry")
                raw["source"][prefix + "sha256"] = item["sha256"]
            (project / "project.json").write_text(json.dumps(raw), encoding="utf-8")
            parent = init_project_run(project, run_id="first", decision="test")
            run = Path(parent["run_dir"])
            anchor = RunStore(run).verify_spec_snapshot_integrity()
            cfg = anchor["spec"]["solution"]["stages"][0]
            study = dict(levels=[dict(snapshot_sha256=anchor["snapshot_file_sha256"], receipt_sha256="e" * 64)],
                         proposed_stage=_schedule(cfg, refine=True, turnover=None, stride=None))
            with patch("omp_platform.studies.time_refinement.time_step_study", return_value=study):
                child = prepare_time_level(run, "second")
                store = RunStore(Path(child["run_dir"]))
                spec = store.verify_spec_snapshot_integrity()["spec"]
                self.assertEqual(spec["source"], anchor["spec"]["source"])
                self.assertAlmostEqual(spec["solution"]["stages"][0]["time_step_s"], .05)
                self.assertIsNone(store.get_active_grant())
                self.assertIsNone(store.get_kv("solve_job"))
                self.assertEqual(child["required_actions"], ["solve", "qualify"])
                with self.assertRaisesRegex(ValueError, "project_exists"):
                    prepare_time_level(run, "second")
                study["levels"][0]["snapshot_sha256"] = "0" * 64
                with self.assertRaisesRegex(ValueError, "parent_snapshot_changed"):
                    prepare_time_level(run, "third")
                self.assertFalse((root / "third").exists())
            proof = dict(snapshot_sha256=anchor["snapshot_file_sha256"], receipt_sha256="8"*64)
            criteria = anchor["spec"]["solution"]["residual_criteria"]
            with (patch("omp_platform.post.transient_controls._read", return_value=Mock(evidence=proof,criteria=criteria)),
                  patch("omp_platform.post.transient_controls._validate_clock") as checked):
                result = prepare_time_level(run,"paired",tighten_residuals=10)
                checked.assert_called_once()
                trial = RunStore(Path(result["run_dir"]))
                expected = deepcopy(anchor["spec"])
                expected["solution"]["residual_criteria"] = {k:v/10 for k,v in criteria.items()}
                self.assertEqual(trial.verify_spec_snapshot_integrity()["spec"],expected)
                self.assertIsNone(trial.get_active_grant())
                self.assertEqual(trial.list_transactions(),[])
                self.assertIsNone(trial.get_kv("solve_job"))
                self.assertEqual(RunStore(run).verify_spec_snapshot_integrity(),anchor)
                for option in (dict(extend_stride=2),dict(blocks=5)):
                    with self.assertRaisesRegex(ValueError,"keep_time_controls"):
                        prepare_time_level(run,"bad",tighten_residuals=10,**option)
                self.assertFalse((root/"bad").exists())

    def test_tightening_must_change_every_limit_and_remain_positive(self):
        from omp_platform.studies.time_refinement import _tighter_criteria
        for factor in (False,1,0,-1,math.nan,math.inf,"2"):
            with self.assertRaises(ValueError):
                _tighter_criteria(dict(u=.001),factor)
        for criteria in ({},dict(u=0),dict(k=math.inf),dict(x=None),dict(u=math.ulp(0.))):
            with self.assertRaises(ValueError):
                _tighter_criteria(criteria,10)
        self.assertEqual(_tighter_criteria({"a":.01,"b":.001},10),{"a":.001,"b":.0001})

    def test_three_time_levels_plan_shared_physical_clock_and_preserve_parent(self):
        from omp_platform.post.transient_flow import _common_window
        levels = self.levels()
        for i, (_, _, stage, row) in enumerate(levels):
            stage.update(time_step_s=row["time_step_s"], num_time_steps=row["steps"])
            stage["transient_monitor"]["batch_time_steps"] = 2**i
            row["unconverged_steps"] = []
        before = deepcopy(levels)
        plan = _common_window(levels,1)
        self.assertEqual(before,levels)
        self.assertEqual(plan["source_requested_cores"],4)
        self.assertEqual(len(plan["block_boundaries_s"]),6)
        self.assertGreaterEqual(plan["start_s"],plan["turnover_s"])
        self.assertGreaterEqual(plan["end_s"]-plan["start_s"],10*plan["turnover_s"])
        for i, item in enumerate(plan["levels"]):
            cfg = item["proposed_stage"]
            tm = cfg["transient_monitor"]
            self.assertEqual(tm["batch_time_steps"],2**i)
            self.assertAlmostEqual(cfg["time_step_s"]*cfg["num_time_steps"],plan["end_s"])
            self.assertEqual((tm["min_samples"]-1)%10,0)
            self.assertEqual(cfg["max_iter_per_step"],levels[i][2]["max_iter_per_step"])
        for bad in (2,False,0,.5):
            with self.assertRaises(ValueError):
                _common_window(levels,bad)
        levels[1][-1]["unconverged_steps"] = [3]
        with self.assertRaisesRegex(ValueError,"ineligible"):
            _common_window(levels,1)
        levels[1][-1]["unconverged_steps"] = []
        levels[2][-1]["requested_cores"] = 2
        with self.assertRaisesRegex(ValueError,"ineligible"):
            _common_window(levels,1)

    def test_plot_uses_original_weighted_variance_and_rejects_mismatched_series(self):
        from scripts.plot_time_refinement import _variance_rows
        from omp_platform.convergence.sampling import sampling_diagnostics
        key = "split:up"
        report = dict(levels=[],rms_responses=[key])
        for i in range(3):
            times = list(range(38))
            values = [.5+.01*math.sin(t+i) for t in times]
            proof = sampling_diagnostics(times, values, turnover_s=1., tolerance=.02)
            metric = compute_time_series_stats([dict(time_s=t, y=v) for t,v in zip(times,values)],"y")
            report["levels"].append(dict(run_id=str(i), time_step_s=1/2**i, time_history_sha256="a"*64,
                metrics={key:dict(mean=metric["time_mean"],rms=metric["rms_fluctuation"])}, sampling={key:proof}))
        rows = _variance_rows(report,key)
        self.assertEqual(len(rows),15)
        self.assertAlmostEqual(rows[0][8],rows[0][6]-rows[0][7])
        with self.assertRaisesRegex(ValueError,"unregistered"):
            _variance_rows(report,"split:not-found")
        for edit in (dict(rms=0.),dict(mean=0.),dict(weight=.5),dict(start_s=.1)):
            trial = deepcopy(report)
            trial["levels"][1]["sampling"][key]["variance_partition"]["blocks"]["parts"][0].update(edit)
            with self.assertRaises(ValueError):
                _variance_rows(trial,key)

    def test_extension_and_halving_keep_same_clock_without_mutating_parent(self):
        _, cfg, _, _ = history()
        original = deepcopy(cfg)
        extended = _schedule(cfg, refine=False, turnover=.29, stride=2)
        self.assertGreaterEqual(extended["num_time_steps"] * .1, 3 * .29)
        fine = _schedule(extended, refine=True, turnover=None, stride=None)
        self.assertEqual(fine["num_time_steps"], 2 * extended["num_time_steps"])
        self.assertEqual(fine["transient_monitor"]["batch_time_steps"], 4)
        self.assertEqual(fine["time_step_s"], .05)
        self.assertNotIn("iterations", fine)
        self.assertEqual(original, cfg)
