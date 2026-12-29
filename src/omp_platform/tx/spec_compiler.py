"""Host-frozen physical specification compiler and post-solve reconciler."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from omp_platform.spec_identity import normalized_identity
from omp_platform.store.run_store import RunStore, sha256_file
from omp_platform.utils import utc_now_iso as _utc_now
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

from .simulation_spec import normalize_project
from .case_spec_ir import (
    CaseSpecIR,
    UnsupportedRoute,
    check_execution_route,
    regional_execution_issue,
    evaluate_precheck,
    is_finite_number,
    scan_non_finite,
)

SPEC_SNAPSHOT_SCHEMA_VERSION = "1.0.0"


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError(f'duplicate project field: {key}')
        fields[key] = value
    return fields


def prepare_spec_snapshot(
    project_json_path: str | Path, *, input_manifest_sha256: str | None = None,
    mesh_derivation: dict | None = None,
    study_point: dict | None = None,
) -> dict[str, Any]:
    """Validate and bind the project without writing a run or issuing a receipt."""
    src = Path(project_json_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Spec file not found: {src}")
    source = src.read_bytes()
    raw_spec = json.loads(source.decode("utf-8"), object_pairs_hook=_unique_fields)
    if not isinstance(raw_spec, dict) or not raw_spec:
        raise ValueError("project.json must contain a non-empty JSON object")
    if mesh_derivation:
        mesh_derivation = deepcopy(mesh_derivation)
        if scan_non_finite(mesh_derivation):
            raise ValueError('mesh_derivation contains non-finite values')
    if mesh_derivation and 'route_source' in mesh_derivation:
        origin = mesh_derivation['route_source']
        if (origin['spec_sha256'] != hashlib.sha256(source).hexdigest()
                or origin['input_manifest_sha256'] != input_manifest_sha256
                or origin['step_sha256'] != raw_spec['source']['sha256']):
            raise ValueError("route_source_changed_before_freeze")
    is_v3_provenance_derivation = (
        raw_spec.get('schema_version') == 3
        and isinstance(mesh_derivation, dict)
        and 'mesh' not in mesh_derivation
    )
    if raw_spec.get('schema_version') == 3 and (
        study_point
        or (mesh_derivation and not is_v3_provenance_derivation)
        or ('mesh' in raw_spec and (raw_spec.get('source') or {}).get('kind') != 'cad')
        or ('solution' in raw_spec and raw_spec.get('execution') != 'regional_solve')
    ):
        raise UnsupportedRoute([regional_execution_issue()])
    if mesh_derivation and 'mesh' in mesh_derivation:
        raw_spec = dict(raw_spec,mesh=mesh_derivation['mesh'])
    if study_point:
        from ..studies.study import apply_point
        study_point = deepcopy(study_point)
        if mesh_derivation or hashlib.sha256(source).hexdigest() != study_point['baseline']:
            raise ValueError('study_baseline_changed')
        raw_spec = apply_point(raw_spec, study_point)
    if 'udf' in raw_spec and raw_spec.get('schema_version') != 3:
        raise ValueError('udf requires schema_version 3')
    effective, physical = normalize_project(raw_spec)
    if study_point:
        effective['study_point'] = study_point
    spec_ir = CaseSpecIR.from_raw(effective)
    if effective.get('schema_version') == 3 and effective.get('execution'):
        from .regional_setup import setup_issues
        issues = setup_issues(effective)
        if issues:
            raise UnsupportedRoute(issues)
    if effective.get("schema_version") == 2:
        check_execution_route(spec_ir, solve=effective.get('solution') is not None, generated_mesh='mesh' in effective)
    if effective.get('schema_version') in (2, 3):
        if not input_manifest_sha256:
            raise ValueError(f"schema_version {effective['schema_version']} requires a registered project input")
        manifest = (src.parent / "inputs" / "input_manifest.json").read_bytes()
        if hashlib.sha256(manifest).hexdigest() != input_manifest_sha256:
            raise ValueError("input manifest changed before freeze")
        ref = effective["source"]
        records = json.loads(manifest)["entries"]
        if 'udf' in effective:
            from .udf import verify_source
            cfg = effective['udf']
            registered = [r for r in records if r['rel_path'] == cfg['rel_path']]
            if len(registered) != 1 or registered[0]['category'] != 'udf' or registered[0]['sha256'] != cfg['sha256']:
                raise SourceBindingError('udf: require one registered template source matching its SHA-256')
            verify_source(src.parent, effective, check_tools=True)
        for prefix in (("", "data_") if ref["kind"] == "case_data" else ("",)):
            entries = [e for e in records if e["rel_path"] == ref[prefix + "rel_path"]]
            if (len(entries) != 1 or entries[0]['sha256'] != ref[prefix + 'sha256']
                    or type(entries[0].get('size_bytes')) is not int or entries[0]['size_bytes'] <= 0):
                raise SourceBindingError(f"source.{prefix}rel_path must match exactly one nonempty registered input and its SHA-256")
        if ref["kind"] == "mesh" and ref["rel_path"].lower().endswith(".msh.h5"):
            from ..meshing.h5_audit import check_coordinate_metadata
            from ..security import resolve_confined_path
            path = resolve_confined_path(src.parent / ref["rel_path"], [src.parent / "inputs"], must_exist=True)
            check_coordinate_metadata(path, ref["coord_unit"])
    if input_manifest_sha256 is not None:
        if not any(effective.get(key) for key in ("regime", "fluid", "operating_point")):
            raise ValueError("Project requires a physical specification")
        for field in ("density_kg_m3", "viscosity_pa_s", "specific_heat_j_kg_k", "thermal_conductivity_w_m_k"):
            value = effective.get("fluid", {}).get(field)
            if value is not None and (not is_finite_number(value) or value <= 0):
                raise ValueError(f"fluid.{field} must be positive and finite")

    spec_hash = hashlib.sha256(source).hexdigest()
    snapshot = {
        "schema_version": SPEC_SNAPSHOT_SCHEMA_VERSION,
        "source_name": src.name,
        **normalized_identity(effective, physical),
        "input_manifest_sha256": input_manifest_sha256,
        "spec_sha256": spec_hash,
        "spec": effective,
    }
    if raw_spec.get('schema_version') in (2, 3):
        snapshot['source_spec'] = raw_spec
    if mesh_derivation:
        snapshot['mesh_derivation'] = mesh_derivation
    return snapshot


class SourceBindingError(ValueError):
    """A declared source cannot be bound to a unique registered input."""


def freeze_spec_snapshot(
    project_json_path: str | Path, run_dir: str | Path, *, input_manifest_sha256: str | None = None,
    mesh_derivation: dict | None = None,
    study_point: dict | None = None,
) -> dict[str, Any]:
    """Freeze only after all read-only checks have succeeded."""
    snapshot = prepare_spec_snapshot(project_json_path, input_manifest_sha256=input_manifest_sha256,
                                     mesh_derivation=mesh_derivation, study_point=study_point)
    snapshot['frozen_at_utc'] = _utc_now()
    store = RunStore(run_dir)
    if store.db_path.is_file() and (store.get_run_meta(flush_projections=False)["spec_sha256"]
                                    or store.get_kv("spec_snapshot_sha256")):
        raise ValueError("Specification already frozen; create a new run")
    target = store.run_dir / "input" / "spec-snapshot.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(snapshot, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    with target.open("xb") as stream:
        stream.write(content)
    snap_file_hash = hashlib.sha256(content).hexdigest()
    snapshot["snapshot_file_sha256"] = snap_file_hash
    if store.db_path.is_file():
        store.anchor_spec_snapshot(spec_sha256=snapshot['spec_sha256'], snapshot_file_sha256=snap_file_hash)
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
    if spec_ir.schema_version == 3:
        return dict(overall_verdict=Verdict.UNKNOWN.value, reason='regional_spec_only', matrix=[])
    is_thermal = spec_ir.regime.energy
    is_turbulent = spec_ir.regime.turbulent

    matrix: list[dict[str, Any]] = []

    # All configured limits apply independently. A missing relative basis is not a zero error.
    limits = spec_ir.tolerances
    for metric, tolerance, applicable in (
        ('mass_balance_rel_err', limits.mass_balance_rel_tol, True),
        ('energy_balance_rel_err', limits.energy_balance_rel_tol, is_thermal),
        ('energy_balance_abs_err_w', limits.energy_balance_abs_tol_w, is_thermal),
    ):
        if tolerance is None:
            continue
        value = observed_metrics.get(metric) if applicable else None
        if not applicable:
            verdict = Verdict.NOT_APPLICABLE
        elif not is_finite_number(value):
            value = None
            verdict = Verdict.UNKNOWN
        else:
            verdict = MECHANICAL_MAX_VERDICT if abs(value) <= tolerance else Verdict.FAIL
        matrix.append(dict(metric=metric, observed=value, tolerance=tolerance, verdict=verdict.value))

    # Wall y+ check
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
