"""Offline public D4 acceptance checks. No solver or license required."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omp_platform.store import sha256_file
from omp_platform.udf import UdfAbiProfile, UdfError, audit_binary, promote_udf
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from scripts import verify_v5_d4_blind_acceptance as d4
from tests.test_v5_udf_sandbox import pe


class BlindAcceptance(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_step_reimport_and_wrong_signoff(self):
        digest = d4.prepare(self.root, dict(unit="mm", length=126, height=42, depth=36, size=8,
                                            center_x=39, center_y=16, center_z=17, obstacle_depth=21))
        project = d4.project_dir(self.root)
        work = project/"work/geometry"
        check = d4.read(work/"check.json")
        self.assertEqual(check["verdict"], MECHANICAL_MAX_VERDICT)
        self.assertIn(digest, (work/"dimensions.svg").read_text(encoding="utf8"))
        self.assertAlmostEqual(d4.read(work/"measured.json")["volume_m3"], (126*42*36-8*8*21)*1e-9)
        with self.assertRaises(ValueError):
            d4.promote(self.root, "0"*64, "test reviewer")
        self.assertFalse(d4.read(work/"check.json")["human_signoff"]["approved"])
        self.assertEqual(list((project/"inputs/geometry").iterdir()), [])

    def test_vof_subset_and_csf_readback(self):
        from omp_platform.ir import compile_case_graph
        from omp_platform.tx.binding import BindingError
        from pyfluent_mcp_compat.fluent242.adapter import read_csf, tier1_settings, validate_native_vof
        raw = d4.channel_spec(dict(rel_path="inputs/geometry/grid.msh", sha256="d"*64), [])
        raw.pop("boundary_defaults")
        raw["boundaries"] = dict(hull=dict(kind="wall", zone="hull"))
        raw["observations"] = {}
        raw["materials"]["oil"] = deepcopy(raw["materials"]["air"])
        raw["materials"]["oil"]["properties"]["density"]["value"] = 900.
        raw["physics"]["flow"]["time_mode"] = "transient"
        raw["execution"]["stages"] = [dict(steps=2, time_step_s=.001, iterations=8)]
        raw["acceptance"]["conservation_tolerances"].update(
            {"mass-storage": .001, "phase-mass:air": .001, "phase-mass:oil": .001})
        mp = dict(model="vof", phases=["air", "oil"], layer=dict(axis="z", level_m=-.1),
                  interactions=[dict(kind="csf", primary="air", secondary="oil",
                                     parameters=dict(coefficient_n_m=.03))])
        raw["physics"]["multiphase"] = mp
        spec = compile_case_graph(raw)["spec"]
        validate_native_vof(spec)
        settings = dict(tier1_settings(spec))
        self.assertEqual(settings["setup", "models", "species", "model", "phase_material", ("phase-2",)], "oil")
        self.assertEqual(settings["setup", "models", "multiphase", "surface_tension"], .03)
        spec["expanded_boundaries"]["hull"]["kind"] = "pressure-outlet"
        with self.assertRaises(BindingError):
            validate_native_vof(spec)
        mp["model"] = "mixture"
        with self.assertRaises(ValueError):
            compile_case_graph(raw)
        self.assertIs(read_csf("(sfc-modeling? . #f)"), False)
        sample = "(sfc-modeling? . #t) (sfc-model-type . 0) (sfc-tension-coeff (phase-2 phase-1 (constant . .03)))"
        self.assertAlmostEqual(read_csf(sample), .03)
        with self.assertRaises(ValueError):
            read_csf(sample + sample)

    def test_phase_mass_cannot_cancel_or_drift_on_reopen(self):
        from pyfluent_mcp_compat.fluent242.adapter import phase_balances
        a = dict(time_s=0., mass_kg=dict(a=3., b=1.), cells=12, volume_m3=2.)
        b = dict(a, time_s=.5, mass_kg=dict(a=2., b=2.))
        stages = [dict(phase_inventory=[a, b])]
        rows = phase_balances(stages, b)
        self.assertEqual(rows["mass"]["storage"], 0.)
        self.assertEqual(rows["phase-mass:a"]["storage"], -2.)
        self.assertEqual(rows["phase-mass:b"]["storage"], 2.)
        with self.assertRaises(ValueError):
            phase_balances(stages, dict(a, time_s=.5))

    def test_recovery_and_periodicity(self):
        report = d4.recovery()
        self.assertEqual(report["phases"], ["l1_damp", "l2_first_order", "l2_enable_equations",
                                            "restore", "verify_final", "recovered"])
        self.assertEqual(report["restored"]["schemes"]["momentum"], "second-order-upwind")
        self.assertEqual(report["restored"]["tolerances"]["energy"], 4e-7)
        self.assertEqual(report["fail_closed"], ["l3_diagnose", "stopped"])
        self.assertEqual(report["rejected"], ["FINAL_SCHEME_DOWNGRADED", "TOLERANCE_RELAXED"])
        spectrum = d4.spectrum()
        self.assertEqual(spectrum["regime"], "periodic_stationary")
        self.assertEqual(spectrum["verdict"], MECHANICAL_MAX_VERDICT)
        for peak in spectrum["metrics"]["lift"]["fft_period"]["peaks"]:
            self.assertAlmostEqual(peak["period_s"], 1/6)

    def test_offline_frontiers_fail_on_drift(self):
        cases = d4.frontier_contracts()
        self.assertEqual(set(cases), {"vof", "dpm", "sliding", "6dof", "dynamic", "chemkin",
                                      "non-newtonian", "real-gas"})
        for key, row in cases.items():
            self.assertEqual(row["scope"], "offline")
            self.assertEqual(row["reload"]["verdict"], MECHANICAL_MAX_VERDICT, key)
            self.assertEqual(row["drift"]["verdict"], Verdict.FAIL, key)
            expected = Verdict.NOT_APPLICABLE if key in {"non-newtonian", "real-gas"} else MECHANICAL_MAX_VERDICT
            self.assertEqual(row["conservation"]["overall_verdict"], expected, key)

    def test_study_reopens_with_failed_node(self):
        mesh = self.root/"registered.msh"
        mesh.write_bytes(b"immutable shared input")
        result = d4.study(self.root, mesh)
        self.assertTrue(Path(result["ledger"]).is_file())
        self.assertEqual(result["summary"]["statuses"],
                         {"0": "completed", "1": "failed", "2": "blocked", "3": "pending"})
        self.assertEqual(result["summary"]["total_nodes"], 4)
        self.assertEqual(result["summary"]["verdict"], Verdict.FAIL)

    def test_profile_import_is_provider_and_symbol_specific(self):
        profile = UdfAbiProfile.fluent_242("windows")
        binary = self.root/"audit.dll"
        binary.write_bytes(pe("fl_mpi2420.exe", "svarIndexMap"))
        self.assertEqual(audit_binary(binary, profile).imports, (("fl_mpi2420.exe", "svarIndexMap", ""),))
        for provider, name in (("fl_mpi2420.exe", "other"), ("unrelated.dll", "svarIndexMap")):
            binary.write_bytes(pe(provider, name))
            with self.assertRaisesRegex(UdfError, "UDF_IMPORT_DENIED"):
                audit_binary(binary, profile)

    def test_promotion_and_red_checks_leave_binary_immutable(self):
        profile = UdfAbiProfile.fluent_242("windows" if os.name == "nt" else "linux")
        work = self.root/"work/udf"
        work.mkdir(parents=True)
        source = work/"transfer.c"
        source.write_bytes(b'#include "udf.h"\nDEFINE_SOURCE(rate,c,t,dS,n){dS[n]=0;return 2;}')
        att = promote_udf(self.root, source, expected_hooks=[("rate", "DEFINE_SOURCE", "fluid")], profile=profile)
        report = d4.red_checks(att, work)
        self.assertEqual(report["RED-01"]["loader_calls"], 0)
        self.assertEqual(sha256_file(att.binary_path), att.binary_sha256)
        self.assertNotEqual(sha256_file(work/att.binary_path.name), att.binary_sha256)
        self.assertEqual(report["RED-02"][2]["error_code"], "UDF_HOOK_DRIFT")
        self.assertEqual(report["RED-02"][-1]["verdict"], Verdict.UNKNOWN)

    def test_live_claim_requires_expression_cold_readback_and_all_exits(self):
        op = dict(path="solution.controls.limits.min_pressure", value=5.)
        spec = dict(native_settings_ops=[op], named_expressions=dict(Inflow=dict(expression=".2 [m/s]")))
        baseline = {'setup.named_expressions.["Inflow"].definition': ".2 [m/s]",
                    'setup.boundary_conditions.velocity_inlet.["port"].momentum.velocity.value': "Inflow"}
        cold = dict(prior_exited=True, reloaded=True, finite_ok=True, tier1_readback=baseline,
                    tier2_readback={op["path"]: 5.})
        methods = dict(tier1_baseline=deepcopy(baseline), tier1_readback=deepcopy(baseline),
                       before={op["path"]: 1.}, tier2_readback={op["path"]: 5.})
        result = dict(reload_receipt=cold, methods=methods, stages=[dict(completed=3)], simulated=False,
                      conservation=dict(overall_verdict=MECHANICAL_MAX_VERDICT), mutation_tier="tier2_extended",
                      final_verified=True)
        report = dict(result=result, solver=dict(build_id="10192"), residual_processes=[],
                      license=dict(exited=True), exit=dict(exited=True), profile_exit=dict(exited=True))
        d4.verify_live(report, spec)
        for field in ("exit", "profile_exit", "license"):
            with self.assertRaises(ValueError):
                d4.verify_live(dict(report, **{field: dict(exited=False)}), spec)
        for field in ("prior_exited", "reloaded", "finite_ok"):
            with self.assertRaises(ValueError):
                d4.verify_live(dict(report, result=dict(result, reload_receipt=dict(cold, **{field: False}))), spec)
        with self.assertRaises(ValueError):
            d4.verify_live(dict(report, residual_processes=[123]), spec)
        spec["named_expressions"]["Inflow"]["expression"] = ".4 [m/s]"
        with self.assertRaises(ValueError):
            d4.verify_live(report, spec)

    def test_frozen_sliding_mesh_has_distinct_zones_and_speed(self):
        import math
        from pyfluent_mcp_compat.fluent242.adapter import setting_name, tier1_settings

        project = self.root/"shaft"
        d4.sliding_graph(project, radius=.021, length=.033, omega=4., size=.014)
        frozen = d4.read(project/"runs/rotate/input/spec-snapshot.json")
        spec = frozen["spec"]
        self.assertEqual(spec["physics"]["flow"]["time_mode"], "transient")
        self.assertEqual(spec["topology"]["regions"]["rotor"]["motion"]["angular_speed_rad_s"], 4.)
        self.assertEqual(spec["topology"]["interfaces"]["joint"]["zones"], ["moving", "fixed"])
        self.assertIn("ale-mass-storage", frozen["conservation_clauses"])
        self.assertEqual(sha256_file(project/spec["source"]["rel_path"]), spec["source"]["sha256"])
        native = {setting_name(k): v for k, v in tier1_settings(spec)}
        axis = 'setup.cell_zone_conditions.fluid.["rotor"].mesh_motion.moving_mesh_axis_direction'
        self.assertEqual(native[axis], [dict(option="value", value=v) for v in (0., 0., 1.)])
        # Gmsh discretizes this circle into ten segments. Its seam is a single vertex.
        self.assertAlmostEqual(spec["execution"]["stages"][0]["time_step_s"] * 4., math.tau/10)

    def test_abi_profile_build_when_bundled_headers_present(self):
        from omp_platform.udf import audit_source, preprocess_source

        source = self.root/"work/udf/feed.c"
        source.parent.mkdir(parents=True)
        source.write_bytes(b'#include "udf.h"\nDEFINE_PROFILE(feed,t,i){face_t f;begin_f_loop(f,t)'
                           b'{F_PROFILE(f,t,i)=.12;}end_f_loop(f,t)}')
        audit = audit_source(source)
        self.assertEqual(audit.verdict, MECHANICAL_MAX_VERDICT)
        expanded = preprocess_source(source.read_text(), entries=audit.entries)
        self.assertEqual(expanded.source_sha256, audit.source_sha256)
        root = os.environ.get("AWP_ROOT242")
        if os.name == "nt" and root and (Path(root)/"fluent/fluent24.2.0/win64/3ddp_node/fl_mpi2420.lib").is_file():
            profile = UdfAbiProfile.fluent_242("windows")
            att = promote_udf(self.root, source, expected_hooks=[("feed", "DEFINE_PROFILE", "inlet")],
                              profile=profile)
            report = audit_binary(att.binary_path, profile)
            self.assertEqual(report.exports, ("feed",))
            self.assertEqual(report.imports, (("fl_mpi2420.exe", "svarIndexMap", ""),))
            self.assertEqual(att.expanded_sha256, expanded.expanded_sha256)
            self.assertEqual(att.binary_path.parent.name, report.binary_sha256)

    def test_cold_flags_distinguish_absent_duplicate_and_active(self):
        key = "sg-dpm?"
        false = f"({key} . #f)"
        observed = d4.cold_model_flags(false, {}, [], 1)
        self.assertEqual(observed, {"models.dpm": False, "coupling.dpm": False})
        for incomplete in ("", false*2, f"({key} . invalid)"):
            self.assertNotIn("models.dpm", d4.cold_model_flags(incomplete, {}, [], 1))
        self.assertIs(d4.cold_model_flags(f"({key} . #t)", {}, [], 1)["models.dpm"], True)
        self.assertIs(d4.cold_model_flags("(sg-mphase? . #f)", {}, [], 2)["models.multiphase"], True)
