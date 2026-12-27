"""Three-grid preflight for frozen, single-region hybrid SST networks."""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..meshing.h5_audit import evaluate_mesh_quality
from ..meshing.network_exterior import audit_network_exterior
from ..physics.scales import compute_gci
from ..project.manager import verify_live_project
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.case_spec_ir import is_finite_number
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .internal_reference import committed


def _check_native(check, mesh_sha256):
    profile = "internal-steady-rans"
    gate = evaluate_mesh_quality(check["metrics"], profile=profile)
    area = check["native_check"].get("minimum_face_area")
    if (check["mesh_sha256"] != mesh_sha256 or check["dimension"] != 3 or check["profile"] != profile
            or check["status"] != "ok" or not is_finite_number(area) or area <= 0
            or check["native_check"]["minimum_volume"] != check["metrics"]["min_cell_volume"]
            or check["gate"] != gate or check["overall_verdict"] != gate["overall_verdict"]
            or gate["overall_verdict"] != MECHANICAL_MAX_VERDICT.value):
        raise ValueError("unqualified_native_grid")


def frozen_sst_mesh(run, native):
    run = Path(run).resolve(strict=True)
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    if store.has_unresolved_transactions():
        raise ValueError("unresolved_grid_transaction")
    spec = anchor["spec"]
    src = spec["source"]
    if ((src["kind"], src["dimension"], src["coord_unit"]) != ("mesh", 3, "m")
            or src.get("scale_factor") not in (1, None) or spec["physics"]["turbulence"] != "sst-k-omega"):
        raise ValueError("requires_3d_si_sst_mesh")
    project = run.parent.parent
    manifest = json.loads((project/"inputs/input_manifest.json").read_bytes(), object_pairs_hook=_unique_fields)
    hashes = {row["rel_path"]: row["sha256"] for row in manifest["entries"]}
    rel = "inputs/reference/discretization.json"
    record = committed(resolve_confined_path(project/rel, [project], must_exist=True), hashes[rel])
    grid = record["grid"]
    mesh = resolve_confined_path(project/src["rel_path"], [project], must_exist=True)
    if (record["mesh_sha256"] != src["sha256"] or hashes[src["rel_path"]] != src["sha256"]
            or sha256_file(mesh) != src["sha256"] or grid["cell_count"] != src["cell_count"]
            or ("geometry" in grid and not any(digest == grid["geometry"]["step_sha256"] == sha256_file(
                resolve_confined_path(project/key, [project], must_exist=True)) for key, digest in hashes.items()
                       if key.startswith("inputs/geometry/")))):
        raise ValueError("unbound_mesh_or_geometry")
    digest = sha256_file(native)
    check = committed(native, digest)
    _check_native(check, src["sha256"])
    settings = {k:v for k,v in spec.items() if k not in ("resource_limits", "source", "figures")}
    return run, anchor, mesh, grid, digest, check, settings


def _network_level(run, native):
    run, anchor, mesh, grid, digest, check, settings = frozen_sst_mesh(run, native)
    src = anchor["spec"]["source"]
    geometry = grid["geometry"]
    cfg = grid["config"]
    offsets = grid["layer_offsets_m"]
    if (len(offsets) != cfg["layers"] or cfg["first_height_m"] != grid["first_height_m"]
            or not all(math.isclose(offset, cfg["first_height_m"] * (cfg["growth"]**i-1)/(cfg["growth"]-1))
                       for i, offset in enumerate(offsets, 1))
            or grid["rim_counts"] != dict.fromkeys(geometry["ports"], cfg["rim_segments"])):
        raise ValueError("inconsistent_prism_or_rim_record")
    exterior = audit_network_exterior(mesh, grid)
    return (settings, geometry), dict(
        run_id=run.name, mesh_sha256=src["sha256"], native_sha256=digest,
        snapshot_sha256=anchor["snapshot_file_sha256"], quality=check["metrics"],
        cells=grid["cell_count"], tets=grid["tets"], prisms=grid["prisms"],
        layers=len(offsets), first_height_m=offsets[0], total_depth_m=offsets[-1],
        rim_segments=cfg["rim_segments"], surface_size_m=cfg["max_size_m"],
        volume_relative_error=abs(exterior["volume_m3"]/geometry["volume_m3"]-1),
        h_m=(exterior["volume_m3"]/grid["cell_count"])**(1/3), **exterior)


def network_grid_study(runs, native):
    """Order is explicit. A qualified grid family alone cannot certify any flow quantity."""
    if len(runs) != 3 or len(native) != 3:
        raise ValueError("expected_three_network_grids_and_receipts")
    levels = [_network_level(run, Path(path)) for run, path in zip(runs, native, strict=True)]
    return _study(levels)


def _study(levels):
    if any(identity != levels[0][0] for identity, _ in levels):
        raise ValueError("incompatible_network_geometry_or_physics")
    rows = [row for _, row in levels]
    ratios = []
    for a, b in zip(rows, rows[1:]):
        ratio = a["h_m"]/b["h_m"]
        if (not ratio >= 1.3 or not math.isclose(a["total_depth_m"], b["total_depth_m"], rel_tol=1e-8)
                or not all(a[k] < b[k] for k in ("cells", "prisms", "tets", "layers", "rim_segments"))
                or not all(a[k] > b[k] for k in ("first_height_m", "surface_size_m"))
                or not all(v["relative_error"] > b["port_areas"][k]["relative_error"]
                           for k, v in a["port_areas"].items())):
            raise ValueError("insufficient_systematic_refinement")
        ratios.append(ratio)
    volume_gci = compute_gci(*(r["volume_m3"] for r in rows), ratios[1], ratios[0])
    return dict(scope="mesh_preflight_only", levels=rows, ratios=ratios,
                step_sha256=levels[0][0][1]["step_sha256"], cad_volume_m3=levels[0][0][1]["volume_m3"],
                geometry_volume_gci=volume_gci, flow_gci=None, grid_independence=Verdict.UNKNOWN.value,
                reason="requires_matched_flow_solutions_and_wall_evidence")
