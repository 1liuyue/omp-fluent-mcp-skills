"""Paired local-sizing screen on the exported SI mesh, independent of Gmsh numbering."""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from ..meshing.gmsh_volume import transition_width
from ..meshing.gmsh_regional import _equivolume_ratio
from ..meshing.network_exterior import measure_exterior, read_single_region
from ..meshing.prism_columns import PrismColumns
from ..project.manager import verify_live_project
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx import compute_preview_sha256
from ..tx.spec_compiler import _unique_fields
from ..tx.case_spec_ir import is_finite_number
from ..verdicts import Verdict
from .internal_reference import committed
from .local_geometry import branch_masks, passage
from .network_grid import _check_native


class _Topology(PrismColumns):
    def __init__(self, types):
        super().__init__(types)
        self.triangles = np.zeros((len(types)+1, 4, 3), dtype=np.int64)
        self.interfaces = []
        self.prism_faces = defaultdict(list)
        self.interior = 0

    def face(self, kind, nodes, owner, other):
        super().face(kind, nodes, owner, other)
        if kind == 2:
            self.interior += 1
            if not self.prisms[owner] and not self.prisms[other]:
                self.interfaces.append((owner, other))
        if self.prisms[owner] or self.prisms[other]:
            self.prism_faces[len(nodes)].append(nodes)

    def _add(self, cell, other, nodes):
        super()._add(cell, other, nodes)
        if not self.prisms[cell]:
            slot = self.counts[cell]
            if slot >= 4:
                raise ValueError("extra_tetrahedron_face")
            self.triangles[cell, slot] = nodes
            self.counts[cell] += 1

    def core(self, xyz):
        ids = np.flatnonzero(~self.prisms[1:]) + 1
        faces = self.triangles[ids] - 1
        # Each node must appear three times and each face must omit a different vertex.
        rows = np.sort(faces.reshape(-1, 12), axis=1).reshape(-1, 4, 3)
        vertices = rows[:, :, 0]
        missing = vertices.sum(axis=1)[:, None] - faces.sum(axis=2)
        if (not len(ids) or np.any(faces < 0) or not np.all(rows == vertices[:, :, None])
                or np.any(np.diff(vertices, axis=1) <= 0) or not np.array_equal(np.sort(missing), vertices)
                or np.any(missing[:, :, None] == faces)):
            raise ValueError("incomplete_tetrahedron")
        a, b, c = np.moveaxis(xyz[faces], 2, 0)
        det = np.einsum("ijk,ijk->ij", np.cross(b-a, c-a), xyz[missing]-a)
        if not np.all(np.isfinite(det) & (det > 0)):
            raise ValueError("inverted_tetrahedron_face")
        cells = np.column_stack((faces[:, 0], missing[:, 0]))
        pairs = np.searchsorted(ids, np.asarray(self.interfaces, dtype=int).reshape(-1, 2))
        return cells, pairs


def _fingerprint(points, rings):
    """Canonical coordinates and cyclic connectivity, allowing renumbering and reversal."""
    value = hashlib.sha256()
    for size in (3, 4):
        array = np.array([face for face in rings if len(face) == size], dtype=int)
        if not len(array):
            continue
        coords = points[array-1]
        keys = np.lexsort(coords.transpose(2, 0, 1)[::-1])[:, :1]
        forward = (keys + np.arange(size)) % size
        backward = (keys - np.arange(size)) % size
        # Numbered directions on an interior face can reverse with the owner.
        choices = [np.take_along_axis(coords, order[:, :, None], axis=1).reshape(len(array), -1)
                   for order in (forward, backward)]
        rows = np.stack(choices, axis=1)
        side = np.lexsort(rows.transpose(2, 0, 1)[::-1])[:, 0]
        canonical = rows[np.arange(len(rows)), side]
        value.update(canonical[np.lexsort(canonical.T[::-1])].astype("<f8").tobytes())
    return value.hexdigest()


def _regions(delta, axis, radius, width, far):
    distance = np.linalg.norm(delta, axis=1)
    downstream = delta @ axis > 0
    return dict(ball=distance <= radius, transition=(distance > radius) & (distance <= radius+width),
                outside=distance > radius+width, far=distance >= far, upstream=(distance >= far) & ~downstream,
                downstream=(distance >= far) & downstream)


def _measure(xyz, cells, pairs, ball, axis, width, multiple, branches=None):
    args = axis, ball["radius_m"], width, multiple*ball["radius_m"]
    points = xyz[cells]
    ratios = _equivolume_ratio(points)
    centers = points.mean(axis=1)
    local = _regions(centers-ball["center_m"], *args)
    edges = np.sort(cells[:, list(combinations(range(4), 2))], axis=2)
    unique = np.unique(edges.reshape(-1, 2), axis=0)
    lengths = np.linalg.norm(xyz[unique[:, 1]] - xyz[unique[:, 0]], axis=1)
    edge_centers = xyz[unique].mean(axis=1)
    midpoint = _regions(edge_centers-ball["center_m"], *args)
    if branches:
        local.update(branch_masks(centers, local["far"], branches))
        midpoint.update(branch_masks(edge_centers, midpoint["far"], branches))
    rms_edge = np.sqrt(np.mean(np.sum(np.diff(xyz[edges], axis=2)**2, axis=3), axis=1)).ravel()
    adjacent = pairs[local["transition"][pairs].any(axis=1)]
    if not len(adjacent):
        raise ValueError("missing_transition_neighbours")
    jump = rms_edge[adjacent]
    report = {}
    for key, mask in local.items():
        segment = lengths[midpoint[key]]
        if not len(segment) or not np.any(mask):
            raise ValueError("unsampled_region:" + key)
        report[key] = dict(centroids=int(mask.sum()), edges=len(segment),
                           edge_median_m=float(np.median(segment)), min_volume_ratio=float(ratios[mask].min()))
    return dict(regions=report, minimum_volume_ratio=float(ratios.min()),
                max_transition_neighbour_rms_edge_ratio=float((jump.max(axis=1)/jump.min(axis=1)).max()))


def _partition(rows, expected, cores):
    if rows.keys() != expected.keys():
        raise ValueError("unmatched_zones")
    for name, (kind, count) in expected.items():
        row = rows[name]
        parts = row["partitions"]
        if (row["kind"] != kind or type(row["count"]) is not int or row["count"] != count
                or not isinstance(parts, list) or len(parts) != cores
                or (kind == "fluid" and 0 in parts)
                or any(type(n) is not int or n < 0 for n in parts) or sum(parts) != count):
            raise ValueError("inconsistent_native_partition")


def _mesh(path, params, grid, native, screen, ball, geometry, width):
    cfg = params["recipe"]
    if (type(grid["components"]) is not int or grid["components"] != 1
            or type(grid["pyramids"]) is not int or grid["pyramids"] != 0
            or any(type(grid[k]) is not int or grid[k] <= 0 for k in ("tets", "prisms"))
            or not np.allclose(grid["layer_offsets_m"],
                               np.cumsum(cfg["first_height_m"] * cfg["growth"]**np.arange(cfg["layers"])),
                               rtol=1.e-10, atol=0.) or len(grid["layer_offsets_m"]) != cfg["layers"]):
        raise ValueError("expected_conformal_prism_mesh")
    ports = {}
    for role, faces in params["cad"]["roles"].items():
        if role != cfg["remaining_wall"]:
            if len(faces) != 1:
                raise ValueError("expected_single_opening_per_role")
            ports[params["zones"][role]] = dict(faces[0], kind=params["kinds"][role])
    roles = {name: port["kind"] for name, port in ports.items()}
    types = {"2":grid["tets"], "6":grid["prisms"]}
    total = sum(types.values())
    if total > cfg["max_cells"]:
        raise ValueError("local_grid_over_budget")
    data = dict(grid, cell_count=total, geometry=dict(ports=ports))
    with path.open(encoding="ascii") as stream:
        xyz, groups, topology = read_single_region(stream, data, types, roles, _Topology)
    stacks = topology.measure(xyz, grid["layer_offsets_m"])
    exterior = measure_exterior(xyz, groups, stacks, data)
    cells, pairs = topology.core(xyz)
    stats = _measure(xyz, cells, pairs, ball, geometry.axis, width, screen["far_radius_multiple"],
                     geometry.branches)
    quality = grid.get("core_repair", grid["core_quality"])
    if (quality["target"] != .16 or type(quality["below_target_after"]) is not int
            or quality["below_target_after"] != 0
            or stats["minimum_volume_ratio"] < quality["target"]
            or not math.isclose(stats["minimum_volume_ratio"], quality["min_after"], rel_tol=1.e-9)):
        raise ValueError("unresolved_core_quality")
    metrics = native["metrics"]
    inventory = native["native_check"]["inventory"]
    cores = screen["requested_cores"]
    _partition(inventory["cells"], {params["region"]:("fluid", total)}, cores)
    counts = {name:(dict(roles, walls="wall")[name], len(rows)) for name, rows in groups.items()}
    _partition(inventory["faces"], dict(counts, interior=("interior", topology.interior)), cores)
    if (native["requested_cores"] != cores
            or not np.allclose(inventory["bounds_m"], [xyz.min(axis=0), xyz.max(axis=0)], atol=1.e-10, rtol=1.e-6)
            or not math.isclose(inventory["total_volume_m3"], exterior["volume_m3"], rel_tol=1.e-6)
            or metrics["min_orthogonal_quality"] < screen["minimum_orthogonal_quality"]
            or metrics["max_skewness"] > screen["maximum_skewness"]):
        raise ValueError("native_inventory_or_quality")
    if len(grid["refinements"]):
        nodes = int((np.linalg.norm(xyz-ball["center_m"], axis=1) <= ball["radius_m"]).sum())
        if not nodes or grid["refinements"][0]["nodes"] != nodes:
            raise ValueError("refinement_node_mismatch")
    errors = [v["relative_error"] for v in exterior["port_areas"].values()]
    errors.append(abs(exterior["volume_m3"]/params["cad"]["volume_m3"]-1))
    if not max(errors) <= screen["geometry_tolerance"]:
        raise ValueError("geometry_error_over_budget")
    surface = {key:_fingerprint(xyz, rows) for key, rows in groups.items()}
    prism = {str(k):_fingerprint(xyz, rows) for k, rows in topology.prism_faces.items()}
    return dict(**stats, cell_count=total, exterior=exterior, max_geometry_error=max(errors),
                boundary_sha256=surface, prism_face_sha256=prism, metrics=metrics, requested_cores=cores)


def _source(run, preview, folder, plan_sha256):
    run = Path(run).resolve(strict=True)
    if run.parent.name != "runs" or not (run/".evidence/state.db").is_file():
        raise ValueError("expected_existing_frozen_run")
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    plan = committed(preview, sha256_file(preview))
    record = committed(folder/"generator.json", sha256_file(folder/"generator.json"))
    binding = {k:plan[k] for k in ("layer","run_id","spec_sha256","snapshot_sha256","backend","context",
                                    "patch","expected_readback","compiled_ops","boundary_areas")}
    if (store.has_unresolved_transactions() or plan["run_id"] != run.name or plan["status"] != "preview"
            or record["scope"] != "offline_intermediate_only" or plan["layer"] != "mesh"
            or plan["patch"] != {"build_mesh":True} or len(plan["compiled_ops"]) != 1
            or plan["compiled_ops"][0]["op_type"] != "build_mesh"
            or not compute_preview_sha256(binding) == plan["preview_sha256"] == record["preview_sha256"]
            or not anchor["snapshot_file_sha256"] == plan["snapshot_sha256"] == record["snapshot_sha256"]
            or plan["spec_sha256"] != anchor["spec_sha256"]):
        raise ValueError("unbound_mesh_preview")
    params = plan["compiled_ops"][0]["params"]
    spec = anchor["spec"]
    project = run.parent.parent
    manifest = json.loads((project/"inputs/input_manifest.json").read_bytes(), object_pairs_hook=_unique_fields)
    if not any(item["category"] == "reference" and item["sha256"] == plan_sha256
               for item in manifest["entries"]):
        raise ValueError("plan_not_in_frozen_inputs")
    source = resolve_confined_path(project/spec["source"]["rel_path"], [project/"inputs"], must_exist=True)
    if (spec["source"]["kind"] != "step" or params["recipe"] != spec["mesh"]
            or spec["mesh"]["method"] != "gmsh-hxt-bl-poly" or spec["mesh"]["profile"] != "internal-steady-rans"
            or source != Path(params["source_path"]).resolve(strict=True)
            or not params["sha256"] == spec["source"]["sha256"] == sha256_file(source)):
        raise ValueError("unbound_step_or_recipe")
    return params, record, {k:v for k,v in spec.items() if k != "mesh"}


def _compare(base, local, screen):
    if (base["boundary_sha256"] != local["boundary_sha256"]
            or base["prism_face_sha256"] != local["prism_face_sha256"]):
        raise ValueError("mixed_boundary_or_prism_change")
    def areas(row):
        ext = row["exterior"]
        return [ext["volume_m3"], *(ext["port_areas"][k]["area_m2"] for k in sorted(ext["port_areas"]))]
    paired = max(abs(b/a-1) for a,b in zip(areas(base), areas(local), strict=True))
    a, b = base["regions"], local["regions"]
    branches = [k for k in a if k.startswith("branch:")]
    if a.keys() != b.keys() or bool(branches) != ("min_edges_per_branch" in screen):
        raise ValueError("unmatched_regional_samples")
    if branches:
        for regions in (a, b):
            for sample in ("edges", "centroids"):
                counts = [regions[k][sample] for k in branches]
                if (min(counts) < screen["min_" + sample + "_per_branch"]
                        or sum(counts) != regions["far"][sample]):
                    raise ValueError("insufficient_branch_samples")
    if any(not is_finite_number(v["edge_median_m"]) or v["edge_median_m"] <= 0
           for regions in (a, b) for v in regions.values()):
        raise ValueError("invalid_regional_measurement")
    changes = {k:abs(b[k]["edge_median_m"]/a[k]["edge_median_m"]-1)
               for k in ("far","upstream","downstream",*branches)}
    ratio = a["ball"]["edge_median_m"]/b["ball"]["edge_median_m"]
    density = b["ball"]["centroids"]/a["ball"]["centroids"]
    if not (paired <= screen["paired_geometry_tolerance"] and ratio >= screen["min_ball_edge_ratio"]
            and density > screen["centroid_count_ratio_greater_than"] and max(changes.values()) <= screen["max_far_change"]):
        raise ValueError("insufficient_or_nonlocal_refinement")
    return dict(max_paired_geometry_change=paired, ball_edge_ratio=ratio,
                ball_centroid_count_ratio=density, far_median_changes=changes)


def assess_pair(inputs, plan_path, plan_sha256):
    """Check a round passage or branched plenum against a pinned local sizing plan."""
    plan = committed(plan_path, plan_sha256)
    screen = plan["screen"]
    required = {"min_ball_edge_ratio","centroid_count_ratio_greater_than","far_radius_multiple",
                "max_far_change","geometry_tolerance","paired_geometry_tolerance","minimum_orthogonal_quality",
                "maximum_skewness","requested_cores"}
    if plan["geometry"]["kind"] == "round_plenum":
        samples = {"min_edges_per_branch","min_centroids_per_branch"}
        if any(type(screen.get(key)) is not int for key in samples):
            raise ValueError("branch_sample_limits_required")
        required.update(samples)
    if (screen.keys() != required or not all(k in plan["controls"] for k in (
            "min_size_m","max_size_m","first_height_m","layers","growth","max_cells","tolerance"))):
        raise ValueError("missing_regression_controls")
    if (not all(is_finite_number(v) and v > 0 for v in screen.values())
            or type(screen["requested_cores"]) is not int or screen["far_radius_multiple"] <= 1.5
            or screen["min_ball_edge_ratio"] <= 1 or screen["centroid_count_ratio_greater_than"] < 1
            or screen["max_far_change"] >= 1 or plan["solver"] is not False or plan["experiment"] is not False
            or len(plan["local"]) != 1 or plan["role"] != "regression"):
        raise ValueError("invalid_regression_plan")
    ball = plan["local"][0]
    width = transition_width(ball, plan["controls"]["max_size_m"])
    geometry = passage(plan, width)
    results, controls = [], []
    for (run, preview, folder), balls in zip(inputs, [[], [ball]], strict=True):
        params, record, settings = _source(run, preview, folder, plan_sha256)
        cfg = params["recipe"]
        geometry.verify(params)
        if cfg["refinements"] != balls or any(cfg[k] != v for k,v in plan["controls"].items()):
            raise ValueError("regression_control_mismatch")
        grid = record["generator"]
        if (len(grid["refinements"]) != len(balls) or balls and
                (grid["refinements"][0]["transition_m"] != width
                 or any(grid["refinements"][0][k] != v for k,v in ball.items()))):
            raise ValueError("refinement_record_mismatch")
        controls.append((dict(params, recipe=dict(cfg, refinements=[])), settings,
                         grid["version"], grid["cap_sizes_m"]))
        mesh = folder/"hybrid.msh"
        digest = sha256_file(mesh)
        receipt = sha256_file(folder/"native.json")
        native = committed(folder/"native.json", receipt)
        _check_native(native, digest)
        row = _mesh(mesh, params, grid, native, screen, ball, geometry, width)
        if not sha256_file(mesh) == digest == record["mesh_sha256"]:
            raise ValueError("mesh_digest_mismatch")
        if sha256_file(folder/"native.json") != receipt:
            raise ValueError("native_receipt_changed")
        if geometry.branches or "msh2_sha256" in record:
            if record.get("msh2_sha256") != sha256_file(folder/"hybrid.msh2"):
                raise ValueError("msh2_digest_mismatch")
            row["msh2_sha256"] = record["msh2_sha256"]
        results.append(dict(row, mesh_sha256=digest, native_sha256=receipt,
                            snapshot_sha256=record["snapshot_sha256"], preview_sha256=record["preview_sha256"],
                            generator=grid))
    if controls[0] != controls[1]:
        raise ValueError("unmatched_frozen_controls")
    comparison = _compare(*results, screen)
    return dict(status="compared", scope="local_sizing_regression", physical_verdict=Verdict.UNKNOWN.value,
                plan_sha256=plan_sha256, step_sha256=params["sha256"], baseline=results[0],
                refined=results[1], comparison=comparison)
