"""Regression tests for transient sampling, native grid preflight and disk limits."""
from copy import deepcopy
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omp_platform.convergence.sampling import sampling_diagnostics
from omp_platform.post.network_grid import network_grid_study
from omp_platform.post.transient_flow import _schedule
from omp_platform.project.cleanup import cleanup_run, CleanupError
from omp_platform.store import RunStore
from omp_fluent_mcp.cli_parser import build_parser


class Sampling(unittest.TestCase):
    def test_real_time_blocks_and_stride_phases_retain_common_endpoints(self):
        times = [i/100 for i in range(101)]
        values = [1 + 2*t for t in times]
        d = sampling_diagnostics(times, values, turnover_s=.15, tolerance=.02)
        self.assertEqual(len(d["blocks"]), 5)
        self.assertAlmostEqual(d["blocks"][0]["mean"], 1.2)
        self.assertAlmostEqual(d["blocks"][-1]["mean"], 2.8)
        self.assertLess(d["mean_correlation"]["effective_samples"], 10.)
        self.assertNotEqual(d["mean_correlation"], d["squared_deviation_correlation"])
        self.assertIn("short_block_duration", d["blockers"])
        self.assertFalse(d["mean_resolved"])
        for pair in d["stride_three"]:
            for key in ("start_s", "end_s"):
                self.assertEqual(pair["full"][key], pair["sparse"][key])
            self.assertAlmostEqual(pair["mean_change"], 0.)

    def test_alias_and_constant_are_not_fluctuation_evidence(self):
        t = list(range(301))
        for y in ([.1]*301, [1 + (i%3) for i in t]):
            result = sampling_diagnostics(t, y, turnover_s=1., tolerance=.02)
            self.assertFalse(result["rms_resolved"])
            if y[0] == .1:
                self.assertIsNone(result["mean_correlation"])
                self.assertIsNone(result["rms_standard_error"])
            else:
                self.assertIn("rms_stride_sensitivity", result["blockers"])
                self.assertEqual(result["stride_three"][0]["rms_change"], 1.)

    def test_even_odd_alias_can_hide_from_every_third_sample(self):
        import numpy as np
        t = np.arange(1201)
        y = 10 + (-1.)**t*(1. + .02*np.random.default_rng(314).normal(size=len(t)))
        data = sampling_diagnostics(t.tolist(), y.tolist(), turnover_s=4., tolerance=.02)
        self.assertTrue(all(p["rms_change"] < .02 for p in data["stride_three"]))
        self.assertEqual([p["phase"] for p in data["stride_two"]], [0,1])
        for p in data["stride_two"]:
            self.assertGreater(p["rms_change"], .95)
            self.assertEqual(p["full"]["start_s"], p["sparse"]["start_s"])
            self.assertEqual(p["full"]["end_s"], p["sparse"]["end_s"])
        self.assertFalse(data["mean_resolved"])
        self.assertFalse(data["rms_resolved"])
        self.assertIn("rms_stride_sensitivity", data["blockers"])

    def test_variance_closes_at_fractional_boundaries_and_tracks_interpolation_loss(self):
        # 37 intervals, so none of the internal cuts is a sample.
        t = [i/8 for i in range(38)]
        y = [3 + (i%7) for i in range(38)]
        result = sampling_diagnostics(t,y,turnover_s=.1,tolerance=.02)
        mu = (sum(y)-.5*(y[0]+y[-1]))/(len(t)-1)
        variance = sum(((a-mu)**2+(b-mu)**2)/2 for a,b in zip(y,y[1:]))/(len(t)-1)
        for key, count in (("halves",2), ("blocks",5)):
            proof = result["variance_partition"][key]
            self.assertEqual(len(proof["parts"]),count)
            self.assertAlmostEqual(sum(p["weight"]*p["mean"] for p in proof["parts"]),mu)
            self.assertAlmostEqual(proof["total_variance"],variance)
            self.assertAlmostEqual(proof["within_variance"]+proof["between_variance"],variance)
            self.assertGreater(proof["between_fraction"],0.)
            self.assertGreater(proof["interpolation_deficit_fraction"],0.)
            self.assertGreater(proof["batch_rms_relative_se"],0.)
            if key == "blocks":
                old = sum(p["rms"]**2+(p["mean"]-mu)**2 for p in result["blocks"])/count
                self.assertAlmostEqual(1-old/variance,proof["interpolation_deficit_fraction"])
        aligned = sampling_diagnostics(list(range(41)),([0,1]*21)[:41],turnover_s=1.,tolerance=.02)
        for part in aligned["variance_partition"].values():
            self.assertEqual(part["interpolation_deficit_fraction"],0.)
            self.assertEqual(part["between_fraction"],0.)
        flat = sampling_diagnostics(t,[1.e3]*len(t),turnover_s=.1,tolerance=.02)
        for part in flat["variance_partition"].values():
            for key in ("between_fraction","batch_rms_relative_se","interpolation_deficit_fraction"):
                self.assertIsNone(part[key])

    def test_valid_equally_spaced_noise_and_incomplete_measurements(self):
        import numpy as np
        rng = np.random.default_rng(47)
        y = (10 + rng.normal(size=50001)).tolist()
        t = list(range(len(y)))
        result = sampling_diagnostics(t, y, turnover_s=1., tolerance=.05)
        self.assertTrue(result["rms_resolved"], result["blockers"])
        self.assertGreater(result["rms_standard_error"], 0)
        for value in (False, math.inf, math.nan, None):
            with self.assertRaisesRegex(ValueError, "sampling"):
                sampling_diagnostics(t[:10], y[:9]+[value], turnover_s=1., tolerance=.02)
        missing = sampling_diagnostics(t[:5]+t[6:12], y[:11], turnover_s=1., tolerance=.02)
        self.assertFalse(missing["mean_resolved"])
        self.assertEqual(missing["blockers"], ["nonuniform_sampling"])

    def test_minimum_five_windows_snap_to_parent_and_child_clocks(self):
        cfg = dict(time_step_s=.005, num_time_steps=72, transient_monitor=dict(
            batch_time_steps=6, min_samples=8, burn_in_time_s=.1, min_window_s=.2))
        source = deepcopy(cfg)
        plan = _schedule(cfg, refine=False, turnover=.307, stride=4, blocks=5)
        tm = plan["transient_monitor"]
        self.assertEqual(plan["num_time_steps"] % 12, 0)
        self.assertGreaterEqual(tm["burn_in_time_s"], .307)
        self.assertGreaterEqual(tm["min_window_s"], 3.07)
        self.assertAlmostEqual(tm["min_window_s"], (tm["min_samples"]-1)*.02)
        self.assertEqual((tm["min_samples"]-1)%5, 0)
        sparse = _schedule(cfg, refine=False, turnover=.01, stride=100, blocks=5)
        self.assertGreaterEqual(sparse["transient_monitor"]["min_samples"], 36)
        self.assertEqual(source, cfg)
        for bad in (True, 0, 1, 1.5):
            with self.assertRaises(ValueError):
                _schedule(cfg, refine=False, turnover=.5, stride=2, blocks=bad)
        with self.assertRaises(ValueError):
            _schedule(cfg, refine=True, turnover=None, stride=None, blocks=5)
        args = build_parser().parse_args(["time-step-study", "run", "--require-statistics"])
        self.assertTrue(args.require_statistics)


class MeshFamily(unittest.TestCase):
    def test_native_face_area_and_recomputed_gate_must_agree(self):
        from omp_platform.meshing.h5_audit import evaluate_mesh_quality
        from omp_platform.post.network_grid import _check_native
        metrics = dict(min_orthogonal_quality=.15, max_aspect_ratio=90., max_skewness=.8,
                       min_cell_volume=1.e-10)
        profile = "internal-steady-rans"
        gate = evaluate_mesh_quality(metrics, profile=profile)
        receipt = dict(status="ok", mesh_sha256="a"*64, dimension=3, profile=profile, metrics=metrics,
                       gate=gate, overall_verdict=gate["overall_verdict"],
                       native_check=dict(minimum_volume=1.e-10, minimum_face_area=1.e-9))
        _check_native(receipt, "a"*64)
        for invalid in (dict(gate={}), dict(mesh_sha256="b"*64),
                        *(dict(native_check=dict(receipt["native_check"], minimum_face_area=v))
                          for v in (0., None, math.nan, True))):
            with self.assertRaisesRegex(ValueError, "unqualified_native_grid"):
                _check_native(dict(receipt, **invalid), "a"*64)

    def levels(self):
        return [(({"medium":"fluid"}, {"step_sha256":"d", "volume_m3":1.}), dict(
            h_m=1./n, cells=100*n**3, tets=50*n**3, prisms=50*n**3, rim_segments=24*n,
            layers=5*n, first_height_m=.01/n, total_depth_m=.5, surface_size_m=.1/n,
            port_areas={"port":dict(relative_error=.01/n**2)}, volume_m3=1-.01/n**2))
            for n in (1,2,4)]

    def assess(self, levels):
        with patch("omp_platform.post.network_grid._network_level", side_effect=levels):
            return network_grid_study(["a","b","c"], ["x","y","z"])

    def test_even_exact_second_order_geometry_cannot_certify_flow(self):
        result = self.assess(self.levels())
        self.assertEqual(result["geometry_volume_gci"]["mode"], "gci_valid")
        self.assertIsNone(result["flow_gci"])
        self.assertEqual(result["grid_independence"], "UNKNOWN")

    def test_reject_geometry_physics_rim_and_layer_drift(self):
        for change in ("identity","rim_segments","total_depth_m","h_m","surface_size_m"):
            levels = self.levels()
            if change == "identity":
                levels[1][0][0]["medium"] = "other"
            else:
                levels[1][1][change] = levels[0][1][change] * (1.01 if change=="total_depth_m" else 1)
            with self.assertRaises(ValueError, msg=change):
                self.assess(levels)


class FigureInputs(unittest.TestCase):
    def test_equal_duration_and_pressure_units_before_plotting(self):
        from scripts.plot_network_study import pressure_lines, render
        pressure = "drop_pa:in:out"
        blocks = [dict(start_s=i, end_s=i+1, rms=1.) for i in range(5)]
        levels = [dict(time_step_s=dt, sampling={pressure:dict(blocks=deepcopy(blocks))})
                  for dt in (.004, .002, .001)]
        self.assertEqual(pressure_lines(levels, pressure)[1], ("2 ms", list(range(1,6)), [1.]*5))
        with self.assertRaisesRegex(ValueError, "expected_pressure"):
            pressure_lines(levels, "mass_flow_kg_s:out")
        levels[1]["sampling"][pressure]["blocks"][-1]["end_s"] = 5.1
        with self.assertRaisesRegex(ValueError, "time_blocks"):
            pressure_lines(levels, pressure)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "immutable"):
                render([("a", None, None)], Path(tmp)/"inputs"/"figure", pressure)
            self.assertFalse((Path(tmp)/"inputs").exists())


class DiskTargets(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)/"runs"/"demo"
        self.store = RunStore(self.run_dir)
        self.store.init_run(decision="test", run_id="demo")
        final = self.run_dir/"solve/final"
        final.mkdir(parents=True, exist_ok=True)
        for name in ("final.cas.h5","final.dat.h5","reload-receipt.json"):
            path = final/name
            path.write_bytes(name.encode())
            self.store.register_artifact(path=path, role=name, producer="test")
        self.folder = self.run_dir/"solve/checkpoints"
        self.folder.mkdir(parents=True, exist_ok=True)
        for i,name in enumerate(("old","mid","latest","foreign")):
            for suffix in (".cas.h5",".dat.h5",".ckpt.json"):
                path = self.folder/(name+suffix)
                path.write_bytes(b"12345")
                os.utime(path, (i+1000, i+1000))

    def test_dry_pressure_selects_oldest_complete_groups_and_stops(self):
        records = {k:{} for k in ("old","mid","latest")}
        with (patch("omp_platform.project.cleanup.shutil.disk_usage", return_value=SimpleNamespace(free=999999990)),
              patch("omp_platform.project.cleanup._segment_records", return_value=records),
              patch("omp_platform.tx.segments.checked_checkpoint")):
            plan = cleanup_run(self.run_dir, target_free_gb=1.)
            self.assertEqual(plan["reclaim_bytes"], 15)
            self.assertEqual(plan["projected_shortfall_bytes"], 0)
            self.assertTrue(all("/old." in f for f in plan["planned_delete"]))
            self.assertFalse(cleanup_run(self.run_dir, target_free_gb=.5)["planned_delete"])
            with self.assertRaisesRegex(CleanupError, "grant"):
                cleanup_run(self.run_dir, target_free_gb=1., dry_run=False)
            grant = dict(allow_actions=["deliver"],scope="write-approved")
            with (patch.object(RunStore, "get_active_grant", return_value=grant),
                  patch("omp_platform.tx.segments.checked_checkpoint", side_effect=ValueError("changed"))):
                with self.assertRaisesRegex(CleanupError, "changed"):
                    cleanup_run(self.run_dir, target_free_gb=1.)
                with self.assertRaisesRegex(CleanupError, "changed"):
                    cleanup_run(self.run_dir, target_free_gb=1., dry_run=False)
            self.assertEqual(len(list(self.folder.iterdir())),12)
            with (patch.object(RunStore, "get_active_grant", return_value=grant),
                  patch("omp_platform.tx.segments.checked_checkpoint")):
                result = cleanup_run(self.run_dir, target_free_gb=1., dry_run=False)
                self.assertEqual(result["deleted"], plan["planned_delete"])
            self.assertEqual(len(list(self.folder.iterdir())),9)

    def test_preserve_setup_and_recorded_tail_after_restored_timestamps(self):
        setup = dict(segment=0,batches=[],last_iteration=None)
        records = dict(old=setup,mid=dict(segment=1),latest=dict(segment=2))
        with (patch("omp_platform.project.cleanup._segment_records",return_value=records),
              patch("omp_platform.tx.segments.checked_checkpoint")):
            result = cleanup_run(self.run_dir,obsolete_segments=True,keep_latest_checkpoints=2)
            self.assertFalse(result["planned_delete"])
            only_mid = cleanup_run(self.run_dir,obsolete_segments=True,keep_latest_checkpoints=1)
            self.assertEqual(len(only_mid["planned_delete"]),3)
            self.assertTrue(all("/mid." in f for f in only_mid["planned_delete"]))
            for file in self.folder.glob("mid.*"):
                os.utime(file,(900,900))
            self.assertFalse(cleanup_run(self.run_dir,obsolete_segments=True,
                                         keep_latest_checkpoints=2)["planned_delete"])

    def test_unachievable_free_space_target_does_not_destroy_available_fields(self):
        grant = dict(scope="write-approved",allow_actions=["deliver"])
        with (patch("omp_platform.project.cleanup.shutil.disk_usage",return_value=SimpleNamespace(free=100)),
              patch("omp_platform.project.cleanup._segment_records",return_value={"old":{},"mid":{},"latest":{}}),
              patch.object(RunStore,"get_active_grant",return_value=grant),
              patch("omp_platform.tx.segments.checked_checkpoint")):
            preview = cleanup_run(self.run_dir,target_free_gb=1.)
            self.assertEqual(preview["verdict"],"UNKNOWN")
            self.assertGreater(preview["reclaim_bytes"],0)
            with self.assertRaisesRegex(CleanupError,"cannot meet"):
                cleanup_run(self.run_dir,target_free_gb=1.,dry_run=False)
        self.assertEqual(len(list(self.folder.iterdir())),12)

    def test_reject_unverified_and_unfinished_work(self):
        for bad in (0, -1, False, math.inf, math.nan):
            with self.assertRaises(CleanupError):
                cleanup_run(self.run_dir, target_free_gb=bad)
        with self.assertRaises(CleanupError):
            cleanup_run(self.run_dir, require_final_artifacts=False, dry_run=False)
        with self.assertRaises(CleanupError):
            cleanup_run(self.run_dir, target_free_gb=1.)
        with patch.object(RunStore, "get_kv", return_value={"state":"paused"}):
            with self.assertRaisesRegex(CleanupError, "recovery"):
                cleanup_run(self.run_dir)
        self.assertEqual(len(list(self.folder.iterdir())),12)

    def test_recovery_target_outside_tail_is_kept_and_halt_preserves_all(self):
        self.store.save_recovery_state({"best_checkpoint_ref": "pyfluent-ckpt-old"})
        records = {k: {} for k in ("old", "mid", "latest")}
        with (patch("omp_platform.project.cleanup._segment_records", return_value=records),
              patch("omp_platform.tx.segments.checked_checkpoint")):
            preview = cleanup_run(self.run_dir, obsolete_segments=True)
            self.assertEqual(len(preview["planned_delete"]), 3)
            self.assertTrue(all("/mid." in f for f in preview["planned_delete"]))
        self.assertEqual(sum("/old." in f for f in cleanup_run(self.run_dir)["kept_checkpoints"]), 3)
        self.store.save_recovery_state({"halted": True})
        with self.assertRaisesRegex(CleanupError, "halted"):
            cleanup_run(self.run_dir, dry_run=False)
        self.store.save_recovery_state({"best_checkpoint_ref": "pyfluent-ckpt-../old"})
        with self.assertRaisesRegex(CleanupError, "Ambiguous"):
            cleanup_run(self.run_dir, dry_run=False)
        self.assertEqual(len(list(self.folder.iterdir())), 12)

    def test_unreadable_recovery_extension_cannot_release_a_rollback_target(self):
        self.store.save_recovery_state({"best_checkpoint_ref": "pyfluent-ckpt-old"})
        for raw in ("{", "[]", "null", "{}", '{"best_checkpoint_ref":"pyfluent-ckpt-old","best_checkpoint_ref":null}', None):
            with self.store._connect(write=True) as db:
                if raw is None:
                    db.execute("DELETE FROM run_kv WHERE key='recovery_state_ext'")
                else:
                    db.execute("UPDATE run_kv SET value_json=? WHERE key='recovery_state_ext'", (raw,))
            with self.subTest(raw=raw), self.assertRaisesRegex(CleanupError, "recovery checkpoint"):
                cleanup_run(self.run_dir, dry_run=False)
        self.assertEqual(len(list(self.folder.iterdir())), 12)

    def test_new_rollback_target_or_artifact_after_preview_blocks_the_first_unlink(self):
        def register_during_scan(store):
            store.register_artifact(path=self.folder/"old.dat.h5", role="measurement", producer="test")
            return set()

        def update_during_scan(store):
            store.save_recovery_state({"best_checkpoint_ref": "pyfluent-ckpt-old"})
            return set()

        with patch("omp_platform.project.cleanup._find_child_checkpoint_hashes", side_effect=update_during_scan):
            with self.assertRaisesRegex(CleanupError, "dependencies changed"):
                cleanup_run(self.run_dir, dry_run=False)
        self.store.save_recovery_state({"best_checkpoint_ref": None})
        with patch("omp_platform.project.cleanup._find_child_checkpoint_hashes", side_effect=register_during_scan):
            with self.assertRaisesRegex(CleanupError, "dependencies changed"):
                cleanup_run(self.run_dir, dry_run=False)
        self.assertEqual(len(list(self.folder.iterdir())), 12)

    def test_obsolete_selection_preserves_latest_registered_and_foreign(self):
        records = {k: {} for k in ("old", "mid", "latest")}
        self.store.register_artifact(path=self.folder/"mid.dat.h5", role="measurement", producer="test")
        with (patch("omp_platform.project.cleanup._segment_records", return_value=records),
              patch("omp_platform.tx.segments.checked_checkpoint")):
            result = cleanup_run(self.run_dir, obsolete_segments=True)
            self.assertEqual(len(result["planned_delete"]), 3)
            self.assertTrue(all("/old." in f for f in result["planned_delete"]))
            self.assertEqual(len(result["kept_checkpoints"]), 9)
            with self.assertRaises(CleanupError):
                cleanup_run(self.run_dir, obsolete_segments=True, target_free_gb=2.)
            with self.assertRaises(CleanupError):
                cleanup_run(self.run_dir, obsolete_segments=True, dry_run=False)


class BlindBaseline(unittest.TestCase):
    def test_seal_binds_all_cases_and_policy_before_answer_access(self):
        from scripts.assess_pipe_baseline import assess
        from omp_platform.store import sha256_file
        import json
        with tempfile.TemporaryDirectory() as tmp:
            answer = Path(tmp)/"experiment.json"
            refs = dict(salt_hex="14"*16, source="test", cases=[
                dict(re_D=20000, darcy_f=.026, reported_experimental_error_pct=[1,2]),
                dict(re_D=50000, darcy_f=.024, reported_experimental_error_pct=1.)])
            answer.write_text(json.dumps(refs))
            sha = sha256_file(answer)
            cases = [20000., 50000.]
            sealed = assess(cases, sha)
            code = sealed["prediction_sha256"]
            with self.assertRaisesRegex(ValueError, "prediction_commitment"):
                assess(cases[::-1], sha, Path(tmp)/"absent", code)
            result = assess(cases, sha, answer, code)
            self.assertEqual(result["fluent_runs"], 0)
            self.assertFalse(result["score"]["all_within_tolerance"])
            for p in result["predictions"]:
                z = p["darcy_f"]**-.5
                self.assertAlmostEqual(z, 2*math.log10(p["re_D"]/z)-.8)
            answer.write_text("{}")
            with self.assertRaisesRegex(ValueError, "reference_commitment"):
                assess(cases, sha, answer, code)
            for seq in ([1.e4,1.e4],[math.nan],[False],[4000.]):
                with self.assertRaises(ValueError):
                    assess(seq, sha)

    def test_missing_uncertainty_or_repeated_observation_stays_unknown(self):
        from scripts.assess_pipe_baseline import predict, score
        plan = predict([20000., 40000.], "a"*64)
        row = dict(re_D=20000., darcy_f=.026, reported_experimental_error_pct=[2,4])
        for other in (row, dict(row, re_D=40000, reported_experimental_error_pct=None),
                      dict(row, re_D=40000, reported_experimental_error_pct=[4,2])):
            with self.assertRaises(ValueError):
                score(plan, dict(salt_hex="aa"*16, source="test", cases=[row,other]))
