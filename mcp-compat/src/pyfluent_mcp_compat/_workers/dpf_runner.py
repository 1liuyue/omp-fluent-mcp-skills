"""Standalone child-process runner for offline DPF probing of paired CFF files."""
from __future__ import annotations

import gc
import json
import os
import platform
import sys
import traceback
from datetime import datetime
from time import perf_counter
from pathlib import Path
from typing import Any

import numpy as np

try:
    from ._protocol import MARKER, pkg_version, run_worker_main
except ImportError:
    from _protocol import MARKER, pkg_version, run_worker_main


class ProbeError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def file_stat(path: str | Path) -> dict[str, Any]:
    st = Path(path).stat()
    return {"path": str(Path(path)), "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}


def as_float(value: Any) -> float:
    return float(np.asarray(value).item())


def labels_of(fields_container: Any, index: int) -> dict[str, Any]:
    return {str(k): v for k, v in dict(fields_container.get_label_space(index)).items()}


def resolve_zone(face_zones: dict[str, str], cell_zones: dict[str, str], needle: str) -> dict[str, Any]:
    needle_l = needle.strip().lower()
    combined = [("face", int(z), str(n)) for z, n in face_zones.items()]
    combined += [("cell", int(z), str(n)) for z, n in cell_zones.items()]
    exact = [entry for entry in combined if entry[2].lower() == needle_l]
    matches = exact or [entry for entry in combined if needle_l in entry[2].lower()]
    if len(matches) != 1:
        raise ProbeError(
            "surface_not_found" if not matches else "surface_ambiguous",
            "expected exactly one zone whose name matches %r; matches=%s" % (needle, matches),
            available_zones=[
                {"kind": kind, "zone_id": zone_id, "name": name}
                for kind, zone_id, name in combined
            ],
        )
    kind, zone_id, name = matches[0]
    return {"kind": kind, "zone_id": zone_id, "name": name}


def zone_name(zid: Any, face_zones: dict[str, str], cell_zones: dict[str, str]) -> str | None:
    if zid is None:
        return None
    key = str(int(zid))
    return face_zones.get(key) or cell_zones.get(key)


def surface_flux(core: Any, streams: Any, zone: dict[str, Any] | None, meshes: Any, time_set: int, requested: str) -> dict[str, Any]:
    """Integrate the DPF reader's own per-face mass flow over one face zone.

    ``result.mass_flow_rate`` returns one value per face of the zone, so the
    zone total is the sum of the returned field. Nothing here goes through
    the PyFluent field-data API: the values come from the DPF reader over the
    same CFF pair.
    """
    if zone is None:
        raise ProbeError(
            "surface_required",
            "quantity='surface-flux' integrates one named face zone; pass surface",
            argument="surface",
        )
    if zone["kind"] != "face":
        raise ProbeError(
            "surface_not_face_zone",
            "surface-flux needs a face zone; %r resolved to a %s zone"
            % (zone["name"], zone["kind"]),
            zone=zone,
        )
    zone_scoping = core.Scoping(ids=[int(zone["zone_id"])], location=core.locations.zone)
    container = core.operators.result.mass_flow_rate(
        streams_container=streams,
        region_scoping=zone_scoping,
        time_scoping=[time_set],
        mesh=meshes,
    ).eval()

    mesh = meshes[0]
    face_ids = [int(value) for value in mesh.faces.scoping.ids]
    areas = core.operators.geo.faces_area(
        mesh=mesh,
        mesh_scoping=core.Scoping(ids=face_ids, location=core.locations.faces),
    ).eval()
    area_column = np.asarray(areas.data, dtype=float).ravel()
    area_finite = area_column[np.isfinite(area_column)]

    rows = []
    total = 0.0
    count = 0
    finite_count = 0
    unit = None
    location = None
    minimum = None
    maximum = None
    for index in range(len(container)):
        field = container[index]
        labels = labels_of(container, index)
        data = np.asarray(field.data, dtype=float).ravel()
        finite = data[np.isfinite(data)]
        if unit is None:
            unit = str(field.unit) if field.unit is not None else ""
        if location is None:
            location = str(field.location)
        count += int(data.size)
        finite_count += int(finite.size)
        if finite.size:
            total += float(finite.sum())
            column_min = float(finite.min())
            column_max = float(finite.max())
            minimum = column_min if minimum is None else min(minimum, column_min)
            maximum = column_max if maximum is None else max(maximum, column_max)
        rows.append(
            {
                "zone_id": labels.get("zone"),
                "time": labels.get("time"),
                "count": int(data.size),
                "finite_count": int(finite.size),
                "sum_kg_s": as_float(finite.sum()) if finite.size else None,
                "min_kg_s": as_float(finite.min()) if finite.size else None,
                "max_kg_s": as_float(finite.max()) if finite.size else None,
            }
        )

    if finite_count == 0:
        raise ProbeError(
            "no_finite_values",
            "result.mass_flow_rate returned no finite face values for zone %r"
            % zone["name"],
            zone=zone,
            labels=[labels_of(container, index) for index in range(len(container))],
        )

    return {
        "quantity": "surface-flux",
        "surface": requested,
        "zone": zone,
        "operator": "result.mass_flow_rate",
        "operator_chain": (
            "result.mass_flow_rate(streams_container, region_scoping=[zone], "
            "time_scoping=[set], mesh=zone mesh) -> one value per face of the zone"
        ),
        "area_operator": "geo.faces_area over the same zone face scoping",
        "reader": (
            "DPF reader over the same CFF pair; no Fluent session and no "
            "field-data API call are involved"
        ),
        "time_set": time_set,
        "units": unit,
        "location": location,
        "face_count": count,
        "finite_count": finite_count,
        "total_kg_s": as_float(total),
        "per_face_min_kg_s": minimum,
        "per_face_max_kg_s": maximum,
        "per_face_mean_kg_s": as_float(total / finite_count),
        "integral_method": (
            "the operator returns one value per face, so the zone total is the "
            "sum of the returned field; no weighting or renormalization is applied"
        ),
        "sign_convention": (
            "values are reported exactly as DPF returns them and are not flipped; "
            "compare with a Fluent report table only after checking that zone's "
            "inflow/outflow display convention"
        ),
        "area_m2": {
            "count": int(area_column.size),
            "finite_count": int(area_finite.size),
            "sum": as_float(area_finite.sum()) if area_finite.size else None,
            "min": as_float(area_finite.min()) if area_finite.size else None,
            "max": as_float(area_finite.max()) if area_finite.size else None,
            "matches_flux_face_count": bool(area_column.size == count),
        },
        "per_zone": rows,
    }


def _probe_field_stats(
    core: Any,
    streams: Any,
    available: list[str],
    face_zones: dict[str, str],
    cell_zones: dict[str, str],
    zone: dict[str, Any] | None,
    operator_kwargs: dict[str, Any],
    requested: str,
    surface_param: str | None,
    requested_phase: int | None = None,
) -> dict[str, Any]:
    normalized = requested.strip().lower().replace("-", "_").replace(" ", "_")
    magnitude = False
    if normalized in available:
        base = normalized
    elif normalized in ("velocity_magnitude", "speed") and "velocity" in available:
        base = "velocity"
        magnitude = True
    else:
        raise ProbeError(
            "field_not_available",
            "field %r is not exposed by this reader" % requested,
            available_fields=available,
        )
    if getattr(core.operators.result, base, None) is None:
        raise ProbeError(
            "field_not_available",
            "no DPF result operator named %r" % base,
            available_fields=available,
        )

    fields_container = getattr(core.operators.result, base)(**operator_kwargs).eval()
    if magnitude:
        fields_container = core.operators.math.norm_fc(
            fields_container=fields_container
        ).eval()

    label_pairs = [
        (index, labels_of(fields_container, index))
        for index in range(len(fields_container))
    ]
    if zone is not None:
        selected = [
            (index, labels)
            for index, labels in label_pairs
            if labels.get("zone") is None
            or int(labels["zone"]) == zone["zone_id"]
        ]
        if not selected:
            raise ProbeError(
                "surface_not_in_field",
                "field %r carries no data for zone %s" % (base, zone),
                field_labels=[labels for _, labels in label_pairs],
            )
    else:
        selected = label_pairs
    if not selected:
        raise ProbeError(
            "field_not_available",
            "field %r produced an empty fields container" % base,
        )

    if requested_phase is not None:
        selected = [
            (idx, lbl)
            for idx, lbl in selected
            if lbl.get("phase") is not None and int(lbl["phase"]) == int(requested_phase)
        ]
        if not selected:
            raise ProbeError(
                "phase_not_found",
                f"requested phase={requested_phase!r} not found in field {base!r}",
            )
    phases = sorted(
        {
            int(labels["phase"])
            for _, labels in selected
            if labels.get("phase") is not None
        }
    )
    if len(phases) > 1:
        raise ProbeError(
            "phase_selection_required",
            "field %r exposes multiple phase labels %s; pass phase=<id> to select one"
            % (base, phases),
            label_spaces=[labels for _, labels in selected],
        )

    count_total = 0
    finite_total = 0
    total = 0.0
    minimum = None
    maximum = None
    unit = None
    location = None
    per_zone = []
    for index, labels in selected:
        field = fields_container[index]
        data = np.asarray(field.data, dtype=float)
        if data.ndim == 1:
            data = data.reshape(-1, 1)
        if data.shape[1] != 1:
            raise ProbeError(
                "vector_field_not_scalar",
                "field %r has %d components; request a scalar field such as "
                "'velocity-magnitude'" % (base, data.shape[1]),
                n_components=int(data.shape[1]),
            )
        column = data[:, 0]
        finite_values = column[np.isfinite(column)]
        unit = unit if unit is not None else (
            str(field.unit) if field.unit is not None else ""
        )
        location = location if location is not None else str(field.location)
        count_total += int(column.size)
        finite_total += int(finite_values.size)
        if finite_values.size:
            total += float(finite_values.sum())
            column_min = float(finite_values.min())
            column_max = float(finite_values.max())
            minimum = column_min if minimum is None else min(minimum, column_min)
            maximum = column_max if maximum is None else max(maximum, column_max)
        per_zone.append(
            {
                "zone_id": labels.get("zone"),
                "zone_name": zone_name(labels.get("zone"), face_zones, cell_zones),
                "phase": labels.get("phase"),
                "labels": labels,
                "location": str(field.location),
                "unit": str(field.unit),
                "count": int(column.size),
                "finite_count": int(finite_values.size),
                "min": as_float(finite_values.min()) if finite_values.size else None,
                "max": as_float(finite_values.max()) if finite_values.size else None,
                "mean": as_float(finite_values.mean()) if finite_values.size else None,
            }
        )

    if finite_total == 0:
        raise ProbeError(
            "no_finite_values",
            "field %r has no finite values in the selected scope" % base,
        )

    return {
        "field": requested,
        "operator": (
            "math.norm_fc(result.%s)" % base if magnitude else "result.%s" % base
        ),
        "surface": surface_param,
        "zone": zone,
        "scope": (
            "surface:%s" % zone["name"] if zone else "all_zones_exposed_by_reader"
        ),
        "location": location,
        "unit": unit,
        "count": count_total,
        "finite_count": finite_total,
        "min": minimum,
        "max": maximum,
        "mean": total / finite_total,
        "statistics_method": (
            "unweighted mean over finite per-entity values; "
            "no area weighting applied"
        ),
        "zones_covered": len(per_zone),
        "zones": per_zone[:32],
        "zones_truncated": len(per_zone) > 32,
    }


def run_dpf_job(params: dict[str, Any]) -> dict[str, Any]:
    """Run an offline DPF InProcessServer probe on paired CFF case/data files."""
    started = perf_counter()
    payload: dict[str, Any] = {
        "tool": "dpf_probe_results",
        "started_utc": datetime.now().astimezone().isoformat(),
        "python": {
            "version": sys.version,
            "executable": sys.executable,
            "platform": platform.platform(),
        },
        "ansys_path": params["ansys_path"],
        "awp_root242_env": os.environ.get("AWP_ROOT242"),
        "params": {
            k: params[k] for k in ("cas", "dat", "surface", "field", "quantity")
        },
        "warnings": [],
        "server": {},
        "result_info": {},
        "mesh_info": {},
        "time": {},
        "sample": {},
        "cleanup": {},
        "inputs_before": {},
        "inputs_after": {},
        "inputs_unchanged": None,
    }
    server = None
    streams = None
    data_sources = None
    face_zones: dict[str, str] = {}
    cell_zones: dict[str, str] = {}
    try:
        from ansys.dpf import core as core

        payload["packages"] = {
            "ansys-dpf-core": pkg_version("ansys-dpf-core"),
            "ansys-dpf-post": pkg_version("ansys-dpf-post"),
            "numpy": pkg_version("numpy"),
        }
        cas = params["cas"]
        dat = params["dat"]
        payload["inputs_before"] = {"cas": file_stat(cas), "dat": file_stat(dat)}

        ansys_path = params["ansys_path"]
        if not Path(ansys_path).is_dir():
            raise ProbeError(
                "environment_not_configured",
                "AWP_ROOT242 does not point at an Ansys installation: %s" % ansys_path,
                environment_variables=["AWP_ROOT242"],
            )

        server = core.start_local_server(
            ansys_path=ansys_path,
            config=core.AvailableServerConfigs.InProcessServer,
        )
        payload["server"] = {
            "type": type(server).__name__,
            "version": str(server.version),
            "mode": "InProcessServer",
            "ansys_path": ansys_path,
            "info": {
                str(k): (v if isinstance(v, (str, int, float, bool)) else str(v))
                for k, v in dict(server.info).items()
            },
        }

        data_sources = core.DataSources()
        data_sources.set_result_file_path(cas, "cas")
        data_sources.add_file_path(dat, "dat")
        streams = core.operators.metadata.streams_provider(data_sources=data_sources)

        result_info = core.operators.metadata.result_info_provider(
            streams_container=streams
        ).eval()
        available = [str(r.name) for r in result_info.available_results]
        payload["result_info"] = {
            "analysis_type": str(result_info.analysis_type),
            "physics_type": str(result_info.physics_type),
            "unit_system_name": str(result_info.unit_system_name),
            "solver_version": str(result_info.solver_version),
            "available_qualifier_labels": [
                str(label) for label in result_info.available_qualifier_labels
            ],
            "available_results": available,
            "result_count": len(available),
        }

        mesh_info = core.operators.metadata.mesh_info_provider(
            streams_container=streams
        ).eval()
        face_zones = {str(k): str(v) for k, v in mesh_info.face_zones.items()}
        cell_zones = {str(k): str(v) for k, v in mesh_info.cell_zones.items()}
        payload["mesh_info"] = {
            "num_nodes": int(mesh_info.get_property("num_nodes")),
            "num_faces": int(mesh_info.get_property("num_faces")),
            "num_cells": int(mesh_info.get_property("num_cells")),
            "face_zones": face_zones,
            "cell_zones": cell_zones,
            "face_zone_count": len(face_zones),
            "cell_zone_count": len(cell_zones),
        }

        time_freq = core.operators.metadata.time_freq_provider(
            streams_container=streams
        ).eval()
        time_values = [as_float(value) for value in time_freq.time_frequencies.data]
        n_sets = int(time_freq.n_sets)
        raw_ts = params.get("time_set")
        if raw_ts is None:
            time_set = 1
        elif int(raw_ts) == -1:
            time_set = max(1, n_sets)
        else:
            time_set = int(raw_ts)
            if time_set < 1 or (n_sets > 0 and time_set > n_sets):
                raise ProbeError(
                    "invalid_time_set",
                    f"requested time_set={time_set} out of range [1, {n_sets}]",
                )
        payload["time"] = {
            "n_sets": n_sets,
            "time_values": time_values,
            "selected_time_set": time_set,
            "selected_time_value": (
                time_values[time_set - 1]
                if time_values and 0 <= time_set - 1 < len(time_values)
                else None
            ),
        }
        if n_sets > 1 and raw_ts is None:
            payload["warnings"].append(
                "multi-set data present (%d sets); defaulting to set 1 (pass time_set=-1 for last set)" % n_sets
            )
        payload["metadata_load_s"] = perf_counter() - started
        if params.get("metadata_only"):
            return payload
        extraction_started = perf_counter()

        zone = None
        meshes = None
        operator_kwargs: dict[str, Any] = {"streams_container": streams, "time_scoping": [time_set]}
        if params.get("surface"):
            zone = resolve_zone(face_zones, cell_zones, str(params["surface"]))
            zone_scoping = core.Scoping(
                ids=[zone["zone_id"]], location=core.locations.zone
            )
            meshes = core.operators.mesh.meshes_provider(
                streams_container=streams,
                region_scoping=zone_scoping,
                time_scoping=[time_set],
            ).eval()
            operator_kwargs["region_scoping"] = zone_scoping
            operator_kwargs["mesh"] = meshes

        if params["quantity"] == "surface-flux":
            payload["flux"] = surface_flux(
                core, streams, zone, meshes, time_set, params["surface"]
            )
        else:
            payload["sample"] = _probe_field_stats(
                core,
                streams,
                available,
                face_zones,
                cell_zones,
                zone,
                operator_kwargs,
                str(params["field"]),
                params.get("surface"),
                params.get("phase"),
            )
        payload["extraction_s"] = perf_counter() - extraction_started
    except ProbeError as exc:
        payload["error"] = {
            "code": exc.code,
            "message": exc.message,
            "error_class": "precondition",
            "recovery": {"kind": "fix_arguments"},
            **exc.details,
        }
    except Exception:  # noqa: BLE001
        payload["error"] = {
            "code": "dpf_error",
            "message": traceback.format_exc().strip().splitlines()[-1],
            "traceback": traceback.format_exc(),
            "error_class": "internal",
            "recovery": {"kind": "retry", "retryable": True},
        }
    finally:
        cleanup: dict[str, Any] = {
            "mode": "InProcessServer",
            "shutdown_called": False,
            "shutdown_error": None,
            "process_exit_releases_dlls": True,
        }
        try:
            streams = None
            data_sources = None
            gc.collect()
            if server is not None:
                try:
                    server.shutdown()
                    cleanup["shutdown_called"] = True
                except Exception:  # noqa: BLE001
                    cleanup["shutdown_error"] = traceback.format_exc()
        finally:
            payload["cleanup"] = {
                "ok": bool(cleanup["shutdown_called"] and not cleanup["shutdown_error"]),
                **cleanup,
            }
        try:
            payload["inputs_after"] = {
                "cas": file_stat(params["cas"]),
                "dat": file_stat(params["dat"]),
            }
            payload["inputs_unchanged"] = all(
                payload["inputs_before"].get(key, {}).get("size")
                == payload["inputs_after"][key]["size"]
                and payload["inputs_before"].get(key, {}).get("mtime_ns")
                == payload["inputs_after"][key]["mtime_ns"]
                for key in ("cas", "dat")
            )
        except Exception:  # noqa: BLE001
            payload["inputs_unchanged"] = None
            payload["inputs_error"] = traceback.format_exc()

        out_dir = params.get("out_dir")
        payload["wrote_files"] = False
        if out_dir:
            try:
                report_path = Path(out_dir) / "dpf_probe_results.json"
                report_path.write_text(
                    json.dumps(payload, indent=2, default=str), encoding="utf-8"
                )
                payload["report_path"] = str(report_path)
                payload["wrote_files"] = True
            except Exception:  # noqa: BLE001
                payload["report_write_error"] = traceback.format_exc()
    return payload


def main() -> int:
    return run_worker_main(
        run_dpf_job,
        error_code="dpf_error",
        error_class="internal",
        recovery_kind="retry",
    )


if __name__ == "__main__":
    raise SystemExit(main())
