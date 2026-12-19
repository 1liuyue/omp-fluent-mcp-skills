"""Offline SOP companion tools bridging omp_platform into pyfluent-compat MCP.

All handlers here are read-only or write only to explicit user-provided output
paths, never launch Fluent, and never mutate read-only source inputs.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from .error_receipt import error_envelope, recovery_directive


def ensure_workspace_on_path() -> Path:
    """Ensure the sibling ``omp_platform`` package root is importable."""
    pkg_root = Path(__file__).resolve().parents[1]
    if str(pkg_root) not in sys.path:
        sys.path.insert(0, str(pkg_root))
    return pkg_root


ensure_workspace_on_path()

from omp_platform.autopilot import evaluate_transcript_and_plan
from omp_platform.field_validation import validate_field_vs_cfd
from omp_platform.gci_sensitivity import compute_gci, rank_sensitivity
from omp_platform.l4a_artifacts import l4a_call_envelope
from omp_platform.monitor_audit import audit_monitor_file
from omp_platform.operating_point import convert_and_crosscheck
from omp_platform.physics_oracle import run_oracle
from omp_platform.pitfalls import load_pitfalls, match_text
from omp_platform.preflight import probe_resources
from omp_platform.step_audit import audit_step_file, clean_step_ascii
from omp_platform.vision_critic import critique_figure
from omp_platform.yplus_audit import audit_yplus_arrays, audit_yplus_csv


def _sop_error(exc: Exception) -> dict[str, Any]:
    invalid = isinstance(exc, (ValueError, FileNotFoundError, KeyError))
    return error_envelope(
        error_code="invalid_arguments" if invalid else "execution_error",
        message=f"{type(exc).__name__}: {exc}",
        error_class="precondition" if invalid else "internal",
        recovery=recovery_directive(
            "fix_arguments" if invalid else "retry", retryable=not invalid
        ),
        details={
            "diagnostic": {
                "exception": type(exc).__name__,
                "message": str(exc),
            }
        },
    )


def _invalid_arguments(message: str, **projection: Any) -> dict[str, Any]:
    return error_envelope(
        error_code="invalid_arguments",
        message=message,
        error_class="precondition",
        recovery=recovery_directive("fix_arguments"),
        **projection,
    )


def _l4a_success(receipt: dict[str, Any], field: str) -> dict[str, Any]:
    """Return one L4a result with call status, evidence status and its locator.

    ``status`` stays the legacy call-status projection; ``evidence_status`` is
    the receipt's own verdict, so an ``ok`` call can coexist with ``FAIL`` or
    ``WARN`` evidence. The Tool Surface only adds tool/route identity later.
    """
    return {"status": "ok", **l4a_call_envelope(receipt), field: receipt}


async def convert_operating_point_tool(
    temp_c: float | None = None,
    temp_k: float | None = None,
    pressure_pa: float = 101325.0,
    molar_mass_g_mol: float = 28.96,
    gamma: float = 1.4,
    diameter_m: float | None = None,
    area_m2: float | None = None,
    q_normal_nm3_h: float | None = None,
    q_actual_m3_h: float | None = None,
    mass_flow_kg_s: float | None = None,
    bulk_velocity_m_s: float | None = None,
    h2o_vol_frac: float = 0.0,
    dry_basis_input: bool = False,
    tolerance_rel: float = 0.05,
) -> dict[str, Any]:
    """L0 normal<->actual gas operating-point conversion and cross-check."""
    try:
        report = convert_and_crosscheck(
            temp_c=temp_c,
            temp_k=temp_k,
            pressure_pa=pressure_pa,
            molar_mass_g_mol=molar_mass_g_mol,
            gamma=gamma,
            diameter_m=diameter_m,
            area_m2=area_m2,
            q_normal_nm3_h=q_normal_nm3_h,
            q_actual_m3_h=q_actual_m3_h,
            mass_flow_kg_s=mass_flow_kg_s,
            bulk_velocity_m_s=bulk_velocity_m_s,
            h2o_vol_frac=h2o_vol_frac,
            dry_basis_input=dry_basis_input,
            tolerance_rel=tolerance_rel,
        )
        return {"status": "ok", "operating_point": report.to_dict()}
    except Exception as exc:
        return _sop_error(exc)


async def audit_step_geometry_tool(
    step_path: str,
    clean_output_path: str | None = None,
) -> dict[str, Any]:
    """L1 STEP pre-flight audit and optional non-destructive ASCII cleaning."""
    try:
        report = audit_step_file(step_path)
        payload: dict[str, Any] = {"status": "ok", "audit": report.to_dict()}
        if clean_output_path:
            payload["cleaned"] = clean_step_ascii(step_path, clean_output_path)
        return payload
    except Exception as exc:
        return _sop_error(exc)


async def physics_oracle_check_tool(
    rho: float | None = None,
    velocity: float | None = None,
    diameter: float | None = None,
    mu: float | None = None,
    turbulence_model: str = "",
    length: float | None = None,
    simulated_dp_pa: float | None = None,
    roughness_m: float = 0.0,
    inflow_kg_s: float | None = None,
    outflow_kg_s: float | None = None,
    continuity_tol_rel: float = 1e-3,
    yplus_mean: float | None = None,
    yplus_max: float | None = None,
    wall_treatment: str | None = None,
) -> dict[str, Any]:
    """L2/L3 order-of-magnitude physics oracle sanity check."""
    spec: dict[str, Any] = {"turbulence_model": turbulence_model, "roughness_m": roughness_m, "continuity_tol_rel": continuity_tol_rel}
    for key, val in (
        ("rho", rho),
        ("velocity", velocity),
        ("diameter", diameter),
        ("mu", mu),
        ("length", length),
        ("simulated_dp_pa", simulated_dp_pa),
        ("inflow_kg_s", inflow_kg_s),
        ("outflow_kg_s", outflow_kg_s),
        ("yplus_mean", yplus_mean),
        ("yplus_max", yplus_max),
        ("wall_treatment", wall_treatment),
    ):
        if val is not None:
            spec[key] = val
    try:
        res = run_oracle(spec)
        return {"status": "ok", "oracle": res}
    except Exception as exc:
        return _sop_error(exc)


async def query_pitfalls_tool(
    text: str = "",
    mode: str = "symptom",
    version: str | None = None,
) -> dict[str, Any]:
    """L2 pitfalls knowledge-base matcher (or full catalog when text is empty)."""
    try:
        if not text.strip():
            items = load_pitfalls()
            return {
                "status": "ok",
                "count": len(items),
                "pitfalls": [
                    {"id": p.id, "category": p.category, "severity": p.severity, "summary": p.summary, "fix": p.fix}
                    for p in items
                ],
            }
        hits = match_text(text, mode=mode, version=version)
        return {"status": "ok", "count": len(hits), "matches": hits}
    except Exception as exc:
        return _sop_error(exc)


async def preflight_resources_tool(
    target_dir: str = ".",
    cell_count: int | None = None,
    cores: int = 4,
    double_precision: bool = True,
    extra_models_factor: float = 1.0,
    min_disk_gb: float = 5.0,
) -> dict[str, Any]:
    """L2 Windows Commit memory and disk capacity preflight probe."""
    try:
        report = probe_resources(
            target_dir=target_dir,
            cell_count=cell_count,
            cores=cores,
            double_precision=double_precision,
            extra_models_factor=extra_models_factor,
            min_disk_gb=min_disk_gb,
        )
        return {"status": "ok", "preflight": report.to_dict()}
    except Exception as exc:
        return _sop_error(exc)


async def autopilot_evaluate_tool(
    transcript_path: str | None = None,
    residuals: dict[str, list[float]] | None = None,
    monitors: dict[str, list[float]] | None = None,
    current_urf: dict[str, float] | None = None,
    scheme_order: int = 2,
    segment_iters: int = 100,
    probe_host_commit: bool = True,
) -> dict[str, Any]:
    """L3 solver autopilot guard: parse Fluent transcript, probe commit memory, emit next action plan."""
    try:
        plan = evaluate_transcript_and_plan(
            transcript_path=transcript_path,
            residuals=residuals,
            monitors=monitors,
            current_urf=current_urf,
            scheme_order=scheme_order,
            segment_iters=segment_iters,
            probe_host_commit=probe_host_commit,
        )
        return {"status": "ok", "autopilot": plan}
    except Exception as exc:
        return _sop_error(exc)


async def audit_monitor_out_tool(
    out_path: str,
    window: int = 50,
    max_drift_rel: float = 0.01,
    max_p2p_rel: float | None = None,
    min_iteration: int | None = None,
) -> dict[str, Any]:
    """L3 Fluent .out monitor file relative-drift (< 1%) stability auditor."""
    try:
        res = audit_monitor_file(
            out_path,
            window=window,
            max_drift_rel=max_drift_rel,
            max_p2p_rel=max_p2p_rel,
            min_iteration=min_iteration,
        )
        return {"status": "ok", "monitor_audit": res}
    except Exception as exc:
        return _sop_error(exc)


async def validate_vs_field_tool(
    measured_csv: str,
    cfd_csv: str,
    measured_col: str,
    cfd_col: str | None = None,
    coord_col: str | None = None,
    id_col: str | None = None,
    units: str = "",
    max_mape_pct: float = 10.0,
    warn_mape_pct: float = 20.0,
    max_loa_pct: float | None = None,
    planned_ids: list[str] | None = None,
    planned_weights: dict[str, float] | None = None,
    min_coverage_pct: float | None = None,
    min_area_coverage_pct: float | None = None,
    duplicate_policy: str = "error",
    abs_tol: float | None = None,
    reference_scale: float | None = None,
    preview: bool = False,
    plot_path: str | None = None,
    run_dir: str | None = None,
) -> dict[str, Any]:
    """L4a measured-vs-CFD validation with Bland-Altman LOA and separate evidence confidence."""
    try:
        res = validate_field_vs_cfd(
            measured_csv=measured_csv,
            cfd_csv=cfd_csv,
            measured_col=measured_col,
            cfd_col=cfd_col,
            coord_col=coord_col,
            id_col=id_col,
            units=units,
            max_mape_pct=max_mape_pct,
            warn_mape_pct=warn_mape_pct,
            max_loa_pct=max_loa_pct,
            planned_ids=planned_ids,
            planned_weights=planned_weights,
            min_coverage_pct=min_coverage_pct,
            min_area_coverage_pct=min_area_coverage_pct,
            duplicate_policy=duplicate_policy,
            abs_tol=abs_tol,
            reference_scale=reference_scale,
            preview=preview,
            plot_path=plot_path,
            isolate_plot_process=True,
            run_dir=run_dir,
        )
        return _l4a_success(res, "validation")
    except Exception as exc:
        return _sop_error(exc)


async def audit_yplus_distribution_tool(
    csv_path: str | None = None,
    yplus_col: str = "yplus",
    area_col: str | None = None,
    coord_cols: list[str] | None = None,
    yplus_values: list[float] | None = None,
    face_areas: list[float] | None = None,
    coordinates: list[list[float]] | None = None,
    wall_treatment: str = "wall_function",
    zone_name: str = "all_walls",
    run_dir: str | None = None,
) -> dict[str, Any]:
    """L4a area-weighted wall y+ band distribution auditor ([0,1], (1,30), [30,300], >300)."""
    try:
        if csv_path:
            res = audit_yplus_csv(
                csv_path,
                yplus_col=yplus_col,
                area_col=area_col,
                coord_cols=coord_cols,
                wall_treatment=wall_treatment,
                zone_name=zone_name,
                run_dir=run_dir,
            )
        elif yplus_values is not None:
            res = audit_yplus_arrays(
                yplus_values,
                face_areas=face_areas,
                coordinates=coordinates,
                wall_treatment=wall_treatment,
                zone_name=zone_name,
                run_dir=run_dir,
            )
        else:
            return _invalid_arguments("Provide either csv_path or yplus_values")
        return _l4a_success(res, "yplus_audit")
    except Exception as exc:
        return _sop_error(exc)


async def compute_gci_sensitivity_tool(
    mode: str = "gci",
    n_fine: float | None = None,
    n_medium: float | None = None,
    n_coarse: float | None = None,
    phi_fine: float | None = None,
    phi_medium: float | None = None,
    phi_coarse: float | None = None,
    dim: int = 3,
    max_gci_fine_pct: float = 2.0,
    baseline_value: float | None = None,
    perturbations: list[dict[str, Any]] | None = None,
    flip_threshold_pct: float = 5.0,
    run_dir: str | None = None,
) -> dict[str, Any]:
    """L4a ASME/Celik (2008) 3-grid GCI calculator (mode='gci') or OAT sensitivity ranker (mode='sensitivity')."""
    try:
        if mode == "gci":
            if any(v is None for v in (n_fine, n_medium, n_coarse, phi_fine, phi_medium, phi_coarse)):
                return _invalid_arguments(
                    "GCI mode requires n_fine, n_medium, n_coarse, phi_fine, phi_medium, phi_coarse"
                )
            res = compute_gci(
                n_fine=float(n_fine),
                n_medium=float(n_medium),
                n_coarse=float(n_coarse),
                phi_fine=float(phi_fine),
                phi_medium=float(phi_medium),
                phi_coarse=float(phi_coarse),
                dim=dim,
                max_gci_fine_pct=max_gci_fine_pct,
                run_dir=run_dir,
            )
            return _l4a_success(res, "gci")
        if mode == "sensitivity":
            if baseline_value is None or not perturbations:
                return _invalid_arguments(
                    "sensitivity mode requires baseline_value and non-empty perturbations"
                )
            res = rank_sensitivity(
                baseline_value=float(baseline_value),
                perturbations=perturbations,
                flip_threshold_pct=flip_threshold_pct,
                run_dir=run_dir,
            )
            return _l4a_success(res, "sensitivity")
        return _invalid_arguments(
            f"Unknown mode {mode!r}; expected 'gci' or 'sensitivity'"
        )
    except Exception as exc:
        return _sop_error(exc)


async def audit_figure_vision_tool(
    image_path: str | None = None,
    recipe: dict[str, Any] | None = None,
    render_receipt: dict[str, Any] | None = None,
    audit_report: dict[str, Any] | None = None,
    min_width_px: int = 800,
    min_dpi: float = 150.0,
) -> dict[str, Any]:
    """L4b adversarial vision critic for rendered PNGs, recipes, and receipts."""
    try:
        res = critique_figure(
            recipe=recipe,
            render_receipt=render_receipt,
            audit_report=audit_report,
            image_path=image_path,
            min_width_px=min_width_px,
            min_dpi=min_dpi,
        )
        return {"status": "ok", "vision_critic": res}
    except Exception as exc:
        return _sop_error(exc)
