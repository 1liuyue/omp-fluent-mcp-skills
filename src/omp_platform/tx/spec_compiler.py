"""Host-frozen physical specification compiler and post-solve reconciler."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from omp_platform.spec_identity import canonical_digest, control_digest
from omp_platform.store.run_store import RunStore, sha256_file
from omp_platform.utils import utc_now_iso as _utc_now
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

from .case_spec_ir import (
    CaseSpecIR,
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
    if mesh_derivation and "mesh" in mesh_derivation:
        if raw_spec.get("schema_version") != 4 or not raw_spec.get("mesh_intent", {}).get("recipe"):
            raise ValueError("mesh derivation requires a frozen graph recipe")
        recipe = mesh_derivation["mesh"]
        mesh = raw_spec["mesh_intent"]
        mesh["recipe"] = recipe
        mesh["backend"] = {"fluent-watertight-polyhexcore": "fluent-watertight",
                           "gmsh-hxt-bl-poly": "gmsh", "external-mesh-import": "external-import"}[recipe["method"]]
    if study_point:
        from ..studies.study import apply_point
        study_point = deepcopy(study_point)
        if mesh_derivation or hashlib.sha256(source).hexdigest() != study_point['baseline']:
            raise ValueError('study_baseline_changed')
        raw_spec = apply_point(raw_spec, study_point)
    if "schema_version" in raw_spec:
        from ..ir import CaseGraphSpec, compile_case_graph
        model = CaseGraphSpec.model_validate(raw_spec)
        ref = model.source.model_dump(exclude_none=True)
        if not input_manifest_sha256:
            raise ValueError("CaseGraph requires a registered project input")
        manifest = (src.parent / "inputs" / "input_manifest.json").read_bytes()
        if hashlib.sha256(manifest).hexdigest() != input_manifest_sha256:
            raise ValueError("input manifest changed before freeze")
        records = json.loads(manifest)["entries"]
        from ..security import resolve_confined_path
        paths = {}
        for prefix in (("", "data_") if ref["kind"] == "case_data" else ("",)):
            entries = [e for e in records if e["rel_path"] == ref[prefix + "rel_path"]]
            if (len(entries) != 1 or entries[0]['sha256'] != ref[prefix + 'sha256']
                    or type(entries[0].get('size_bytes')) is not int or entries[0]['size_bytes'] <= 0):
                raise SourceBindingError(f"source.{prefix}rel_path must match exactly one nonempty registered input and its SHA-256")
            path = resolve_confined_path(src.parent / ref[prefix + "rel_path"], [src.parent / "inputs"], must_exist=True)
            if path.stat().st_size != entries[0]["size_bytes"] or sha256_file(path) != ref[prefix + "sha256"]:
                raise SourceBindingError("source changed before freeze")
            paths[prefix] = path
        if ref["kind"] == "mesh" and ref["rel_path"].lower().endswith(".msh.h5"):
            from ..meshing.h5_audit import check_coordinate_metadata
            check_coordinate_metadata(paths[""], ref["coord_unit"])
        # A suffix alone does not establish a CFF container. Legacy inputs
        # include ASCII mesh bytes under HDF names. Never suppress errors
        # once HDF storage is identified, or when expansion needs inventory.
        zones = connectivity = None
        cff = False
        if ref["rel_path"].lower().endswith((".msh.h5", ".cas.h5")):
            import h5py
            cff = h5py.is_hdf5(paths[""])
        if model.boundary_defaults or cff:
            from ..discover.cff_introspect import introspect_cff
            facts = introspect_cff(paths[""], declared_unit=ref["coord_unit"], data_path=paths.get("data_"))
            if facts.sha256 != ref["sha256"] or facts.data_sha256 != ref.get("data_sha256"):
                raise SourceBindingError("source changed during discovery")
            zones, connectivity = facts.zones, facts.connectivity
        graph = compile_case_graph(raw_spec, discovered_zones=zones, connectivity=connectivity)
        graph["source_spec"] = raw_spec
        if study_point:
            graph["spec"]["study_point"] = study_point
    else:
        # M0 control envelopes carry no simulation or solver input.
        if raw_spec.keys() & {"source", "topology", "physics", "solution", "mesh", "materials", "regions",
                              "boundaries", "execution", "interfaces", "sources", "metrics", "udf"}:
            raise ValueError("CaseGraph IR requires schema_version = 4")
        CaseSpecIR.from_raw(raw_spec)
        effective = raw_spec
        graph = dict(scope="controls", spec=effective, physical_sha256=control_digest(effective))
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
        **graph,
        "input_manifest_sha256": input_manifest_sha256,
        "spec_sha256": spec_hash,
    }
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
    if isinstance(spec, dict) and spec.get("schema_version") == 4:
        from .ir_types import TolerancesSpec
        acceptance = spec["acceptance"]
        relative = acceptance["relative_tolerances"]
        limits = TolerancesSpec(mass_balance_rel_tol=relative.get("mass"),
                                energy_balance_rel_tol=relative.get("energy"),
                                energy_balance_abs_tol_w=acceptance["conservation_tolerances"].get("energy"))
        is_thermal = spec["physics"]["thermal"]["enabled"]
        is_turbulent = spec["physics"]["turbulence"] != "laminar"
    else:
        spec_ir = CaseSpecIR.from_raw(spec)
        is_thermal = spec_ir.regime.energy
        is_turbulent = spec_ir.regime.turbulent
        limits = spec_ir.tolerances

    matrix: list[dict[str, Any]] = []

    # All configured limits apply independently. A missing relative basis is not a zero error.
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
    yplus_max_tol = limits.yplus_max
    yplus_min_tol = limits.yplus_min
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
