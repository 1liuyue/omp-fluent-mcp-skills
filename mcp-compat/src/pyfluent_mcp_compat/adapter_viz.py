"""Figure adapter — offline contours/vectors/meshes via project viz worker."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

from ._adapter_base import (
    VIZ_INTERPRETER_ENV,
    VIZ_WORKER_ENV,
    _child_error,
    _validate_out_dir,
    run_child_module_file,
    viz_worker_path,
)
from ._workers.viz_runner import resolve_manifest_ranges

_VIZ_TIMEOUT = 1800.0

_VIZ_FORMATS = frozenset({"png", "pdf", "svg", "eps", "ps"})

_EXTRACT_IMMUTABLE_KEYS = ("kind", "surfaces", "field", "node_values", "boundary_value")

_VIZ_RUNNER_FILE = Path(__file__).resolve().parent / "_workers" / "viz_runner.py"


def _validate_scene_range(scene: dict[str, Any]) -> str | None:
    """Validate optional scene['range']: None, 'shared', or finite [low, high] with low < high."""
    if "range" not in scene or scene["range"] is None or scene["range"] == "shared":
        return None
    raw = scene["range"]
    if (
        not isinstance(raw, list)
        or len(raw) != 2
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in raw)
    ):
        return f"scene {scene.get('name')!r}: 'range' must be null, \"shared\", or [min, max]"
    low, high = float(raw[0]), float(raw[1])
    if not (math.isfinite(low) and math.isfinite(high)) or low >= high:
        return f"scene {scene.get('name')!r}: 'range' must contain finite numbers with min < max"
    return None


def _validate_scene_options(scene: dict[str, Any]) -> str | None:
    """Validate optional vector, smoothing, outline, and framing scene parameters."""
    name = scene.get("name")
    if "spatial_stride" in scene and scene["spatial_stride"] is not None:
        stride = scene["spatial_stride"]
        if stride != "auto":
            if isinstance(stride, bool) or not isinstance(stride, (int, float)) or not math.isfinite(float(stride)) or float(stride) <= 0.0:
                return f"scene {name!r}: 'spatial_stride' must be 'auto' or a positive finite number"
    if "spatial_bins" in scene and scene["spatial_bins"] is not None:
        bins = scene["spatial_bins"]
        if isinstance(bins, bool) or not isinstance(bins, (int, float)) or not math.isfinite(float(bins)) or float(bins) <= 0.0:
            return f"scene {name!r}: 'spatial_bins' must be a positive finite number"
    for flag in ("smooth", "in_plane", "show_outline", "show_scalar_bar", "ssao", "edl", "transparent_background"):
        if flag in scene and scene[flag] is not None and not isinstance(scene[flag], bool):
            return f"scene {name!r}: {flag!r} must be a boolean"
    if "projection" in scene and scene["projection"] is not None and scene["projection"] not in ("parallel", "perspective"):
        return f"scene {name!r}: 'projection' must be 'parallel' or 'perspective'"
    if "anti_aliasing" in scene and scene["anti_aliasing"] not in (None, False, "ssaa", "fxaa", "msaa"):
        return f"scene {name!r}: 'anti_aliasing' must be 'ssaa', 'fxaa', 'msaa', false, or null"
    if "up" in scene and scene["up"] is not None:
        up = scene["up"]
        if (
            not isinstance(up, (list, tuple))
            or len(up) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in up)
        ):
            return f"scene {name!r}: 'up' must be a 3-element list of finite numbers"
    return None


def _prepare_rerender_manifest(
    manifest_path: Path,
    scenes: list[dict[str, Any]],
    out_path: Path,
) -> tuple[Path | None, dict[str, Any] | None]:
    """Validate and merge render-only scene overrides onto an existing manifest."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"cannot read manifest {manifest_path}: {exc}",
            "argument": "manifest",
        }
    entries = manifest.get("scenes")
    if not isinstance(entries, list) or not entries:
        return None, {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"manifest {manifest_path} contains no scenes",
            "argument": "manifest",
        }
    by_name = {
        str((entry.get("scene") or {}).get("name")): entry
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("scene"), dict)
    }
    base_dir = manifest_path.parent.resolve()
    merged_entries: list[dict[str, Any]] = []
    for override in scenes:
        name = str(override["name"])
        existing = by_name.get(name)
        if existing is None:
            return None, {
                "status": "error",
                "error_code": "rerender_requires_extract",
                "message": f"scene {name!r} is not present in manifest {manifest_path}; re-extract is required",
                "argument": "scene",
            }
        prev_scene = dict(existing.get("scene") or {})
        for key in _EXTRACT_IMMUTABLE_KEYS:
            if key in override and override[key] != prev_scene.get(key):
                return None, {
                    "status": "error",
                    "error_code": "rerender_requires_extract",
                    "message": (
                        f"scene {name!r} changed extraction key {key!r} "
                        f"({prev_scene.get(key)!r} -> {override[key]!r}); re-extract is required"
                    ),
                    "argument": "scene",
                }
        updated_surfaces: list[dict[str, Any]] = []
        for rec in existing.get("surfaces") or []:
            rec_copy = dict(rec)
            npz_raw = rec_copy.get("npz")
            if isinstance(npz_raw, str):
                npz_path = Path(npz_raw)
                if not npz_path.is_absolute():
                    npz_path = (base_dir / npz_path).resolve()
                if not npz_path.is_file():
                    return None, {
                        "status": "error",
                        "error_code": "input_missing",
                        "message": f"extracted array missing for scene {name!r}: {npz_path}",
                        "argument": "manifest",
                    }
                rec_copy["npz"] = str(npz_path)
            updated_surfaces.append(rec_copy)
        new_entry = dict(existing)
        new_entry["scene"] = {**prev_scene, **override}
        new_entry["surfaces"] = updated_surfaces
        new_entry.pop("range", None)
        new_entry.pop("range_source", None)
        merged_entries.append(new_entry)

    updated_manifest = {**manifest, "scenes": merged_entries}
    try:
        resolve_manifest_ranges(updated_manifest)
    except ValueError as exc:
        return None, {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": str(exc),
            "argument": "scene",
        }
    target = out_path / "manifest.json"
    target.write_text(json.dumps(updated_manifest, indent=2), encoding="utf-8")
    return target, None


async def render_case_figure_tool(
    backend: Any,
    *,
    case: str | None = None,
    data: str | None = None,
    scene: dict[str, Any] | list[dict[str, Any]],
    out_dir: str,
    formats: str = "png",
    manifest: str | None = None,
) -> dict[str, Any]:
    """Render offline contours, vectors or meshes from a saved case/data pair or an existing manifest."""
    del backend
    rerender_only = manifest is not None and str(manifest).strip() != ""

    case_path: Path | None = None
    data_path: Path | None = None
    manifest_path: Path | None = None
    if rerender_only:
        manifest_path = Path(str(manifest)).expanduser()
        if not manifest_path.is_file():
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"manifest does not exist: {manifest_path}",
                "argument": "manifest",
            }
    else:
        for raw_val, label in ((case, "case"), (data, "data")):
            if not raw_val or not str(raw_val).strip():
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"{label} is required unless manifest is supplied",
                    "argument": label,
                }
            path = Path(str(raw_val)).expanduser()
            if not path.is_file():
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"{label} does not exist: {path}",
                    "argument": label,
                }
            if label == "case":
                case_path = path
            else:
                data_path = path

    scenes = scene if isinstance(scene, list) else [scene]
    if not scenes or not all(isinstance(item, dict) for item in scenes):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "scene must be an object or a non-empty list of objects",
            "argument": "scene",
        }
    names = [item.get("name") for item in scenes]
    if any(not isinstance(name, str) or not name.strip() for name in names):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "every scene needs a non-empty name",
            "argument": "scene",
        }
    if len(set(names)) != len(names):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "scene names must be unique",
            "argument": "scene",
        }
    for item in scenes:
        range_err = _validate_scene_range(item)
        if range_err is not None:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": range_err,
                "argument": "scene",
            }
        opt_err = _validate_scene_options(item)
        if opt_err is not None:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": opt_err,
                "argument": "scene",
            }

    requested = [item.strip().lower() for item in str(formats).split(",") if item.strip()]
    unknown = [item for item in requested if item not in _VIZ_FORMATS]
    if unknown:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"unsupported formats {unknown}; choose from {sorted(_VIZ_FORMATS)}",
            "argument": "formats",
        }

    out_path, out_error = _validate_out_dir(out_dir)
    if out_error is not None:
        return out_error
    assert out_path is not None

    worker = viz_worker_path()
    if worker is None:
        return {
            "status": "error",
            "error_code": "worker_missing",
            "message": (
                f"figure worker not found; set {VIZ_WORKER_ENV} to "
                "scripts/fluent_viz_worker.py in the project"
            ),
            "argument": "worker",
        }

    scene_path = out_path / "scenes.json"
    try:
        scene_path.write_text(json.dumps(scenes, indent=2), encoding="utf-8")
    except OSError as exc:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"cannot write the scene file: {exc}",
            "argument": "out_dir",
        }

    resolved_manifest: Path | None = None
    if rerender_only:
        assert manifest_path is not None
        resolved_manifest, merge_error = _prepare_rerender_manifest(
            manifest_path.resolve(), scenes, out_path
        )
        if merge_error is not None:
            return merge_error

    params = {
        "worker": str(worker),
        "case": str(case_path.resolve()) if case_path is not None else "",
        "data": str(data_path.resolve()) if data_path is not None else "",
        "scene": str(scene_path),
        "out_dir": str(out_path),
        "formats": ",".join(requested) or "png",
        "rerender_only": rerender_only,
        "manifest": str(resolved_manifest) if resolved_manifest is not None else "",
    }
    payload, error, interpreter = run_child_module_file(
        interpreter_env=VIZ_INTERPRETER_ENV,
        worker_file=_VIZ_RUNNER_FILE,
        params=params,
        timeout=_VIZ_TIMEOUT,
        interpreter_default=sys.executable,
    )
    if error is not None:
        return error
    assert payload is not None
    if payload.get("error"):
        return _child_error(payload, interpreter)

    receipt = payload.get("receipt") or {}
    figures = receipt.get("receipts") or []
    if not figures:
        return {
            "status": "error",
            "error_code": "output_missing",
            "message": "the worker reported success without a figure receipt",
            "interpreter": interpreter,
            "out_dir": str(out_path),
        }
    missing: list[str] = []
    for figure in figures:
        for raw in figure.get("files") or []:
            path = Path(raw)
            if not path.is_file() or path.stat().st_size <= 0:
                missing.append(str(path))
    if missing:
        return {
            "status": "error",
            "error_code": "output_missing",
            "message": "the worker reported figures that are missing or empty",
            "interpreter": interpreter,
            "out_dir": str(out_path),
            "missing": missing,
        }

    vision_critic: dict[str, Any]
    try:
        from .sop_tools import ensure_workspace_on_path
        ensure_workspace_on_path()
        from omp_platform.vision_critic import critique_figure

        all_pngs = [
            str(f)
            for fig in figures
            for f in (fig.get("files") or [])
            if str(f).lower().endswith(".png") and Path(str(f)).is_file()
        ]
        if not all_pngs:
            vision_critic = critique_figure(render_receipt={"receipts": figures})
        elif len(all_pngs) == 1:
            vision_critic = critique_figure(render_receipt={"receipts": figures}, image_path=all_pngs[0])
        else:
            per_image = [critique_figure(image_path=p) for p in all_pngs]
            base = critique_figure(render_receipt={"receipts": figures})
            combined_findings = list(base["findings"]) + [f for r in per_image for f in r["findings"]]
            verdict = "revise" if any(f["severity"] in {"blocker", "major"} for f in combined_findings) else "recommend-evidence-complete"
            vision_critic = {
                **base,
                "verdict": verdict,
                "finding_count": len(combined_findings),
                "findings": combined_findings,
                "audited_pngs": [r["image_stats"] for r in per_image],
            }
    except Exception as exc:
        vision_critic = {
            "tool": "vision_critic",
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
        }

    return {
        "status": "ok",
        "tool": "render_case_figure",
        "provenance": (
            "host-side child process; reads fields through the project worker and "
            "renders with PyVista off-screen. Not a solver-native renderer."
        ),
        "interpreter": interpreter,
        "worker": str(worker),
        "out_dir": str(out_path),
        "manifest": payload.get("manifest"),
        "rerender_only": bool(payload.get("rerender_only", rerender_only)),
        "renderer": receipt.get("renderer"),
        "scene_count": len(figures),
        "figures": figures,
        "vision_critic": vision_critic,
        "worker_logs": payload.get("logs"),
        "scene_sha256": payload.get("scene_sha256"),
        "case_sha256": payload.get("case_sha256"),
        "data_sha256": payload.get("data_sha256"),
        "output_files": payload.get("output_files"),
        "child_returncode": payload.get("_child_returncode"),
    }
