"""Offline STEP route review bound to frozen geometry and prior L2 mesh transactions."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3

from .features import match_faces
from .step_audit import audit_step_file
from ..meshing.binding import (
    audit_mesh_receipt, bind_step_features, cad_selectors, check_binding, native_quality_readings,
)
from ..meshing.execution import mesh_cores
from ..meshing.routing import GMSH, frozen_step, step_compatibility
from ..project.manager import ProjectError, verify_live_project
from ..security import PathSecurityError, resolve_confined_path
from ..spec_identity import canonical_digest
from ..store import RunStoreError
from ..tx import compute_preview_sha256
from ..tx.case_spec_ir import is_finite_number, scan_non_finite
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


def committed(path: Path, expected_sha256: str):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("reference_commitment_mismatch")
    return json.loads(raw, object_pairs_hook=_unique_fields)


def _reason(error):
    """Never forward a path or user-supplied message from a failed read."""
    if isinstance(error, PathSecurityError):
        return "route_path_not_confined"
    code = error.code if isinstance(error, ProjectError) else str(error).partition(":")[0]
    if code in {
        "project_run_required", "require_resolved_single_fluid_step_run", "mesh_source_changed",
        "input_drift", "spec_drift", "spec_snapshot_tampered", "reference_commitment_mismatch",
        "registered_route_reference_required", "nonfinite_route_reference", "expected_registered_step_body",
        "expected_one_closed_fluid_solid_without_voids", "inconsistent_step_faces", "invalid_step_face",
        "inconsistent_fluid_clearance", "declared_STEP_unit_mismatch", "layer_stack_exceeds_clearance",
        "no_remaining_wall", "nonempty_local_sizing_list_required", "local_size_outside_recipe",
        "refinement_outside_domain_bounds", "expected_single_fluid_step_recipe",
        "distinct_same_project_evidence_run_required", "evidence_recipe_mismatch", "route_evidence_changed",
        "committed_mesh_missing", "one_committed_mesh_required", "mesh_binding_changed", "mesh_topology_mismatch",
        "native_quality_revalidation_required", "native_quality_changed", "native_mesh_quality_failed",
        "native_mesh_check_mismatch", "mesh_topology_corrupt", "cell_budget_exceeded", "unbound_mesh_transaction",
        "controlled_poly_volume_required", "first_layer_not_verified", "gmsh_prism_conversion_unverified",
        "invalid_mesh_readback", "mesh_boundary_mismatch", "gmsh_sizing_unverified",
        "incomplete_mesh_publication",
        "native_quality_mismatch", "invalid_native_quality_ranges", "inconsistent_quality_ranges",
        "missing_native_quality", "mesh_binding_not_registered", "mesh_binding_readback_mismatch",
    }:
        return code
    return "invalid_route_evidence"


def _reference(project, manifest, path):
    target = resolve_confined_path(Path(path).absolute(), [project], must_exist=True)
    records = [r for r in manifest["entries"] if r["rel_path"] == target.relative_to(project).as_posix()]
    if (target.parent != project / "inputs/reference" or len(records) != 1
            or records[0]["category"] != "reference" or not target.is_file()):
        raise ValueError("registered_route_reference_required")
    digest = records[0]["sha256"]
    data = committed(target, digest)
    if scan_non_finite(data):
        raise ValueError("nonfinite_route_reference")
    return data, digest


def _vector(values):
    return isinstance(values, list) and len(values) == 3 and all(map(is_finite_number, values))


def _check_domain(geo):
    source, faces, components = geo["source"], geo["faces"], geo["components"]
    counts = [source["solids"], source["shells"], geo["solid_count"], len(components)]
    if (any(type(n) is not int or n != 1 for n in counts)
            or source["valid"] is not True or source["cavities"] != []
            or geo["valid"] is not True or geo["closed"] is not True or "blocked" in geo
            or type(components[0]["shells"]) is not int or components[0]["shells"] != 1
            or not is_finite_number(geo["volume_m3"]) or geo["volume_m3"] <= 0
            or components[0]["volume_m3"] != geo["volume_m3"]
            or not _vector(geo["extent_m"]) or min(geo["extent_m"]) <= 0):
        raise ValueError("expected_one_closed_fluid_solid_without_voids")
    if (not faces or type(source["faces"]) is not int or source["faces"] != len(faces)
            or len({f["id"] for f in faces}) != len(faces)):
        raise ValueError("inconsistent_step_faces")
    for face in faces:
        low, high = face["bbox_m"]
        if (not re.fullmatch(r"1:[1-9][0-9]*", face["id"])
                or type(face["connected_solid"]) is not int or face["connected_solid"] != 1
                or type(face["planar"]) is not bool or type(face["loops"]) is not int or face["loops"] < 1
                or not is_finite_number(face["area_m2"]) or face["area_m2"] <= 0
                or not all(map(_vector, [low, high, face["centroid_m"]]))
                or any(a > b for a, b in zip(low, high, strict=True))
                or face["planar"] and (not _vector(face["outward_normal"])
                    or not math.isclose(math.hypot(*face["outward_normal"]), 1., abs_tol=1.e-6))):
            raise ValueError("invalid_step_face")
    gaps = [s["distance_m"] for s in geo["separations"] if s["kind"] == "fluid_gap_candidate"]
    if (any(not is_finite_number(g) or g <= 0 for g in gaps)
            or geo["min_planar_gap_m"] != min(gaps, default=None)):
        raise ValueError("inconsistent_fluid_clearance")


def _check_volume(quality, params):
    if (type(quality["components"]) is not int or quality["components"] != 1
            or type(quality["non_positive_cell_count"]) is not int or quality["non_positive_cell_count"] != 0
            or type(quality["cell_count"]) is not int or quality["cell_count"] <= 0
            or not is_finite_number(quality["volume_m3"]) or quality["volume_m3"] <= 0
            or any(type(code) is not int for code in quality["cell_types"])):
        raise ValueError("invalid_mesh_readback")
    for zone in quality["zones"].values():
        if not is_finite_number(zone["area_m2"]) or zone["area_m2"] <= 0 or not _vector(zone["centroid_m"]):
            raise ValueError("mesh_boundary_mismatch")
    check_binding(quality, params)


def _layers(receipt, params):
    """Replay measured first-layer depth. Neither route currently traces post-conversion columns."""
    cfg, quality = params["recipe"], receipt["quality"]
    _check_volume(quality, params)
    if (7 not in quality["cell_types"] or type(receipt["cell_count"]) is not int
            or quality["cell_count"] != receipt["cell_count"]
            or any(not is_finite_number(v) for v in quality["metrics"].values())
            or any(not is_finite_number(receipt["native_check"][k]) for k in ("minimum_volume", "minimum_face_area"))
            or receipt["boundary_areas"] != {k:z["area_m2"] for k,z in quality["zones"].items()}):
        raise ValueError("controlled_poly_volume_required")
    depths = {}
    for role, kind in params["kinds"].items():
        if kind == "wall":
            depth = quality["zones"][params["zones"][role]]["adjacent_depth_median_m"]
            if not is_finite_number(depth) or not .5 <= depth / cfg["first_height_m"] <= 2:
                raise ValueError("first_layer_not_verified:" + role)
            depths[role] = depth
    result = dict(adjacent_depth_median_m=depths, full_prism_coverage=Verdict.UNKNOWN.value)
    if cfg["method"] == GMSH:
        before, grid = receipt["before_conversion"], receipt["generator"]
        _check_volume(before, params)
        offsets = grid["layer_offsets_m"]
        nominal = [cfg["first_height_m"] * cfg["growth"] ** i for i in range(cfg["layers"])]
        counts = [grid[k] for k in ("prisms", "tets", "pyramids")]
        if (any(type(n) is not int or n < 0 for n in counts) or min(counts[:2]) <= 0
                or not {2, 6}.issubset(before["cell_types"]) or sum(counts) != before["cell_count"]
                or before["cell_count"] == receipt["cell_count"]
                or abs(before["volume_m3"] - quality["volume_m3"]) > cfg["tolerance"] * before["volume_m3"]
                or any(abs(zone["area_m2"] - quality["zones"][k]["area_m2"]) > cfg["tolerance"] * zone["area_m2"]
                       for k, zone in before["zones"].items())
                or len(offsets) != len(nominal)
                or any(not is_finite_number(d) or not math.isclose(d, math.fsum(nominal[:i]), rel_tol=1.e-10)
                       for i, d in enumerate(offsets, 1))):
            raise ValueError("gmsh_prism_conversion_unverified")
        for ball, measured in zip(cfg["refinements"], grid["refinements"], strict=True):
            if (type(measured["nodes"]) is not int or measured["nodes"] <= 0
                    or any(measured[k] != v for k, v in ball.items())):
                raise ValueError("gmsh_sizing_unverified")
        result["pre_conversion_prisms"] = grid["prisms"]
    return result


def _review_quality(store, receipt):
    """Replay the registered selection and its original observations before recommending a route."""
    root = store.run_dir
    folder = resolve_confined_path(root / receipt["mesh_rel_path"], [root], must_exist=True).parent
    selected = resolve_confined_path(folder / "selected.json", [root])
    records = [a for a in store.list_artifacts() if a["rel_path"] == selected.relative_to(root).as_posix()]
    if not records or not selected.is_file():
        raise FileNotFoundError("mesh_binding_not_registered")
    if (len(records) != 1 or records[0]["role"] != "mesh_binding" or records[0]["producer"] != "cfd_transaction"
            or records[0]["pruned"] != 0 or records[0]["size_bytes"] != selected.stat().st_size):
        raise ValueError("mesh_binding_not_registered")
    saved = committed(selected, records[0]["sha256"])
    # A raw Python equality check would treat True as an integer count of one.
    if canonical_digest(saved) != canonical_digest(receipt):
        raise ValueError("mesh_binding_readback_mismatch")

    quality = receipt["quality"]
    report = resolve_confined_path(folder / "native-quality.trn", [root]).read_bytes()
    if hashlib.sha256(report).hexdigest() != quality["native_report_sha256"]:
        raise ValueError("native_quality_changed")
    ranges = committed(resolve_confined_path(folder / "ranges.json", [root]), quality["native_ranges_sha256"])
    for key in ("orthogonal-quality", "aspect-ratio", "cell-equiangle-skew"):
        pair = ranges[key]
        low, high = (1., math.inf) if key == "aspect-ratio" else (0., 1.)
        if (not isinstance(pair, list) or len(pair) != 2 or not all(map(is_finite_number, pair))
                or not low <= pair[0] <= pair[1] <= high):
            raise ValueError("invalid_native_quality_ranges")
    text = report.decode("ascii", errors="replace")
    if any(text.count(label) != 1 for label in ("Minimum Orthogonal Quality", "Maximum Aspect Ratio")):
        raise ValueError("missing_native_quality")
    native = native_quality_readings(text, ranges)
    minimum = quality["cff_diagnostics"]["min_cell_volume"]
    if (not is_finite_number(minimum) or minimum <= 0
            or not all(map(is_finite_number, receipt["native_quality"].values()))
            or receipt["native_quality"] != native or quality["metrics"] != dict(native, min_cell_volume=minimum)):
        raise ValueError("native_quality_mismatch")
    return records[0]["sha256"]


def _history(store, anchor, source, cad):
    spec = anchor["spec"]
    audit = audit_mesh_receipt(store, spec)
    if audit["verdict"] != MECHANICAL_MAX_VERDICT.value:
        reason = audit.get("reason", "native_mesh_quality_failed")
        return dict(verdict=audit["verdict"], reason=_reason(reason))
    row, = [tx for tx in store.list_transactions() if tx["tx_id"] == audit["tx_id"]]
    request = json.loads(row["request_json"], object_pairs_hook=_unique_fields)
    receipt = json.loads(row["readback_json"], object_pairs_hook=_unique_fields)
    host = receipt["host"]
    if (not isinstance(host, dict) or host.keys() != {"product_version", "build_id", "pyfluent_version", "profile_sha256"}
            or any(not isinstance(value, str) or value.strip() in ("", "unknown") for value in host.values())
            or not re.fullmatch("[a-f0-9]{64}", host["profile_sha256"])):
        raise ValueError("unbound_mesh_transaction")

    # Replay the stored protocol, not today's compiler or today's machine. Both
    # versions record the same single STEP operation; only v2 binds a session.
    context = dict(host=host)
    if "preview_version" in request["context"]:
        cores = mesh_cores(spec)
        if (not receipt.get("attempt_id") or type(receipt["signature"].get("cores")) is not int
                or receipt["signature"]["cores"] != cores):
            raise ValueError("unbound_mesh_transaction")
        context.update(preview_version=2, inputs_sha256=anchor["input_manifest_sha256"],
                       required_actions=["mesh", "qualify"],
                       session=dict(mode="meshing", dimension=3, cores=cores))
    params = dict(recipe=spec["mesh_intent"]["recipe"], source_path=str(source), sha256=spec["source"]["sha256"], cad=cad,
                  zones={r: b["zone"] for r, b in spec["expanded_boundaries"].items()},
                  kinds={r: b["kind"] for r, b in spec["boundaries"].items()}, region=next(iter(spec["topology"]["regions"].values()))["zone"])
    expected = dict(patch={"build_mesh": True}, compiled_ops=[dict(op_type="build_mesh", order=0, params=params)],
                    boundary_areas={}, expected_readback=dict(input_sha256=params["sha256"]),
                    context=context, backend="pyfluent-" + host["product_version"],
                    snapshot_sha256=anchor["snapshot_file_sha256"])
    preview = dict(request, layer="mesh", run_id=store.run_dir.name, spec_sha256=anchor["spec_sha256"])
    if (canonical_digest(request) != canonical_digest(expected)
            or row["preview_sha256"] != compute_preview_sha256(preview)
            or receipt["signature"]["profile_sha256"] != host["profile_sha256"]
            or receipt["mesh_sha256"] != audit["mesh_sha256"] or scan_non_finite(receipt)):
        raise ValueError("unbound_mesh_transaction")
    binding_sha256 = _review_quality(store, receipt)
    return dict(verdict=audit["verdict"], run_id=store.run_dir.name, tx_id=audit["tx_id"],
                snapshot_sha256=anchor["snapshot_file_sha256"], mesh_sha256=audit["mesh_sha256"],
                mesh_binding_sha256=binding_sha256, profile_sha256=host["profile_sha256"],
                wall_layers=_layers(receipt, params))


def _priority(history):
    if history.get("reason") == "matching_run_required":
        return -1
    return {MECHANICAL_MAX_VERDICT.value: 2, Verdict.UNKNOWN.value: 0}.get(history["verdict"], 1)


def _review(result, run_dir, features, evidence_run, refinements):
    store, anchor, source = frozen_step(run_dir)
    project, spec = store.run_dir.parent.parent, anchor["spec"]
    manifest = committed(project / "inputs/input_manifest.json", anchor["input_manifest_sha256"])
    data, digest = _reference(project, manifest, features)
    result.update(frozen_method=spec["mesh_intent"]["recipe"]["method"], features_sha256=digest,
                  step_sha256=spec["source"]["sha256"], snapshot_sha256=anchor["snapshot_file_sha256"])
    if data["status"] in ("unavailable", "blocked"):
        return dict(result, status="unknown" if data["status"] == "unavailable" else "blocked",
                    reason="unverified_geometry_read")
    audit = audit_step_file(source)
    if (data["domain"] != "body" or data["frame"] != "OCCT_global_SI" or "draft" in data
            or audit["verdict"] != MECHANICAL_MAX_VERDICT.value
            or any(audit[k] != data["audit"][k] for k in ("sha256", "length_unit", "verdict"))
            or audit["sha256"] != result["step_sha256"]):
        raise ValueError("expected_registered_step_body")
    _check_domain(data["geometry"])
    match = match_faces(data["geometry"]["faces"], cad_selectors(spec["mesh_intent"]["recipe"]))
    if (data["status"] != "matched" or match["status"] != "matched"
            or match["bindings"] != data["bindings"] or match["candidates"] != data["candidates"]):
        return dict(result, status="confirmation_required", reason="unconfirmed_frozen_face_selectors",
                    candidates=match["candidates"])
    cad = bind_step_features(data, spec)
    extras = []
    if refinements is not None:
        extras, result["refinements_sha256"] = _reference(project, manifest, refinements)
        if not isinstance(extras, list) or not extras:
            raise ValueError("nonempty_local_sizing_list_required")
    recipe, exclusions, _ = step_compatibility(cad, spec, extras)
    routes = {method: dict(exclusions=issues, history=dict(verdict=Verdict.UNKNOWN.value,
                                                          reason="matching_run_required"))
              for method, issues in exclusions.items()}
    result.update(routes=routes, layer_stack_m=cad["total_thickness_m"], layers=recipe["layers"])
    if all(exclusions.values()):
        return dict(result, status="blocked", reason="no_compatible_mesh_method")

    from ..meshing.routing import with_step_recipe
    runs = [(store, anchor, source)]
    if evidence_run is not None:
        sibling = resolve_confined_path(Path(evidence_run).absolute(), [project / "runs"], must_exist=True)
        if sibling.parent != store.run_dir.parent or sibling == store.run_dir:
            raise ValueError("distinct_same_project_evidence_run_required")
        runs.append(frozen_step(sibling))
    for candidate, frozen, step in runs:
        method = frozen["spec"]["mesh_intent"]["recipe"]["method"]
        if canonical_digest(frozen["spec"]) != canonical_digest(with_step_recipe(spec, dict(recipe, method=method))):
            if candidate is store:
                continue  # Additional sizing controls invalidate the original evidence.
            raise ValueError("evidence_recipe_mismatch")
        if not exclusions[method]:
            try:
                proof = _history(candidate, frozen, step, cad)
            except (KeyError, FileNotFoundError):
                proof = dict(verdict=Verdict.UNKNOWN.value, reason="incomplete_mesh_history")
            except (ValueError, TypeError, ArithmeticError) as exc:
                proof = dict(verdict=Verdict.BLOCKED.value, reason=_reason(exc))
            if _priority(proof) > _priority(routes[method]["history"]):
                routes[method]["history"] = proof
    for candidate, frozen, _ in runs:
        verify_live_project(candidate, frozen)
        check = candidate.verify_spec_snapshot_integrity()
        if (not check["ok"] or check["snapshot_file_sha256"] != frozen["snapshot_file_sha256"]
                or candidate.has_unresolved_transactions()):
            raise ValueError("route_evidence_changed")
    for method in (recipe["method"], *routes):
        if not exclusions[method] and routes[method]["history"]["verdict"] == MECHANICAL_MAX_VERDICT.value:
            return dict(result, status="advisory", recommended=method, recipe=dict(recipe, method=method))
    blocked = any(r["history"]["verdict"] != Verdict.UNKNOWN.value for r in routes.values())
    return dict(result, status="blocked" if blocked else "unknown", reason="no_verified_mesh_route")


def review_mesh_routes(run_dir, features, *, evidence_run=None, refinements=None):
    """Review explicit project evidence. Never probe software, create a Run or activate a grant."""
    result = dict(scope="historical_step_mesh_evidence", recommended=None, mesh_qualified=False,
                  requires_mesh_preview=True, physical_verdict=Verdict.UNKNOWN.value,
                  current_runtime_verdict=Verdict.UNKNOWN.value)
    try:
        return _review(result, run_dir, features, evidence_run, refinements)
    except (OSError, ProjectError, RunStoreError, sqlite3.Error, ValueError, TypeError, LookupError,
            AttributeError, ArithmeticError) as exc:
        return dict(result, status="blocked", reason=_reason(exc))
