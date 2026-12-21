"""Unit tests for upgraded viz audit gates, mpl_helpers, CFF shard merger, y+ stats, and trn parser."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from omp_platform.geometry.step_audit import audit_step_file
from omp_platform.post import (
    extract_wall_yplus_stats,
    parse_fluent_trn,
    read_cff_face_field_merged,
)
from omp_platform.viz import (
    FIGURE_PRESETS,
    audit_figure_manifest,
    audit_report_figure_hashes,
    check_colorbar_ticks,
    nice_colorbar_bounds,
)


def test_presets_have_colorbar_policy() -> None:
    for name, spec in FIGURE_PRESETS.items():
        pol = spec.get("colorbar_policy")
        assert isinstance(pol, dict), f"Missing colorbar_policy on {name}"
        assert pol["uniform_linear_ticks"] is True
        assert pol["uniform_decimals"] is True
        assert pol["honest_log_labels"] is True
        assert pol["zero_clipping"] is True


def test_nice_colorbar_bounds_linear_and_symmetric() -> None:
    lo, hi, ticks, labels = nice_colorbar_bounds(0.31, 22.10, target_intervals=5)
    assert lo <= 0.31 and hi >= 22.10
    assert lo == 0.0 and hi == 25.0
    assert list(labels) == ["0", "5", "10", "15", "20", "25"]
    res = check_colorbar_ticks(ticks, labels, scale="linear", true_range=(0.31, 22.10))
    assert res["verdict"] == "EVIDENCE-COMPLETE"

    lo_s, hi_s, ticks_s, labels_s = nice_colorbar_bounds(-12.3, 14.7, target_intervals=8, symmetric=True)
    assert lo_s == -hi_s and lo_s <= -12.3 and hi_s >= 14.7
    res_s = check_colorbar_ticks(ticks_s, labels_s, scale="linear", true_range=(-12.3, 14.7))
    assert res_s["verdict"] == "EVIDENCE-COMPLETE"


def test_check_colorbar_ticks_catches_bad_spacing_decimals_and_fake_log() -> None:
    r_bad_step = check_colorbar_ticks([0.31, 3.03, 5.76, 8.50], ["0.31", "3.03", "5.76", "8.50"])
    assert r_bad_step["verdict"] == "FAIL"
    assert "non_uniform_tick_spacing" in r_bad_step["issues"]

    r_bad_dec = check_colorbar_ticks([0.0, 5.0, 10.0], ["0", "5.0", "10"])
    assert r_bad_dec["verdict"] == "FAIL"
    assert "inconsistent_decimal_places" in r_bad_dec["issues"]

    r_clip = check_colorbar_ticks([0.0, 10.0, 20.0], ["0", "10", "20"], true_range=(0.0, 25.0))
    assert r_clip["verdict"] == "FAIL"
    assert "colorbar_clips_true_range" in r_clip["issues"]

    r_fake_log = check_colorbar_ticks(
        [0.0, 1.0, 10.0, 1e5],
        ["0", "1", "10", r"$10^6$"],
        scale="symlog",
    )
    assert r_fake_log["verdict"] == "FAIL"
    assert any("misleading_log_label" in s for s in r_fake_log["issues"])

    r_good_log = check_colorbar_ticks(
        [0.0, 1.0, 10.0, 1e2, 1e3],
        ["0", "1", "10", r"$10^2$", r"$10^3$"],
        scale="symlog",
    )
    assert r_good_log["verdict"] == "EVIDENCE-COMPLETE"


def test_audit_manifest_checks_pdf_and_report_hashes(tmp_path: Path) -> None:
    png = tmp_path / "fig1.png"
    pdf = tmp_path / "fig1.pdf"
    rec = tmp_path / "fig1.recipe.json"
    png.write_bytes(b"png-bytes-v1")
    pdf.write_bytes(b"pdf-bytes-v1")
    rec.write_text("{}", encoding="utf-8")

    h_png = hashlib.sha256(png.read_bytes()).hexdigest()
    h_pdf = hashlib.sha256(pdf.read_bytes()).hexdigest()
    h_rec = hashlib.sha256(rec.read_bytes()).hexdigest()

    manifest = tmp_path / "figure_manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "figures": [
                    {
                        "figure_id": "fig1",
                        "image_rel_path": "fig1.png",
                        "image_sha256": h_png,
                        "pdf_rel_path": "fig1.pdf",
                        "pdf_sha256": h_pdf,
                        "recipe_rel_path": "fig1.recipe.json",
                        "recipe_sha256": h_rec,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert audit_figure_manifest(manifest)["verdict"] == "EVIDENCE-COMPLETE"

    # Tampering PDF must fail manifest audit
    pdf.write_bytes(b"pdf-bytes-v2")
    res_pdf = audit_figure_manifest(manifest)
    assert res_pdf["verdict"] == "FAIL"
    assert res_pdf["mismatches"][0]["field"] == "pdf_sha256"

    # Report hash cross-check catches stale prefix
    report = tmp_path / "report.md"
    report.write_text(f"| `fig1` | `{h_png[:12]}` | `deadbeef0000` |\n", encoding="utf-8")
    res_md = audit_report_figure_hashes(report, manifest)
    assert res_md["verdict"] == "FAIL"
    assert res_md["mismatch_count"] == 1

    report.write_text(f"| `fig1` | `{h_png[:12]}` | `{h_rec[:12]}` |\n", encoding="utf-8")
    assert audit_report_figure_hashes(report, manifest)["verdict"] == "EVIDENCE-COMPLETE"


def test_read_cff_face_field_merged_and_yplus(tmp_path: Path) -> None:
    cas = tmp_path / "test.cas.h5"
    dat = tmp_path / "test.dat.h5"
    with h5py.File(cas, "w") as f:
        zt = f.create_group("meshes/1/faces/zoneTopology")
        zt.create_dataset("name", data=np.array([b"wall_a;interior"]))
        zt.create_dataset("minId", data=np.array([1, 6]))
        zt.create_dataset("maxId", data=np.array([5, 10]))
        zt.create_dataset("zoneType", data=np.array([3, 2]))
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
    assert merged["shard_keys"] == ["1", "2"]
    assert merged["total_count"] == 10
    assert float(merged["values"].sum()) == pytest.approx(55.0)

    yp = extract_wall_yplus_stats(cas, dat)
    assert yp["overall"]["bands_pct"] == {"<1": 20.0, "1-5": 20.0, "5-30": 20.0, "30-300": 20.0, ">=300": 20.0}
    assert "wall_a" in yp["zones"]


def test_parse_fluent_trn(tmp_path: Path) -> None:
    trn = tmp_path / "run.trn"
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
    assert parsed["last_coupled_residuals"]["iter"] == 260
    assert parsed["last_coupled_residuals"]["values"]["continuity"] == pytest.approx(0.37319)
    assert parsed["last_species_residual"]["iter"] == 510
    assert parsed["last_species_residual"]["values"]["sf6"] == pytest.approx(5.7428e-7)
    assert parsed["net_mass_flux_kg_s"] == pytest.approx(-0.020049)
    assert parsed["high_continuity_residual"] is True
    assert parsed["divergence_flags"] == []


def test_step_audit_flags_brep_with_voids(tmp_path: Path) -> None:
    stp = tmp_path / "voided.STEP"
    stp.write_text(
        "ISO-10303-21;\nDATA;\n#1 = SI_UNIT ( .MILLI., .METRE. );\n#2 = BREP_WITH_VOIDS ( 's', #3, ( #4 ) );\nENDSEC;\n",
        encoding="ascii",
    )
    res = audit_step_file(stp)
    assert res["length_unit"] == "mm"
    assert "PF-MESH-BREP-VOIDS" in res["pitfalls"]


def test_validate_mesh_unit_config() -> None:
    from omp_platform.meshing import validate_mesh_unit_config

    ok = validate_mesh_unit_config(declared_unit="mm", min_size=1.0, max_size=200.0, bbox_span=10000.0)
    assert ok["status"] == "ok"
    assert ok["errors"] == []
    assert ok["warnings"] == []

    bad = validate_mesh_unit_config(declared_unit="cm", min_size=5.0, max_size=1.0)
    assert bad["status"] == "blocked"
    codes = {e["code"] for e in bad["errors"]}
    assert {"invalid_coord_unit", "min_size_exceeds_max_size"} <= codes

    warn = validate_mesh_unit_config(
        declared_unit="mm",
        min_size=0.001,
        max_size=12000.0,
        bbox_span=10000.0,
        scale_on_read_mesh=True,
    )
    assert warn["status"] == "warning"
    wcodes = {w["code"] for w in warn["warnings"]}
    assert {
        "suspected_meter_value_in_mm_mode",
        "double_scale_risk_on_solver_read_mesh",
        "max_size_exceeds_bbox_span",
        "min_size_extremely_small_vs_bbox",
    } <= wcodes


def test_report_build_markers_and_check_sync(tmp_path: Path) -> None:
    from omp_fluent_mcp.cli import main as cli_main
    from omp_platform.post import build_offline_report, check_report_sync
    from omp_platform.store import RunStore
    from omp_platform.verdicts import Verdict

    run_dir = tmp_path / "run_001"
    store = RunStore(run_dir)
    store.init_run(run_id="run_001", decision="test")

    built = build_offline_report(run_dir)
    assert built["status"] == "ok"
    report_path = Path(built["report_path"])
    content = report_path.read_text(encoding="utf-8")
    assert "<!-- omp:auto:gates:start -->" in content
    assert "<!-- omp:auto:transactions:start -->" in content
    assert "<!-- omp:auto:artifacts:start -->" in content

    synced = check_report_sync(run_dir)
    assert synced["status"] == "ok"
    assert synced["sync_errors"] == []
    assert cli_main(["build-report", str(run_dir), "--check"]) == 0

    # Mutate a gate in state.db without rebuilding report -> stale detected.
    store.set_gate(gate_id="mesh_quality", verdict=Verdict.EVIDENCE_COMPLETE, reason="updated")
    stale = check_report_sync(run_dir)
    assert stale["status"] == "stale"
    assert any(e["section"] == "gates" for e in stale["sync_errors"])
    assert cli_main(["build-report", str(run_dir), "--check"]) == 1

    # Missing marker detection.
    report_path.write_text("# manual report without markers\n", encoding="utf-8")
    missing = check_report_sync(run_dir)
    assert missing["status"] == "stale"
    assert any(e["reason"] == "missing_auto_sync_marker" for e in missing["sync_errors"])

    # With figure_manifest.json: matching hashes must pass, mismatched must fail.
    from omp_platform.store import sha256_file
    import json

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
    assert with_fig_ok["status"] == "ok"
    assert with_fig_ok["figure_hash_audit"]["verdict"] == "EVIDENCE-COMPLETE"

    report_path.write_text(
        report_path.read_text(encoding="utf-8").replace(h, "000000000000"),
        encoding="utf-8",
    )
    with_fig_bad = check_report_sync(run_dir, manifest_path=manifest)
    assert with_fig_bad["status"] == "stale"
    assert any(e["section"] == "figure_hashes" for e in with_fig_bad["sync_errors"])
