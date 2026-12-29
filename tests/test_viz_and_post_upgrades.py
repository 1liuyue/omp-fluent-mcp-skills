"""Unit tests for upgraded viz audit gates, mpl_helpers, CFF shard merger, y+ stats, and trn parser."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from omp_platform.geometry.step_audit import audit_step_file
from omp_platform.meshing import validate_mesh_unit_config
from omp_platform.post import (
    build_offline_report,
    check_report_sync,
    extract_wall_yplus_stats,
    parse_fluent_trn,
    read_cff_face_field_merged,
)
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import Verdict
from omp_platform.viz import (
    FIGURE_PRESETS,
    audit_figure_manifest,
    audit_report_figure_hashes,
    check_colorbar_ticks,
    nice_colorbar_bounds,
)


class TestVizAndPostUpgrades(unittest.TestCase):
    def test_presets_have_colorbar_policy(self) -> None:
        for name, spec in FIGURE_PRESETS.items():
            pol = spec.get("colorbar_policy")
            self.assertIsInstance(pol, dict, f"Missing colorbar_policy on {name}")
            self.assertTrue(pol["uniform_linear_ticks"])
            self.assertTrue(pol["uniform_decimals"])
            self.assertTrue(pol["honest_log_labels"])
            self.assertTrue(pol["zero_clipping"])

    def test_nice_colorbar_bounds_linear_and_symmetric(self) -> None:
        lo, hi, ticks, labels = nice_colorbar_bounds(0.31, 22.10, target_intervals=5)
        self.assertLessEqual(lo, 0.31)
        self.assertGreaterEqual(hi, 22.10)
        self.assertEqual((lo, hi), (0.0, 25.0))
        self.assertEqual(list(labels), ["0", "5", "10", "15", "20", "25"])
        res = check_colorbar_ticks(ticks, labels, scale="linear", true_range=(0.31, 22.10))
        self.assertEqual(res["verdict"], "EVIDENCE-COMPLETE")

        lo_s, hi_s, ticks_s, labels_s = nice_colorbar_bounds(-12.3, 14.7, target_intervals=8, symmetric=True)
        self.assertEqual(lo_s, -hi_s)
        self.assertLessEqual(lo_s, -12.3)
        self.assertGreaterEqual(hi_s, 14.7)
        res_s = check_colorbar_ticks(ticks_s, labels_s, scale="linear", true_range=(-12.3, 14.7))
        self.assertEqual(res_s["verdict"], "EVIDENCE-COMPLETE")

    def test_check_colorbar_ticks_catches_bad_spacing_decimals_and_fake_log(self) -> None:
        r_bad_step = check_colorbar_ticks([0.31, 3.03, 5.76, 8.50], ["0.31", "3.03", "5.76", "8.50"])
        self.assertEqual(r_bad_step["verdict"], "FAIL")
        self.assertIn("non_uniform_tick_spacing", r_bad_step["issues"])

        r_bad_dec = check_colorbar_ticks([0.0, 5.0, 10.0], ["0", "5.0", "10"])
        self.assertEqual(r_bad_dec["verdict"], "FAIL")
        self.assertIn("inconsistent_decimal_places", r_bad_dec["issues"])

        r_clip = check_colorbar_ticks([0.0, 10.0, 20.0], ["0", "10", "20"], true_range=(0.0, 25.0))
        self.assertEqual(r_clip["verdict"], "FAIL")
        self.assertIn("colorbar_clips_true_range", r_clip["issues"])

        r_fake_log = check_colorbar_ticks(
            [0.0, 1.0, 10.0, 1e5],
            ["0", "1", "10", r"$10^6$"],
            scale="symlog",
        )
        self.assertEqual(r_fake_log["verdict"], "FAIL")
        self.assertTrue(any("misleading_log_label" in s for s in r_fake_log["issues"]))

        r_good_log = check_colorbar_ticks(
            [0.0, 1.0, 10.0, 1e2, 1e3],
            ["0", "1", "10", r"$10^2$", r"$10^3$"],
            scale="symlog",
        )
        self.assertEqual(r_good_log["verdict"], "EVIDENCE-COMPLETE")

    def test_audit_manifest_checks_pdf_and_report_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = root / "fig1.png"
            pdf = root / "fig1.pdf"
            rec = root / "fig1.recipe.json"
            png.write_bytes(b"PNG-DATA")
            pdf.write_bytes(b"PDF-DATA")
            rec.write_text('{"ok": true}\n', encoding="utf-8")

            def _h(p: Path) -> str:
                return hashlib.sha256(p.read_bytes()).hexdigest()

            manifest = root / "figure_manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "figures": [
                            {
                                "figure_id": "fig1",
                                "image_rel_path": "fig1.png",
                                "image_sha256": _h(png),
                                "pdf_rel_path": "fig1.pdf",
                                "pdf_sha256": _h(pdf),
                                "recipe_rel_path": "fig1.recipe.json",
                                "recipe_sha256": _h(rec),
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(audit_figure_manifest(manifest)["verdict"], "EVIDENCE-COMPLETE")

            # Tamper PDF -> manifest audit must FAIL
            pdf.write_bytes(b"TAMPERED-PDF")
            res = audit_figure_manifest(manifest)
            self.assertEqual(res["verdict"], "FAIL")
            self.assertEqual(res["mismatches"][0]["field"], "pdf_sha256")

            # Report hash cross-check
            report = root / "report.md"
            report.write_text(
                f"| `fig1` | `{_h(png)[:12]}` | `{_h(rec)[:12]}` |\n",
                encoding="utf-8",
            )
            self.assertEqual(audit_report_figure_hashes(report, manifest)["verdict"], "EVIDENCE-COMPLETE")

            report.write_text("| `fig1` | `deadbeef1234` | `cafebabe5678` |\n", encoding="utf-8")
            bad = audit_report_figure_hashes(report, manifest)
            self.assertEqual(bad["verdict"], "FAIL")
            self.assertEqual(bad["mismatch_count"], 2)

    @unittest.skipUnless(importlib.util.find_spec("h5py") is not None, "h5py not installed")
    def test_read_cff_face_field_merged_and_yplus(self) -> None:
        import h5py

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas = root / "sample.cas.h5"
            dat = root / "sample.dat.h5"
            with h5py.File(cas, "w") as f:
                ft = f.create_group("meshes/1/faces/zoneTopology")
                ft.create_dataset("id", data=np.array([10, 11]))
                ft.create_dataset("zoneType", data=np.array([3, 10]))
                ft.create_dataset("minId", data=np.array([1, 6]))
                ft.create_dataset("maxId", data=np.array([5, 10]))
                ft.create_dataset("name", data=np.array([b"wall_a;inlet_a"]))
            with h5py.File(dat, "w") as f:
                g = f.create_group("results/1/phase-1/faces/SV_FLUX")
                d1 = g.create_dataset("1", data=np.array([1.0, 2.0, 3.0, 4.0, 5.0]))
                d1.attrs["minId"] = np.array([1])
                d2 = g.create_dataset("2", data=np.array([6.0, 7.0, 8.0, 9.0, 10.0]))
                d2.attrs["minId"] = np.array([6])

                gy = f.create_group("results/1/phase-1/faces/SV_WALL_YPLUS")
                dy = gy.create_dataset("1", data=np.array([0.5, 3.0, 15.0, 100.0, 400.0]))
                dy.attrs["minId"] = np.array([1])

            merged = read_cff_face_field_merged(dat, "SV_FLUX")
            self.assertEqual(merged["shard_keys"], ["1", "2"])
            self.assertEqual(merged["total_count"], 10)
            self.assertAlmostEqual(float(merged["values"].sum()), 55.0)

            yp = extract_wall_yplus_stats(cas, dat)
            self.assertEqual(
                yp["overall"]["bands_pct"],
                {"<1": 20.0, "1-5": 20.0, "5-30": 20.0, "30-300": 20.0, ">=300": 20.0},
            )
            self.assertIn("wall_a", yp["zones"])

    def test_parse_fluent_trn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "run.trn"
            trn.write_text(
                "\n".join(
                    [
                        "  iter  continuity  x-velocity  y-velocity  z-velocity           k       omega         sf6     time/iter",
                        "   259  3.7500e-01  1.9000e-04  2.1000e-04  1.6000e-04  3.4000e-03  2.4000e-03  1.1000e-03  0:00:04    1",
                        "   260  3.7319e-01  1.8800e-04  2.0500e-04  1.5800e-04  3.5124e-03  2.4661e-03  1.0500e-03  0:00:00    0",
                        "  iter         sf6     time/iter",
                        "   510  5.7428e-07  0:00:00    0",
                        "                  Mass Flow Rate               [kg/s]",
                        "-------------------------------- --------------------",
                        "                           inlet            795.05658",
                        "                          outlet           -795.08415",
                        "                ---------------- --------------------",
                        "                             Net            -0.020049",
                    ]
                ),
                encoding="utf-8",
            )
            parsed = parse_fluent_trn(trn)
            self.assertEqual(parsed["last_coupled_residuals"]["iter"], 260)
            self.assertAlmostEqual(parsed["last_coupled_residuals"]["values"]["continuity"], 0.37319)
            self.assertEqual(parsed["last_species_residual"]["iter"], 510)
            self.assertAlmostEqual(parsed["last_species_residual"]["values"]["sf6"], 5.7428e-7)
            self.assertAlmostEqual(parsed["net_mass_flux_kg_s"], -0.020049)
            self.assertTrue(parsed["high_continuity_residual"])
            self.assertEqual(parsed["continuity_diagnostic"]["status"], "likely_warm_start_scaling_artifact")
            self.assertEqual(parsed["divergence_flags"], [])

    def test_step_audit_flags_brep_with_voids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stp = Path(tmp) / "voided.STEP"
            stp.write_text(
                "ISO-10303-21;\nDATA;\n#1 = SI_UNIT ( .MILLI., .METRE. );\n#2 = BREP_WITH_VOIDS ( 's', #3, ( #4 ) );\nENDSEC;\n",
                encoding="ascii",
            )
            res = audit_step_file(stp)
            self.assertEqual(res["length_unit"], "mm")
            self.assertIn("PF-MESH-BREP-VOIDS", res["pitfalls"])

    def test_validate_mesh_unit_config(self) -> None:
        ok = validate_mesh_unit_config(declared_unit="mm", min_size=1.0, max_size=200.0, bbox_span=10000.0)
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["errors"], [])
        self.assertEqual(ok["warnings"], [])

        bad = validate_mesh_unit_config(declared_unit="cm", min_size=5.0, max_size=1.0)
        self.assertEqual(bad["status"], "blocked")
        codes = {e["code"] for e in bad["errors"]}
        self.assertTrue({"invalid_coord_unit", "min_size_exceeds_max_size"} <= codes)

        warn = validate_mesh_unit_config(
            declared_unit="mm",
            min_size=0.001,
            max_size=12000.0,
            bbox_span=10000.0,
            scale_on_read_mesh=True,
        )
        self.assertEqual(warn["status"], "warning")
        wcodes = {w["code"] for w in warn["warnings"]}
        self.assertTrue(
            {
                "suspected_meter_value_in_mm_mode",
                "double_scale_risk_on_solver_read_mesh",
                "max_size_exceeds_bbox_span",
                "min_size_extremely_small_vs_bbox",
            }
            <= wcodes
        )

    def test_report_build_markers_and_check_sync(self) -> None:
        from omp_fluent_mcp.cli import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_001"
            store = RunStore(run_dir)
            store.init_run(run_id="run_001", decision="test")

            built = build_offline_report(run_dir)
            self.assertEqual(built["status"], "ok")
            report_path = Path(built["report_path"])
            content = report_path.read_text(encoding="utf-8")
            self.assertIn("<!-- omp:auto:gates:start -->", content)
            self.assertIn("<!-- omp:auto:transactions:start -->", content)
            self.assertIn("<!-- omp:auto:artifacts:start -->", content)

            synced = check_report_sync(run_dir)
            self.assertEqual(synced["status"], "ok")
            self.assertEqual(synced["sync_errors"], [])
            self.assertEqual(cli_main(["build-report", str(run_dir), "--check"]), 0)

            # Mutate a gate in state.db without rebuilding report -> stale detected.
            store.set_gate(gate_id="inputs", verdict=Verdict.EVIDENCE_COMPLETE, reason="updated")
            stale = check_report_sync(run_dir)
            self.assertEqual(stale["status"], "stale")
            self.assertTrue(any(e["section"] == "gates" for e in stale["sync_errors"]))
            self.assertEqual(cli_main(["build-report", str(run_dir), "--check"]), 1)

            # Missing marker detection.
            report_path.write_text("# manual report without markers\n", encoding="utf-8")
            missing = check_report_sync(run_dir)
            self.assertEqual(missing["status"], "stale")
            self.assertTrue(any(e["reason"] == "missing_auto_sync_marker" for e in missing["sync_errors"]))
            with self.assertRaisesRegex(ValueError, 'report_modified_or_unregistered'):
                build_offline_report(run_dir)
            self.assertEqual(report_path.read_text(encoding='utf-8'), '# manual report without markers\n')
            report_path.rename(run_dir / 'result' / 'manual.md')

            # Matching figure hashes do not authenticate a post-publication report edit.
            fig_dir = run_dir / "result" / "figures"
            fig_dir.mkdir(parents=True, exist_ok=True)
            png = fig_dir / "fig1.png"
            png.write_bytes(b"fake-png-bytes")
            h = sha256_file(png)[:12]
            manifest = fig_dir / "figure_manifest.json"
            manifest.write_text(
                json.dumps({"figures": [{"figure_id": "fig1", "image_sha256": sha256_file(png)}]}),
                encoding="utf-8",
            )
            build_offline_report(run_dir)
            report_path.write_text(
                report_path.read_text(encoding="utf-8") + f"\n| `fig1` | `{h}` |\n",
                encoding="utf-8",
            )
            with_fig_ok = check_report_sync(run_dir, manifest_path=manifest)
            self.assertEqual(with_fig_ok["status"], "stale")
            self.assertEqual(with_fig_ok["figure_hash_audit"]["verdict"], "EVIDENCE-COMPLETE")

            report_path.write_text(
                report_path.read_text(encoding="utf-8").replace(h, "000000000000"),
                encoding="utf-8",
            )
            with_fig_bad = check_report_sync(run_dir, manifest_path=manifest)
            self.assertEqual(with_fig_bad["status"], "stale")
            self.assertTrue(any(e["section"] == "figure_hashes" for e in with_fig_bad["sync_errors"]))

    def test_stage2_code_distilled_scales_profile_trn_and_pitfall_guards(self) -> None:
        from omp_platform.physics import evaluate_velocity_profile_validation, operating_scales
        from omp_platform.tx import precheck_transaction

        # 1. operating_scales Ri and Pr
        sc = operating_scales(
            velocity_m_s=2.0,
            length_m=1.0,
            density_kg_m3=1.2,
            viscosity_pa_s=1.8e-5,
            delta_density_kg_m3=0.5,
            specific_heat_j_kg_k=1005.0,
            thermal_conductivity_w_m_k=0.026,
        )
        self.assertGreater(sc["richardson"], 0.05)
        self.assertTrue(sc["buoyancy_significant"])
        self.assertEqual(sc["buoyancy_regime"], "mixed_convection")
        self.assertAlmostEqual(sc["prandtl"], 1.8e-5 * 1005.0 / 0.026, places=5)

        # 2. Velocity profile validation rejects perfect Pearson r=1.0 with 30% amplitude bias
        obs = [1.0, 2.0, 3.0, 4.0, 5.0]
        sim_biased = [v * 1.3 for v in obs]
        v_bad = evaluate_velocity_profile_validation(sim_biased, obs, denominator_mode="mean_abs", max_nrmse=0.10)
        self.assertAlmostEqual(v_bad["pearson_r_auxiliary"], 1.0, places=6)
        self.assertEqual(v_bad["verdict"], Verdict.FAIL.value)
        self.assertIn("nrmse_exceeds_tolerance", v_bad["failures"])

        v_ok = evaluate_velocity_profile_validation([1.02, 1.98, 3.01, 3.99, 5.03], obs, max_nrmse=0.05)
        self.assertEqual(v_ok["verdict"], Verdict.EVIDENCE_COMPLETE.value)

        # 3. Pitfall precheck guards in precheck_transaction
        pre = precheck_transaction(
            {"regime": {"turbulent": True}},
            {
                "number_of_points": 2000,
                "boundary_type": "pressure-outlet",
                "species_mass_fraction": 0.0,
                "tliquidus": 933.0,
                "species_transport": True,
                "mixture_density_option": "constant",
            },
        )
        self.assertEqual(pre["overall_verdict"], Verdict.BLOCKED.value)
        pids = {r["pitfall_id"] for r in pre["repairs"]}
        self.assertEqual(
            pids,
            {
                "PF-RAKE-POINTS-LIMIT-1000",
                "PF-OUTLET-BACKFLOW-SPECIES",
                "PF-SOLIDIFICATION-TYPO-DELH",
                "PF-SPECIES-MIXTURE-DENSITY",
            },
        )

    @staticmethod
    def _write_rgb_png(path: Path, rgb: np.ndarray) -> Path:
        import struct
        import zlib

        height, width, channels = rgb.shape
        assert channels == 3
        raw = b"".join(b"\x00" + rgb[y].astype("uint8").tobytes() for y in range(height))

        def _chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw))
            + _chunk(b"IEND", b"")
        )
        path.write_bytes(png_bytes)
        return path

    def test_arch_phase3_render_worker_audit_and_trn_upgrades(self) -> None:
        import json
        import numpy as np

        try:
            from PIL import Image as _PilImage  # type: ignore[import-not-found]

            has_pil = _PilImage is not None
        except Exception:
            has_pil = False

        from omp_platform.post.trn_parser import parse_fluent_trn
        from omp_platform.store import RunStore
        from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
        from omp_platform.viz import (
            audit_figure_manifest,
            check_image_content,
            execute_render_worker,
            render_figure_contract,
        )

        # 1. Single-pixel stray dot in an all-white image is rejected as nearly_blank_image
        nearly_blank = np.full((100, 100, 3), 255, dtype=np.uint8)
        nearly_blank[0, 0] = [0, 0, 0]
        qc_nb = check_image_content(nearly_blank)
        self.assertEqual(qc_nb["verdict"], Verdict.FAIL.value)
        self.assertEqual(qc_nb["reason"], "nearly_blank_image")
        self.assertLess(qc_nb["non_background_ratio"], 0.005)

        # 2. audit_figure_manifest enforces strict XOR on (path, sha256)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "arch-p3-run"
            store = RunStore(run_dir)
            store.init_run(decision="arch-phase3")

            fig_dir = run_dir / "result" / "figures"
            fig_dir.mkdir(parents=True, exist_ok=True)
            mpath = fig_dir / "figure_manifest.json"
            mpath.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "figures": [
                            {
                                "figure_id": "fig-null-sha",
                                "image_rel_path": "single/fig-null-sha.png",
                                "image_sha256": None,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            bad_m = audit_figure_manifest(mpath)
            self.assertEqual(bad_m["verdict"], Verdict.FAIL.value)
            self.assertEqual(bad_m["mismatches"][0]["reason"], "missing_sha256_for_declared_path")
            mpath.unlink()  # Reset manifest before testing clean render_worker closed loop

            # 3. Closed-loop render_worker: rejects blank image (when Pillow is available), accepts rich image
            render_figure_contract(run_dir, figure_id="fig-contour-1", template="contour_2d", backend="auto")

            def _render_bad(_recipe: dict, out_png: Path) -> Path:
                return self._write_rgb_png(out_png, nearly_blank)

            bad_rw = execute_render_worker(run_dir, figure_id="fig-contour-1", render_callable=_render_bad)
            if has_pil:
                self.assertEqual(bad_rw["status"], "qc_failed")
                self.assertEqual(bad_rw["verdict"], Verdict.FAIL.value)
            else:
                self.assertEqual(bad_rw["status"], "rendered")
                self.assertEqual(bad_rw["qc"]["reason"], "pillow_not_installed_for_pixel_qc")

            def _render_good(_recipe: dict, out_png: Path) -> Path:
                grad = np.zeros((80, 120, 3), dtype=np.uint8)
                grad[:, :, 0] = np.linspace(0, 255, 120, dtype=np.uint8)[None, :]
                grad[:, :, 2] = np.linspace(255, 0, 80, dtype=np.uint8)[:, None]
                return self._write_rgb_png(out_png, grad)

            ok_rw = execute_render_worker(run_dir, figure_id="fig-contour-1", render_callable=_render_good)
            self.assertEqual(ok_rw["status"], "rendered")
            self.assertEqual(ok_rw["verdict"], MECHANICAL_MAX_VERDICT.value if has_pil else Verdict.UNKNOWN.value)
            self.assertTrue(ok_rw["image_rendered"])
            self.assertEqual(ok_rw["manifest_audit"]["verdict"], MECHANICAL_MAX_VERDICT.value)
            art_roles = {a["role"] for a in store.list_artifacts()}
            self.assertIn("figure_image", art_roles)
            self.assertIn("figure_manifest", art_roles)

            # 4. trn_parser: 3-column 2D laminar residuals, pathology warnings, and non-kg/s mass unit
            trn = root / "laminar_2d.trn"
            trn.write_text(
                "\n".join(
                    [
                        "  iter  continuity  x-velocity  y-velocity     time/iter",
                        "     1  1.0000e+00  2.5000e-01  1.2000e-01  0:00:01  10",
                        " reversed flow in 4 faces on pressure-outlet 7.",
                        " turbulent viscosity limited to viscosity ratio of 1.000000e+05 in 12 cells",
                        " temperature limited to 3.000000e+02 in 3 cells on zone 5",
                        "     2  4.2000e-04  1.1000e-04  8.5000e-05  0:00:01   9",
                        "",
                        "               Mass Flow Rate [g/s]",
                        "----------------------------------------------------",
                        "                  inlet                   12.5000",
                        "                 outlet                  -12.4990",
                        "                    Net                    0.0010",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            parsed = parse_fluent_trn(trn)
            self.assertIsNotNone(parsed["last_coupled_residuals"])
            self.assertEqual(parsed["last_coupled_residuals"]["iter"], 2)
            self.assertEqual(parsed["last_coupled_residuals"]["columns"], ["continuity", "x-velocity", "y-velocity"])
            self.assertEqual(parsed["mass_flux_unit"], "g/s")
            self.assertAlmostEqual(parsed["net_mass_flux_kg_s"], 0.001)
            self.assertIn("reversed_flow", parsed["pathology_warnings"])
            self.assertIn("turbulent_viscosity_limited", parsed["pathology_warnings"])
            self.assertIn("temperature_limited", parsed["pathology_warnings"])

    def test_red_team_r3_concurrent_render_worker_manifest_locking(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        import numpy as np

        try:
            from PIL import Image as _PilImage  # type: ignore[import-not-found]

            has_pil = _PilImage is not None
        except Exception:
            has_pil = False

        from omp_platform.store import RunStore
        from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
        from omp_platform.viz import audit_figure_manifest, execute_render_worker, render_figure_contract

        def _render_pattern(idx: int):
            def _fn(_recipe: dict, out_png: Path) -> Path:
                arr = np.zeros((64, 64, 3), dtype=np.uint8)
                arr[:, :, 0] = np.linspace(0, 255, 64, dtype=np.uint8)[None, :]
                arr[:, :, 1] = (idx * 37) % 256
                arr[:, :, 2] = np.linspace(255, 0, 64, dtype=np.uint8)[:, None]
                return self._write_rgb_png(out_png, arr)

            return _fn

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Case A: with initialized state.db (SQLite BEGIN IMMEDIATE lock)
            run_with_db = root / "concurrent-with-db"
            RunStore(run_with_db).init_run(decision="r3-concurrent-db")
            fig_ids = [f"fig-db-{i}" for i in range(6)]
            for fid in fig_ids:
                render_figure_contract(run_with_db, figure_id=fid, template="contour_2d", backend="auto")

            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(
                    pool.map(
                        lambda pair: execute_render_worker(
                            run_with_db,
                            figure_id=pair[1],
                            render_callable=_render_pattern(pair[0]),
                        ),
                        enumerate(fig_ids),
                    )
                )
            expected_verdict = MECHANICAL_MAX_VERDICT.value if has_pil else Verdict.UNKNOWN.value
            for res in results:
                self.assertEqual(res["status"], "rendered")
                self.assertEqual(res["verdict"], expected_verdict)

            mpath_db = run_with_db / "result" / "figures" / "figure_manifest.json"
            manifest_db = json.loads(mpath_db.read_text(encoding="utf-8"))
            self.assertEqual({f["figure_id"] for f in manifest_db["figures"]}, set(fig_ids))
            self.assertEqual(audit_figure_manifest(mpath_db)["verdict"], MECHANICAL_MAX_VERDICT.value)

            # Case B: standalone directory without state.db (exclusive lockfile fallback)
            run_no_db = root / "concurrent-no-db"
            fig_ids_b = [f"fig-nodb-{i}" for i in range(4)]
            for fid in fig_ids_b:
                render_figure_contract(run_no_db, figure_id=fid, template="contour_2d", backend="auto")

            with ThreadPoolExecutor(max_workers=4) as pool:
                results_b = list(
                    pool.map(
                        lambda pair: execute_render_worker(
                            run_no_db,
                            figure_id=pair[1],
                            render_callable=_render_pattern(pair[0]),
                        ),
                        enumerate(fig_ids_b),
                    )
                )
            for res in results_b:
                self.assertEqual(res["status"], "rendered")

            mpath_nodb = run_no_db / "result" / "figures" / "figure_manifest.json"
            manifest_nodb = json.loads(mpath_nodb.read_text(encoding="utf-8"))
            self.assertEqual({f["figure_id"] for f in manifest_nodb["figures"]}, set(fig_ids_b))
            self.assertEqual(audit_figure_manifest(mpath_nodb)["verdict"], MECHANICAL_MAX_VERDICT.value)
            self.assertFalse((run_no_db / "result" / "figures" / ".figure_manifest.lock").exists())


if __name__ == "__main__":
    unittest.main()
