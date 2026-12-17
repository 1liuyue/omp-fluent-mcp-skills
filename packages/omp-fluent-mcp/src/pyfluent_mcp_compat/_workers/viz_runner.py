"""Standalone child-process runner for offline PyVista case-figure rendering.

Executed either directly via ``python viz_runner.py`` (reading JSON params on
stdin and printing ``@@OMP_MCP_RESULT@@<json>``) or imported by ``adapter_viz``
and unit tests for shared range resolution and figure QC metrics.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import math
import struct
import sys
import traceback
from pathlib import Path
from typing import Any

try:
    from ._protocol import MARKER, run_worker_main
except ImportError:
    from _protocol import MARKER, run_worker_main

# Ensure parent package is importable when executed directly as a child script.
_PKG_SRC = str(Path(__file__).resolve().parents[2])
if _PKG_SRC not in sys.path:
    sys.path.insert(0, _PKG_SRC)

from pyfluent_mcp_compat._units import canonical_unit  # noqa: E402


def _unit_key(scene: dict[str, Any]) -> str:
    return canonical_unit(scene.get("units")) or ""


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_manifest_ranges(manifest: dict[str, Any]) -> dict[str, Any]:
    """Resolve null / 'shared' / explicit [min, max] ranges in a worker manifest.

    Mirrors ``.omp/skills/fluent-sim-flow/scripts/viz.py::resolve_ranges`` so MCP
    and CLI share identical cross-scene colour-scale semantics.
    """
    entries = manifest.get("scenes") or []
    groups: dict[tuple[str, str], list[float]] = {}
    unit_groups: dict[tuple[str, str], set[str]] = {}
    for entry in entries:
        scene = entry.get("scene") or {}
        kind = scene.get("kind")
        if kind not in {"contour", "vector"}:
            continue
        requested = scene.get("range")
        if isinstance(requested, list) and len(requested) == 2:
            entry["range"] = [float(requested[0]), float(requested[1])]
            entry["range_source"] = "explicit"
            continue
        surfaces = entry.get("surfaces") or []
        minima = [
            float(rec["min"])
            for rec in surfaces
            if "min" in rec and rec["min"] is not None and math.isfinite(float(rec["min"]))
        ]
        maxima = [
            float(rec["max"])
            for rec in surfaces
            if "max" in rec and rec["max"] is not None and math.isfinite(float(rec["max"]))
        ]
        if not minima or not maxima:
            continue
        if requested == "shared":
            field = str(scene.get("field") or "")
            key = (str(kind), field)
            unit_groups.setdefault(key, set()).add(_unit_key(scene))
            if len(unit_groups[key]) > 1:
                raise ValueError(
                    f"scene {scene.get('name')!r}: incompatible/mixed units for shared field "
                    f"{field!r}: {sorted(unit_groups[key])}"
                )
            groups.setdefault(key, []).extend([min(minima), max(maxima)])
            entry["range_source"] = "shared"
        else:
            entry["range"] = [min(minima), max(maxima)]
            entry["range_source"] = "own"
    for entry in entries:
        if entry.get("range_source") != "shared":
            continue
        scene = entry.get("scene") or {}
        values = groups.get((str(scene.get("kind")), str(scene.get("field") or ""))) or []
        if not values:
            raise ValueError(f"scene {scene.get('name')!r}: no finite values to share")
        entry["range"] = [float(min(values)), float(max(values))]
    return manifest


def png_size(path: Path) -> tuple[int, int] | None:
    data = path.read_bytes()
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def qc_for_figure(entry: dict[str, Any], figure: dict[str, Any], base_dir: Path) -> dict[str, Any]:
    """Forward the worker's measured field record, plus host-side export/DPI checks.

    Field statistics have one producer: the project worker that writes
    render-receipt.json. Re-reading the npz here would create a second, subtly
    different measurement, so this layer only maps the received ``distribution``
    into qc_metrics and measures the PNG, which is an export artifact rather
    than a field claim. A receipt without the new record is UNTESTED, never zero.
    """
    del base_dir  # kept in the signature for callers that still pass it
    scene = entry.get("scene") or {}
    display_range = figure.get("range") or entry.get("range") or scene.get("range")
    qc: dict[str, Any] = {
        "range_source": entry.get("range_source"),
        "data_range": None,
        "display_range": display_range,
        "finite_count": None,
        "non_finite_count": None,
        "quantiles": None,
        "near_low_fraction": None,
        "near_high_fraction": None,
        "clipped_below_fraction": None,
        "clipped_above_fraction": None,
        "association": None,
        "sampling_weight": None,
        "endpoint_definition": None,
        "min_location": None,
        "max_location": None,
        "mesh_geometry": figure.get("mesh_geometry"),
        "shading_mode": figure.get("shading_mode"),
        "projection": figure.get("projection"),
        "anti_aliasing": figure.get("anti_aliasing"),
        "ssao": figure.get("ssao"),
        "edl": figure.get("edl"),
        "welded_duplicate_vertices": figure.get("welded_duplicate_vertices"),
        "outline_loops": figure.get("outline_loops"),
        "sampling_method": None,
        "sampled_count": None,
        "in_plane": None,
        "distribution_status": "UNTESTED",
        "receipt_proves_export_only": True,
    }
    dist = figure.get("distribution")
    if isinstance(dist, dict):
        for key in (
            "finite_count",
            "non_finite_count",
            "data_range",
            "quantiles",
            "near_low_fraction",
            "near_high_fraction",
            "clipped_below_fraction",
            "clipped_above_fraction",
            "association",
            "sampling_weight",
            "endpoint_definition",
            "min_location",
            "max_location",
            "constant_field",
            "sampling_method",
            "sampled_count",
            "in_plane",
        ):
            qc[key] = dist.get(key)
        qc["distribution_status"] = (
            "TESTED" if isinstance(dist.get("finite_count"), int) else "UNTESTED"
        )
    qc_warnings: list[str] = []
    if figure.get("shading_mode") == "flat-cell" and not scene.get("diagnostic_facets"):
        qc_warnings.append("flat_cell_shading_check_if_diagnostic")
    if (figure.get("welded_duplicate_vertices") or 0) > 0:
        qc_warnings.append("welded_seam_vertices_inspect_visually")
    if (figure.get("outline_loops") or 0) > 1:
        qc_warnings.append("multiple_outline_loops_verify_topology")
    qc["qc_warnings"] = qc_warnings
    print_inches = scene.get("print_inches")
    if print_inches:
        png = next(
            (Path(f) for f in (figure.get("files") or []) if str(f).lower().endswith(".png")),
            None,
        )
        if png is not None and png.is_file():
            dims = png_size(png)
            if dims is not None:
                width, height = dims
                floor = float(scene.get("dpi_floor", 600.0))
                dpi_x = round(width / float(print_inches), 2)
                qc["effective_dpi_x"] = dpi_x
                dpi_ok = dpi_x >= floor - 0.01
                if scene.get("print_height_inches"):
                    dpi_y = round(height / float(scene["print_height_inches"]), 2)
                    qc["effective_dpi_y"] = dpi_y
                    dpi_ok = dpi_ok and (dpi_y >= floor - 0.01)
                qc["dpi_floor"] = floor
                qc["dpi_ok"] = dpi_ok
    return qc


def run_viz_job(params: dict[str, Any]) -> dict[str, Any]:
    worker = Path(params["worker"])
    out = Path(params["out_dir"])
    spec = importlib.util.spec_from_file_location("fluent_viz_worker", worker)
    if spec is None or spec.loader is None:
        return {
            "error": {
                "code": "script_failed",
                "message": f"cannot load worker module: {worker}",
                "error_class": "configuration",
                "recovery": {"kind": "fix_arguments"},
            }
        }
    module = importlib.util.module_from_spec(spec)
    sys.modules["fluent_viz_worker"] = module
    spec.loader.exec_module(module)

    logs: dict[str, Any] = {}
    scene_hash = sha256_file(params["scene"])
    manifest_path = Path(params["manifest"]) if params.get("manifest") else (out / "manifest.json")

    if params.get("rerender_only"):
        logs["extract_rc"] = None
        logs["rerender_only"] = True
    else:
        with contextlib.redirect_stdout(io.StringIO()):
            logs["extract_rc"] = module.main(
                [
                    "extract",
                    "--case",
                    params["case"],
                    "--data",
                    params["data"],
                    "--scene",
                    params["scene"],
                    "--out",
                    str(out),
                ]
            )
        if logs["extract_rc"]:
            return {
                "error": {
                    "code": "script_failed",
                    "message": "the figure worker exited non-zero during extract",
                    "logs": logs,
                    "error_class": "internal",
                    "recovery": {"kind": "retry", "retryable": True},
                }
            }
        manifest_obj = json.loads(manifest_path.read_text(encoding="utf-8"))
        resolve_manifest_ranges(manifest_obj)
        # omp-portable-adapter: worker-only render manifest, not run evidence.
        manifest_path.write_text(json.dumps(manifest_obj, indent=2), encoding="utf-8")

    with contextlib.redirect_stdout(io.StringIO()):
        logs["render_rc"] = module.main(
            [
                "render",
                "--manifest",
                str(manifest_path),
                "--out",
                str(out),
                "--formats",
                params["formats"],
            ]
        )
    if logs["render_rc"]:
        return {
            "error": {
                "code": "script_failed",
                "message": "the figure worker exited non-zero during render",
                "logs": logs,
                "error_class": "internal",
                "recovery": {"kind": "retry", "retryable": True},
            }
        }

    receipt = json.loads((out / "render-receipt.json").read_text(encoding="utf-8"))
    manifest_obj = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_scene = {
        str((entry.get("scene") or {}).get("name")): entry
        for entry in (manifest_obj.get("scenes") or [])
    }
    output: dict[str, Any] = {}
    for figure in receipt.get("receipts", []):
        entry = by_scene.get(str(figure.get("scene")))
        if entry is not None:
            figure["qc_metrics"] = qc_for_figure(entry, figure, manifest_path.parent)
        figure["receipt_proves_export_only"] = True
        for raw in figure.get("files", []):
            p = Path(raw)
            output[str(p)] = {
                "bytes": p.stat().st_size,
                "mtime_ns": p.stat().st_mtime_ns,
                "sha256": sha256_file(p),
            }

    result: dict[str, Any] = {
        "ok": True,
        "manifest": str(manifest_path),
        "receipt": receipt,
        "logs": logs,
        "scene_sha256": scene_hash,
        "output_files": output,
        "rerender_only": bool(params.get("rerender_only")),
    }
    if params.get("case"):
        result["case_sha256"] = sha256_file(params["case"])
    if params.get("data"):
        result["data_sha256"] = sha256_file(params["data"])
    return result


def main() -> int:
    return run_worker_main(
        run_viz_job,
        error_code="script_failed",
        error_class="internal",
        recovery_kind="retry",
    )


if __name__ == "__main__":
    raise SystemExit(main())
