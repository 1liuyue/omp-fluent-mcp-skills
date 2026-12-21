"""Host-frozen physical specification compiler and post-solve reconciler."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omp_platform.store.run_store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

from .case_spec_ir import (
    CaseSpecIR,
    evaluate_precheck,
    is_finite_number,
)

SPEC_SNAPSHOT_SCHEMA_VERSION = "1.0.0"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def freeze_spec_snapshot(project_json_path: str | Path, run_dir: str | Path) -> dict[str, Any]:
    """Read project.json and freeze an immutable snapshot under run_dir/input/spec-snapshot.json."""
    src = Path(project_json_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Spec file not found: {src}")
    raw_spec = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(raw_spec, dict):
        raise ValueError("project.json must contain a JSON object")
    # Validate structural normalization early via CaseSpecIR
    CaseSpecIR.from_raw(raw_spec)

    spec_hash = sha256_file(src)
    snapshot = {
        "schema_version": SPEC_SNAPSHOT_SCHEMA_VERSION,
        "source_name": src.name,
        "spec_sha256": spec_hash,
        "frozen_at_utc": _utc_now(),
        "spec": raw_spec,
    }
    target = Path(run_dir).resolve() / "input" / "spec-snapshot.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    snap_file_hash = sha256_file(target)
    snapshot["snapshot_file_sha256"] = snap_file_hash

    db_path = Path(run_dir).resolve() / ".evidence" / "state.db"
    if db_path.is_file():
        from omp_platform.store.run_store import RunStore

        RunStore(run_dir).anchor_spec_snapshot(
            spec_sha256=spec_hash,
            snapshot_file_sha256=snap_file_hash,
        )
    return snapshot


def check_spec_drift(project_json_path: str | Path, frozen_sha256: str) -> dict[str, Any]:
    """Verify that project.json has not changed since the run snapshot was frozen."""
    src = Path(project_json_path).resolve()
    if not src.is_file():
        return {
            "drifted": True,
            "reason": "spec_missing",
            "expected_sha256": frozen_sha256,
            "actual_sha256": None,
        }
    actual = sha256_file(src)
    if actual != frozen_sha256:
        return {
            "drifted": True,
            "reason": "spec_drift",
            "expected_sha256": frozen_sha256,
            "actual_sha256": actual,
        }
    return {
        "drifted": False,
        "reason": None,
        "expected_sha256": frozen_sha256,
        "actual_sha256": actual,
    }


def precheck_transaction(
    spec: dict[str, Any] | CaseSpecIR,
    patch: dict[str, Any],
    boundary_areas: dict[str, float] | None = None,
    *,
    strict_missing_areas: bool = False,
) -> dict[str, Any]:
    """Pre-check a proposed Fluent patch against frozen physical specifications."""
    spec_ir = CaseSpecIR.from_raw(spec)
    return evaluate_precheck(
        spec_ir,
        patch,
        boundary_areas=boundary_areas,
        strict_missing_areas=strict_missing_areas,
    )


def reconcile_post_solve(
    spec: dict[str, Any] | CaseSpecIR,
    observed_metrics: dict[str, Any],
) -> dict[str, Any]:
    """Reconcile post-solve conservation and wall metrics against frozen spec tolerances."""
    spec_ir = CaseSpecIR.from_raw(spec)
    is_thermal = spec_ir.regime.energy
    is_turbulent = spec_ir.regime.turbulent

    matrix: list[dict[str, Any]] = []

    # 1. Mass conservation
    mass_tol = spec_ir.tolerances.mass_balance_rel_tol
    if mass_tol is not None:
        obs_mass = observed_metrics.get("mass_balance_rel_err")
        if not is_finite_number(obs_mass):
            matrix.append(
                {
                    "metric": "mass_balance_rel_err",
                    "observed": obs_mass,
                    "tolerance": mass_tol,
                    "verdict": Verdict.UNKNOWN.value,
                }
            )
        else:
            ok = abs(float(obs_mass)) <= mass_tol
            matrix.append(
                {
                    "metric": "mass_balance_rel_err",
                    "observed": float(obs_mass),
                    "tolerance": mass_tol,
                    "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                }
            )

    # 2. Energy conservation
    energy_tol = spec_ir.tolerances.energy_balance_rel_tol
    if energy_tol is not None:
        if not is_thermal:
            matrix.append(
                {
                    "metric": "energy_balance_rel_err",
                    "observed": None,
                    "tolerance": energy_tol,
                    "verdict": Verdict.NOT_APPLICABLE.value,
                }
            )
        else:
            obs_energy = observed_metrics.get("energy_balance_rel_err")
            if not is_finite_number(obs_energy):
                matrix.append(
                    {
                        "metric": "energy_balance_rel_err",
                        "observed": obs_energy,
                        "tolerance": energy_tol,
                        "verdict": Verdict.UNKNOWN.value,
                    }
                )
            else:
                ok = abs(float(obs_energy)) <= energy_tol
                matrix.append(
                    {
                        "metric": "energy_balance_rel_err",
                        "observed": float(obs_energy),
                        "tolerance": energy_tol,
                        "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                    }
                )

    # 3. Wall y+ check
    yplus_max_tol = spec_ir.tolerances.yplus_max
    yplus_min_tol = spec_ir.tolerances.yplus_min
    if yplus_max_tol is not None or yplus_min_tol is not None:
        if not is_turbulent:
            matrix.append(
                {
                    "metric": "yplus",
                    "observed": None,
                    "tolerance": {"min": yplus_min_tol, "max": yplus_max_tol},
                    "verdict": Verdict.NOT_APPLICABLE.value,
                }
            )
        else:
            obs_yplus_max = observed_metrics.get("yplus_max")
            obs_yplus_min = observed_metrics.get("yplus_min")
            missing_max = yplus_max_tol is not None and not is_finite_number(obs_yplus_max)
            missing_min = yplus_min_tol is not None and not is_finite_number(obs_yplus_min)
            if missing_max or missing_min:
                matrix.append(
                    {
                        "metric": "yplus",
                        "observed": {"min": obs_yplus_min, "max": obs_yplus_max},
                        "tolerance": {"min": yplus_min_tol, "max": yplus_max_tol},
                        "verdict": Verdict.UNKNOWN.value,
                    }
                )
            else:
                ok = True
                if yplus_max_tol is not None and float(obs_yplus_max) > yplus_max_tol:
                    ok = False
                if yplus_min_tol is not None and float(obs_yplus_min) < yplus_min_tol:
                    ok = False
                matrix.append(
                    {
                        "metric": "yplus",
                        "observed": {"min": obs_yplus_min, "max": obs_yplus_max},
                        "tolerance": {"min": yplus_min_tol, "max": yplus_max_tol},
                        "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                    }
                )

    verdicts = [row["verdict"] for row in matrix]
    if Verdict.FAIL.value in verdicts:
        overall = Verdict.FAIL
    elif Verdict.UNKNOWN.value in verdicts:
        overall = Verdict.UNKNOWN
    elif MECHANICAL_MAX_VERDICT.value in verdicts:
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.NOT_APPLICABLE

    return {
        "overall_verdict": overall.value,
        "matrix": matrix,
    }
