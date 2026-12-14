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
from .error_receipt import error_envelope, recovery_directive
from ._workers.viz_runner import resolve_manifest_ranges


def _invalid_arguments(message: str, **details: Any) -> dict[str, Any]:
    return error_envelope(
        error_code="invalid_arguments",
        message=message,
        error_class="precondition",
        recovery=recovery_directive("fix_arguments"),
        **details,
    )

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


def _commit_or_write_viz_json(
    target: Path,
    payload: dict[str, Any],
    *,
    store: Any | None,
    locator: str,
    canonical_id: str,
    kind: str,
    step: str,
    producer: str,
    version: str | None,
) -> None:
    """Commit one viz control file through the Store when it belongs to a run."""
    if store is not None:
        store.commit_artifact(
            locator,
            payload,
            canonical_id=canonical_id,
            kind=kind,
            step=step,
            producer=producer,
            version=version,
            intent="replace-current",
        )
        return
    # omp-portable-adapter: viz control files outside a run are portable inputs,
    # not run evidence, so a plain atomic text write is the correct seam here.
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _prepare_rerender_manifest(
    manifest_path: Path,
    scenes: list[dict[str, Any]],
    out_path: Path,
) -> tuple[Path | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Validate and merge render-only scene overrides onto an existing manifest."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, None, _invalid_arguments(
            f"cannot read manifest {manifest_path}: {exc}", argument="manifest"
        )
    entries = manifest.get("scenes")
    if not isinstance(entries, list) or not entries:
        return None, None, _invalid_arguments(
            f"manifest {manifest_path} contains no scenes", argument="manifest"
        )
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
            return None, None, error_envelope(
                error_code="rerender_requires_extract",
                message=f"scene {name!r} is not present in manifest {manifest_path}; re-extract is required",
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="re-extract the scene before render-only re-rendering",
                ),
                argument="scene",
            )
        prev_scene = dict(existing.get("scene") or {})
        for key in _EXTRACT_IMMUTABLE_KEYS:
            if key in override and override[key] != prev_scene.get(key):
                return None, None, error_envelope(
                    error_code="rerender_requires_extract",
                    message=(
                        f"scene {name!r} changed extraction key {key!r} "
                        f"({prev_scene.get(key)!r} -> {override[key]!r}); re-extract is required"
                    ),
                    error_class="precondition",
                    recovery=recovery_directive(
                        "fix_arguments",
                        hint="re-extract the scene before render-only re-rendering",
                    ),
                    argument="scene",
                )
        updated_surfaces: list[dict[str, Any]] = []
        for rec in existing.get("surfaces") or []:
            rec_copy = dict(rec)
            npz_raw = rec_copy.get("npz")
            if isinstance(npz_raw, str):
                npz_path = Path(npz_raw)
                if not npz_path.is_absolute():
                    npz_path = (base_dir / npz_path).resolve()
                if not npz_path.is_file():
                    return None, None, error_envelope(
                        error_code="input_missing",
                        message=f"extracted array missing for scene {name!r}: {npz_path}",
                        error_class="precondition",
                        recovery=recovery_directive("fix_arguments"),
                        argument="manifest",
                    )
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
        return None, None, _invalid_arguments(str(exc), argument="scene")
    target = out_path / "manifest.json"
    return target, updated_manifest, None


def _stat_fingerprint(path: Path | None) -> dict[str, Any] | None:
    """Sample the two facts that prove a source file was not rewritten."""
    if path is None:
        return None
    try:
        stat = path.stat()
    except (OSError, ValueError):
        return None
    return {
        "path": str(path),
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _manifest_sources(manifest_path: Path) -> list[dict[str, Any]]:
    """Describe the case/data files an extraction manifest was built from.

    The worker records absolute paths, but a relocated manifest may carry
    relative ones; those are resolved against the manifest directory so the
    read-only proof follows the same file the render would have read.
    """
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [
            {
                "role": role,
                "declared": True,
                "path": None,
                "unresolved": f"cannot read manifest sources: {exc}",
            }
            for role in ("case", "data")
        ]
    base = manifest_path.parent
    entries: list[dict[str, Any]] = []
    for role in ("case", "data"):
        record = manifest.get(role)
        if record is None:
            entries.append({"role": role, "declared": False, "path": None})
            continue
        raw = record.get("path") if isinstance(record, dict) else record
        if not isinstance(raw, str) or not raw.strip():
            entries.append(
                {
                    "role": role,
                    "declared": True,
                    "path": None,
                    "unresolved": "manifest records no source path",
                }
            )
            continue
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = base / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, ValueError) as exc:
            entries.append(
                {
                    "role": role,
                    "declared": True,
                    "path": None,
                    "unresolved": f"cannot resolve manifest source path {raw!r}: {exc}",
                }
            )
            continue
        entries.append({"role": role, "declared": True, "path": resolved})
    return entries


def _sample_sources(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fingerprint every declared source before or after the child render."""
    samples: list[dict[str, Any]] = []
    for entry in entries:
        path = entry.get("path")
        fingerprint = _stat_fingerprint(path)
        record: dict[str, Any] = {
            "role": entry["role"],
            "declared": bool(entry.get("declared")),
            "path": str(path) if path is not None else None,
            "fingerprint": fingerprint,
        }
        if fingerprint is None:
            record["unresolved"] = (
                entry.get("unresolved") or "source file is missing or unreadable"
            )
        samples.append(record)
    return samples


def _compare_sources(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compare pre/post samples and report truthful proof status.

    ``unchanged`` is ``True`` only when both samples exist and match; a source
    that was never resolvable stays ``None`` instead of being counted as proof.
    """
    sources: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    for prev, cur in zip(before, after):
        fp_before = prev["fingerprint"]
        fp_after = cur["fingerprint"]
        if fp_before is None and fp_after is None:
            unchanged: bool | None = None
        else:
            unchanged = fp_before == fp_after
        record: dict[str, Any] = {
            "role": prev["role"],
            "declared": prev["declared"],
            "path": prev["path"],
            "before": fp_before,
            "after": fp_after,
            "unchanged": unchanged,
        }
        if unchanged is None:
            record["unresolved"] = (
                prev.get("unresolved")
                or cur.get("unresolved")
                or "source file is missing or unreadable"
            )
        if unchanged is False:
            changed.append(record)
        sources.append(record)
    declared = [item for item in sources if item["declared"]]
    unresolved = [item for item in declared if item["unchanged"] is None]
    complete = len(declared) == len(sources)
    if changed:
        status = "mutated"
    elif not declared:
        status = "not_supplied"
    elif unresolved or not complete:
        status = "unverified"
    else:
        status = "verified"
    proof: dict[str, Any] = {
        "status": status,
        "source_flowfield_untouched": (
            True if status == "verified" else (False if status == "mutated" else None)
        ),
        "sampled": "st_size+st_mtime_ns",
        "complete": complete,
        "declared_count": len(declared),
        "verified_count": len([item for item in declared if item["unchanged"] is True]),
        "sources": sources,
    }
    return proof, changed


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
            return _invalid_arguments(
                f"manifest does not exist: {manifest_path}", argument="manifest"
            )
    else:
        for raw_val, label in ((case, "case"), (data, "data")):
            if not raw_val or not str(raw_val).strip():
                return _invalid_arguments(
                    f"{label} is required unless manifest is supplied",
                    argument=label,
                )
            path = Path(str(raw_val)).expanduser()
            if not path.is_file():
                return _invalid_arguments(
                    f"{label} does not exist: {path}", argument=label
                )
            if label == "case":
                case_path = path
            else:
                data_path = path

    scenes = scene if isinstance(scene, list) else [scene]
    if not scenes or not all(isinstance(item, dict) for item in scenes):
        return _invalid_arguments(
            "scene must be an object or a non-empty list of objects",
            argument="scene",
        )
    names = [item.get("name") for item in scenes]
    if any(not isinstance(name, str) or not name.strip() for name in names):
        return _invalid_arguments("every scene needs a non-empty name", argument="scene")
    if len(set(names)) != len(names):
        return _invalid_arguments("scene names must be unique", argument="scene")
    for item in scenes:
        range_err = _validate_scene_range(item)
        if range_err is not None:
            return _invalid_arguments(range_err, argument="scene")
        opt_err = _validate_scene_options(item)
        if opt_err is not None:
            return _invalid_arguments(opt_err, argument="scene")

    requested = [item.strip().lower() for item in str(formats).split(",") if item.strip()]
    unknown = [item for item in requested if item not in _VIZ_FORMATS]
    if unknown:
        return _invalid_arguments(
            f"unsupported formats {unknown}; choose from {sorted(_VIZ_FORMATS)}",
            argument="formats",
        )

    out_path, out_error = _validate_out_dir(out_dir)
    if out_error is not None:
        return out_error
    assert out_path is not None
    from .sop_tools import ensure_workspace_on_path
    ensure_workspace_on_path()
    from omp_platform.evidence_io import (
        RunArtifactStore,
        find_run_root,
        resolve_result_output_dir,
    )
    out_path, result_version = resolve_result_output_dir(out_path)
    run_root = find_run_root(out_path)
    run_store: Any | None = None
    if run_root is not None:
        candidate = RunArtifactStore(run_root)
        if not candidate.layout.legacy:
            run_store = candidate

    worker = viz_worker_path()
    if worker is None:
        return error_envelope(
            error_code="worker_missing",
            message=(
                f"figure worker not found; set {VIZ_WORKER_ENV} to "
                "scripts/fluent_viz_worker.py in the project"
            ),
            error_class="configuration",
            recovery=recovery_directive("fix_arguments"),
            argument="worker",
        )

    scene_path = out_path / "scenes.json"
    try:
        _commit_or_write_viz_json(
            scene_path,
            scenes,
            store=run_store,
            locator="figures/scenes.json",
            canonical_id="viz_scenes",
            kind="viz-scenes",
            step="render_case_figure",
            producer="render_case_figure",
            version=result_version,
        )
    except (OSError, ValueError) as exc:
        return _invalid_arguments(
            f"cannot write the scene file: {exc}", argument="out_dir"
        )

    resolved_manifest: Path | None = None
    if rerender_only:
        assert manifest_path is not None
        resolved_manifest, merged_manifest, merge_error = _prepare_rerender_manifest(
            manifest_path.resolve(), scenes, out_path
        )
        if merge_error is not None:
            return merge_error
        assert resolved_manifest is not None and merged_manifest is not None
        _commit_or_write_viz_json(
            resolved_manifest,
            merged_manifest,
            store=run_store,
            locator="figures/manifest.json",
            canonical_id="viz_render_manifest",
            kind="viz-manifest",
            step="render_case_figure",
            producer="render_case_figure",
            version=result_version,
        )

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
    if rerender_only:
        assert manifest_path is not None
        source_entries = _manifest_sources(manifest_path.resolve())
    else:
        assert case_path is not None and data_path is not None
        source_entries = [
            {"role": "case", "declared": True, "path": case_path.resolve()},
            {"role": "data", "declared": True, "path": data_path.resolve()},
        ]
    sources_before = _sample_sources(source_entries)
    payload, error, interpreter = run_child_module_file(
        interpreter_env=VIZ_INTERPRETER_ENV,
        worker_file=_VIZ_RUNNER_FILE,
        params=params,
        timeout=_VIZ_TIMEOUT,
        interpreter_default=sys.executable,
    )
    source_proof, mutated_sources = _compare_sources(
        sources_before, _sample_sources(source_entries)
    )
    if mutated_sources:
        changed_labels = ", ".join(
            f"{item['role']} {item['path']}" for item in mutated_sources
        )
        result: dict[str, Any] = error_envelope(
            error_code="source_flowfield_mutated",
            message=(
                "source flowfield changed while the read-only render ran: " + changed_labels
            ),
            error_class="integrity",
            recovery=recovery_directive(
                "rollback",
                hint="stop and verify the source flowfield before re-rendering",
            ),
            interpreter=interpreter,
            out_dir=str(out_path),
            source_flowfield_untouched=False,
            source_flowfield_verification=source_proof,
            integrity={
                "kind": "source_flowfield_mutated",
                "changed_sources": [
                    {
                        "role": item["role"],
                        "path": item["path"],
                        "before": item["before"],
                        "after": item["after"],
                    }
                    for item in mutated_sources
                ],
                "child_returncode": (payload or {}).get("_child_returncode"),
            },
        )
        child_failure = (payload or {}).get("error") or error
        if child_failure:
            result["child_error"] = child_failure
        return result
    if error is not None:
        return error
    assert payload is not None
    if payload.get("error"):
        return _child_error(payload, interpreter)

    receipt = payload.get("receipt") or {}
    figures = receipt.get("receipts") or []
    if not figures:
        return error_envelope(
            error_code="output_missing",
            message="the worker reported success without a figure receipt",
            error_class="output",
            recovery=recovery_directive("retry", retryable=True),
            interpreter=interpreter,
            out_dir=str(out_path),
        )
    missing: list[str] = []
    for figure in figures:
        for raw in figure.get("files") or []:
            path = Path(raw)
            if not path.is_file() or path.stat().st_size <= 0:
                missing.append(str(path))
    if missing:
        return error_envelope(
            error_code="output_missing",
            message="the worker reported figures that are missing or empty",
            error_class="output",
            recovery=recovery_directive("retry", retryable=True),
            interpreter=interpreter,
            out_dir=str(out_path),
            missing=missing,
        )

    if run_store is not None and run_root is not None:
        figures_dir = run_root / "results" / (
            result_version or run_store.layout.current_version
        ) / "figures"
        for figure in figures:
            for raw in figure.get("files") or []:
                try:
                    produced = Path(raw).resolve().relative_to(figures_dir)
                except ValueError:
                    continue
                run_store.register_output(
                    f"figures/{produced.as_posix()}",
                    kind="figure",
                    producer="render_case_figure",
                    sources=["figures/scenes.json"],
                    step="render_case_figure",
                )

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
            **error_envelope(
                error_code="vision_critic_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            ),
        }

    if result_version is not None and run_root is not None:
        from omp_platform.human_summary import write_human_summary
        from omp_platform.run_index import upsert_run_index

        write_human_summary(run_root)
        upsert_run_index(run_root.parent, run_root)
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
        "result_version": result_version,
        "manifest": payload.get("manifest"),
        "rerender_only": bool(payload.get("rerender_only", rerender_only)),
        "renderer": receipt.get("renderer"),
        "scene_count": len(figures),
        "figures": figures,
        "vision_critic": vision_critic,
        "source_flowfield_untouched": source_proof["source_flowfield_untouched"],
        "source_flowfield_verification": source_proof,
        "worker_logs": payload.get("logs"),
        "scene_sha256": payload.get("scene_sha256"),
        "case_sha256": payload.get("case_sha256"),
        "data_sha256": payload.get("data_sha256"),
        "output_files": payload.get("output_files"),
        "child_returncode": payload.get("_child_returncode"),
    }
