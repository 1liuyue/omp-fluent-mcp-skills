"""Evidence for two serial, independently owned SP0 mesh sessions."""
from decimal import Decimal
import math
import re
import time
import uuid

from ..geometry.domain_io import decode, require, write
from ..security import resolve_confined_path
from ..store import sha256_file
from ..store._external import process_index
from ..store._lineage import resolve_task
from ..verdicts import Verdict
from .domain_handoff import MESH, PROFILE, verify_source


def relative(a, b):
    require(all(type(v) in (int, float) and 0 < v < math.inf for v in (a, b)), "invalid_native_measure")
    return abs(a-b)/max(a, b)


def validate_volume(volume, quality, transcript):
    minimum = volume["minimum"]
    error = relative(minimum, quality["metrics"]["min_cell_volume"])
    relative(minimum, volume["maximum"])
    require(volume["source"] == "fields.field_data.scalar_fields.range"
            and volume["field"] == "cell-volume" and volume["node_value"] is False
            and volume["coord_unit"] == "m" and volume["volume_unit"] == "m3"
            and volume["precision"] == "double" and volume["coverage"] == "all_fluid_cells"
            and type(volume["cell_count"]) is int and 0 < volume["cell_count"] == quality["cell_count"] and minimum <= volume["maximum"]
            and type(quality["non_positive_cell_count"]) is int and quality["non_positive_cell_count"] == 0
            and error <= 1e-6, "native_volume_mismatch")
    values = re.findall(r"^\s*minimum volume\s*\(m\^?3\):\s*(\S+)", transcript, re.M | re.I)
    require(len(values) == 1, "missing_volume_display")
    display = Decimal(values[0])
    require(display.is_finite() and display > 0 and
            abs(Decimal.from_float(minimum)-display) <= Decimal(5).scaleb(display.as_tuple().exponent-1),
            "native_volume_rounding")
    return error


def check_exit(row, run_id, attempt_id, closure, operation):
    fact = row["external"]
    proof = closure["exit_proof"]
    require(row["run_id"] == run_id and row["attempt_id"] == attempt_id and attempt_id
            and row["operation"] == operation and row["state"] == "settled"
            and row["outcome"] == ("completed" if operation == "mesh" else "ok")
            and fact["state"] == "exited" and fact["proof"] == "observed_tree_gone"
            and not fact.get("incomplete") and fact["acknowledged"] is True
            and fact["launch_id"] == closure["launch_id"] and fact["launch_id"]
            and closure["exited"] is True and closure["exit_acknowledged"] is True
            and closure["process_state"] == "exited" and closure["exit_requested"] is True
            and process_index(fact["processes"]) and process_index(proof["processes"])
            and all(fact[key] == proof[key] for key in ("host", "boot", "processes")),
            "unconfirmed_session_exit")
    return fact


def exit_record(store, tx_id, attempt_id, closure, operation):
    root, binding = resolve_task(store)
    row = root._external_attempts(binding)[attempt_id]
    require(row["member_id"] == binding["member_id"] and row["task_id"] == binding["task_id"] and tx_id,
            "foreign_attempt")
    fact = check_exit(row, store.run_dir.name, attempt_id, closure, operation)
    require(row["snapshot_sha256"] == store.verify_spec_snapshot_integrity()["snapshot_file_sha256"]
            and row["cores"] == 1, "foreign_attempt")
    return dict(run_id=store.run_dir.name, tx_id=tx_id, attempt_id=attempt_id, external=fact, residual=0,
                start=row["start_clock"], finish=row["finish_clock"])


def measure_fields(data, inventory, minimum, maximum):
    """Confirm scalar range against the full double-precision cell array, in SI."""
    import numpy as np
    name, = inventory["cells"]
    cell = inventory["cells"][name]
    require(0 < cell["count"] <= 200000, "invalid_cell_count")
    values = data.get_data(variable_name="SV_VOLUME", zone_names=[name])[name]
    require(values.dtype == np.float64 and values.shape == (cell["count"],)
            and relative(float(values.min()), minimum) <= 1e-6
            and relative(float(values.max()), maximum) <= 1e-6, "volume_coverage")
    cell.update(minimum=float(values.min()), maximum=float(values.max()), volume_m3=float(values.sum()))
    names = [n for n, z in inventory["faces"].items() if z["kind"] != "interior"]
    require(sum(z["count"] for z in inventory["faces"].values()) <= 4*cell["count"], "invalid_face_count")
    areas = data.get_data(variable_name="SV_AREA", zone_names=names)
    centers = data.get_data(variable_name="SV_CENTROID", zone_names=names)
    for name in names:
        zone = inventory["faces"][name]
        vectors = areas[name].reshape(-1, 3)
        size = np.linalg.norm(vectors, axis=1)
        require(vectors.dtype == np.float64 and len(size) == zone["count"] and np.all(size > 0)
                and np.isfinite(size).all(), "invalid_native_area")
        points = centers[name].reshape(-1, 3)
        require(points.shape == vectors.shape and points.dtype == np.float64 and np.isfinite(points).all(),
                "invalid_native_centroids")
        zone.update(area_m2=float(size.sum()), mean_normal=(vectors.sum(0)/size.sum()).tolist(),
                    centroid_m=np.average(points, 0, size).tolist())


def independent(first, cold):
    a, b = first["finish"], cold["start"]
    require(all(a[k] == b[k] for k in ("host", "boot", "source")) and 0 < a["ns"] <= b["ns"]
            and first["run_id"] == cold["run_id"] and first["tx_id"] == cold["tx_id"]
            and first["attempt_id"] != cold["attempt_id"]
            and first["external"]["launch_id"] != cold["external"]["launch_id"]
            and not (process_index(first["external"]["processes"]).items()
                     & process_index(cold["external"]["processes"]).items()), "cold_session_not_independent")


def validate_native(record, quality, folder, readback):
    import numpy as np
    from .binding import _verify_native_observations
    from .h5_audit import evaluate_mesh_quality
    metrics = record["native_quality"]
    volume = record["native_volume"]
    gate = evaluate_mesh_quality(dict(metrics, min_cell_volume=volume["minimum"]), profile=PROFILE)
    require(gate["overall_verdict"] == Verdict.EVIDENCE_COMPLETE.value, "native_quality_failed")
    _verify_native_observations(folder, record, dict(quality, metrics=dict(
        metrics, min_cell_volume=quality["cff_diagnostics"]["min_cell_volume"])))
    error = validate_volume(volume, quality, (folder/"native-check.trn").read_text("ascii", errors="replace"))
    inv = record["inventory"]
    name, = record["topology"]["cell_zones"]
    cell, = inv["cells"].values()
    require(name in inv["cells"] and cell["kind"] == "fluid" and cell["count"] == readback["cell_count"]
            and relative(cell["minimum"], volume["minimum"]) <= 1e-6
            and relative(cell["maximum"], volume["maximum"]) <= 1e-6
            and relative(cell["volume_m3"], quality["volume_m3"]) <= 1e-6
            and relative(inv["total_volume_m3"], quality["volume_m3"]) <= 1e-6
            and np.allclose(inv["bounds_m"], quality["bbox_m"], rtol=1e-6, atol=1e-12),
            "native_inventory_mismatch")
    faces = inv["faces"]
    require(set(faces) == set(quality["zones"]) | {"interior"}
            and sum(z["count"] for z in faces.values()) == readback["face_count"]
            and faces["interior"]["kind"] == "interior", "native_face_inventory")
    tolerance = max(1e-9, 1e-7*math.dist(*quality["bbox_m"]))
    for name, expected in quality["zones"].items():
        original = readback["boundaries"][name]
        zone = faces[name]
        require(zone["kind"] == readback["zones"][name]["type"] and zone["count"] == expected["faces"]
                and relative(zone["area_m2"], expected["area_m2"]) <= 1e-6
                and relative(zone["area_m2"], original["area_m2"]) <= 1e-6
                and math.dist(zone["centroid_m"], original["centroid_m"]) <= tolerance
                and math.dist(zone["centroid_m"], expected["centroid_m"]) <= tolerance
                and math.dist(zone["mean_normal"], expected["mean_normal"]) <= 1e-6, "native_boundary:"+name)
        if "outward_normal" in original:
            require(np.dot(original["outward_normal"], zone["mean_normal"]) >= 1-1e-6,
                    "native_port_normal:"+name)
    return error


def compare_sessions(first, cold):
    require(cold["initialized"] is False and type(cold["iterations"]) is int and cold["iterations"] == 0
            and all(first[k] == cold[k] for k in ("host", "mesh_sha256", "topology")), "cold_binding_mismatch")
    a, b = first["native_quality"], cold["native_quality"]
    delta = {k: abs(a[k]-b[k]) for k in ("min_orthogonal_quality", "max_skewness")}
    delta["aspect_relative"] = relative(a["max_aspect_ratio"], b["max_aspect_ratio"])
    for key in ("minimum", "maximum"):
        delta[key+"_relative"] = relative(first["native_volume"][key], cold["native_volume"][key])
    x, y = first["inventory"], cold["inventory"]
    name, = x["cells"]
    delta["volume_relative"] = relative(x["cells"][name]["volume_m3"], y["cells"][name]["volume_m3"])
    delta["display_volume_relative"] = relative(x["total_volume_m3"], y["total_volume_m3"])
    delta["area_relative"] = max(relative(x["faces"][n]["area_m2"], y["faces"][n]["area_m2"])
                                 for n in first["boundary_areas"])
    require(all(v <= 1e-6 for v in delta.values()), "cold_measurement_drift")
    return delta


def inspect_import(store, profile):
    from .binding import verified_mesh_receipt
    from .native_correspondence import correspondence
    anchor = store.verify_spec_snapshot_integrity()
    p, selection, readback = verify_source(store, anchor)
    path, first = verified_mesh_receipt(store, anchor["spec"])
    require(profile["reason"] == "profile_lock_consistent"
            and all(profile[k] == v for k, v in first["host"].items()), "profile_drift")
    require(first["exit"] == exit_record(store, first["tx_id"], first["attempt_id"], first["closure"], "mesh"),
            "import_exit_changed")
    require(not store.has_unresolved_transactions() and not (store.get_recovery_state() or {}).get("halted"),
            "unresolved_or_halted")
    error = validate_native(first, first["quality"], path.parent, readback)
    spatial = correspondence(p.path(MESH), path, selection, readback, first["quality"])
    p.unchanged()
    return path, first, readback, dict(spatial=spatial, import_volume_relative=error)


_FILES = ("native-check.trn", "native-quality.trn", "ranges.json", "native-volume.json", "cold.json")


def reopen(store, path, first, reopen_mesh_only):
    from ..jobs.supervision import run_native_check, resource_limits, check_budget
    folder = resolve_confined_path(store.run_dir/"setup"/"cold"/uuid.uuid4().hex, [store.run_dir])
    anchor = store.verify_spec_snapshot_integrity()
    limits = resource_limits(anchor["spec"])
    previous = store.native_check_usage(task=True)["wall_seconds"]
    started = time.monotonic()

    grant = store.get_active_grant()
    require(grant and store.allows_write(("mesh", "qualify")), "mesh_access_locked")

    def guard():
        store.verify_execution_interval(grant["grant_id"], ("mesh", "qualify"))
        check_budget(store.run_dir, limits, previous + time.monotonic()-started)
        require(not store.has_unresolved_transactions(), "unresolved_transaction")

    def invoke(remaining):
        guard()
        folder.mkdir(parents=True, exist_ok=False)
        return reopen_mesh_only(path, first, folder, guard, remaining)

    guard()
    cold = run_native_check("reopen-check", 1, invoke, store=store)
    require(cold["status"] == "ok" and not cold.get("cleanup_error"), cold.get("reason", "cold_exit_unconfirmed"))
    guard()
    cold["exit"] = exit_record(store, first["tx_id"], cold["resource_usage"]["attempt_id"],
                               cold["closure"], "reopen-check")
    independent(first["exit"], cold["exit"])
    write(folder/"native-volume.json", cold["native_volume"])
    write(folder/"cold.json", cold)
    files = {}
    for name in _FILES:
        files[name] = store.register_artifact(path=folder/name, role="cold_mesh_evidence",
                                              producer="domain-mesh-qualify")["sha256"]
    guard()
    store.set_kv("domain_cold", dict(directory=folder.relative_to(store.run_dir).as_posix(), files=files))


def verify_cold(store, first, readback):
    evidence = store.get_kv("domain_cold")
    require(evidence, "cold_evidence_missing")
    folder = resolve_confined_path(store.run_dir/evidence["directory"], [store.run_dir], must_exist=True)
    require(folder.parent == store.run_dir/"setup/cold", "invalid_cold_folder")
    artifacts = {a["rel_path"]: a for a in store.list_artifacts()}
    for name in _FILES:
        path = resolve_confined_path(folder/name, [folder], must_exist=True)
        row = artifacts[path.relative_to(store.run_dir).as_posix()]
        require(row["role"] == "cold_mesh_evidence" and row["producer"] == "domain-mesh-qualify"
                and not row.get("pruned") and row["sha256"] == sha256_file(path) == evidence["files"][name],
                "cold_evidence_changed:"+name)
    cold = decode((folder/"cold.json").read_bytes())
    require(cold["native_volume"] == decode((folder/"native-volume.json").read_bytes())
            and cold["exit"] == exit_record(store, first["tx_id"], cold["resource_usage"]["attempt_id"],
                                            cold["closure"], "reopen-check"), "cold_receipt_mismatch")
    independent(first["exit"], cold["exit"])
    error = validate_native(cold, first["quality"], folder, readback)
    return dict(cold_volume_relative=error, differences=compare_sessions(first, cold),
                cold_attempt_id=cold["exit"]["attempt_id"])


def review(store, handoff, profile):
    require(handoff["verdict"] == Verdict.EVIDENCE_COMPLETE.value, "mesh_audit_failed")
    path, first, readback, summary = inspect_import(store, profile)
    summary.update(verify_cold(store, first, readback))
    require(first["tx_id"] == handoff["tx_id"] and first["mesh_sha256"] == handoff["mesh_sha256"]
            == sha256_file(path), "changed_mesh")
    return dict(mesh_qualified=True, solver_ready=False, physical_verdict=Verdict.UNKNOWN.value, **summary)
