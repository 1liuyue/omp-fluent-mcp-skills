"""Figures from a saved Fluent case/data pair - portable driver.

This file is standard-library only so the skill directory can be copied between
projects. The two environment-dependent halves - reading fields through
``ansys-fluent-core`` and rendering through PyVista - run in a project worker that
the caller supplies:

    --worker <path>            explicit
    FLUENT_VIZ_WORKER=<path>   environment
    scripts/fluent_viz_worker.py   optional project-local worker
    bundled omp_platform.render.fluent_viz_worker.py fallback

    python -m omp_platform.checks.viz probe   --case c.cas.h5 --data c.dat.h5
    python -m omp_platform.checks.viz figure  --case c.cas.h5 --data c.dat.h5 \
                                  --scene scene.json --out runs/<run>/figures
    python -m omp_platform.checks.viz extract --case ... --data ... --scene ... --out <dir>
    python -m omp_platform.checks.viz render  --manifest <dir>/manifest.json

``extract`` and ``render`` split the reader from the renderer, for environments
where they live in different interpreters. ``figure`` does both.

Scene file: one JSON object or a list. Required keys are ``kind``
(``contour``|``vector``|``mesh``), ``name`` and ``surfaces``; ``field`` is
required for contour and vector. Optional keys, documented in
``references/visualization.md``: ``node_values``, ``lines``, ``isosurfaces``,
``skip``, ``factor``, ``arrow_fraction``, ``scale_by_magnitude``, ``range``,
``cmap``, ``opacity``, ``color``, ``edges``, ``background``, ``font_color``,
``view``, ``zoom``, ``size``, ``title``, ``bar_title``, ``bar_format``.

``range`` is the only key with cross-scene semantics: ``null`` uses each
surface's own finite range, ``[min, max]`` freezes the scale, and ``"shared"``
unions every scene using the same field. Resolution happens here because it needs
no reading or rendering, only the extrema the worker returns.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

KINDS = {"contour", "vector", "mesh", "stack"}
VIEWS = {"isometric", "xy", "xz", "yz", "yx", "zx", "zy"}
FORMATS = {"png", "pdf", "svg", "eps", "ps"}
DEFAULT_WORKER = Path("scripts") / "fluent_viz_worker.py"
BUNDLED_WORKER = Path(__file__).resolve().parents[1] / "render" / "fluent_viz_worker.py"
_UNIT_ALIASES = {
    "pascal": "Pa", "pascals": "Pa", "pascal(s)": "Pa", "meter": "m", "meters": "m", "metre": "m", "metres": "m",
    "kelvin": "K", "sec": "s", "second": "s", "seconds": "s", "degree": "deg", "degrees": "deg",
    "1": "dimensionless", "-": "dimensionless", "none": "dimensionless", "dimensionless": "dimensionless",
}


def _unit_key(scene: dict) -> str:
    raw = str(scene.get("units") or "").strip()
    return _UNIT_ALIASES.get(raw.lower(), raw) if raw else ""


def die(message: str) -> "NoReturn":
    print(f"viz: {message}", file=sys.stderr)
    raise SystemExit(2)


def _is_pos_finite(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value)) and float(value) > 0.0


def load_scenes(path: Path) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read scene file {path}: {exc}")
    scenes = payload if isinstance(payload, list) else [payload]
    if not scenes:
        die(f"scene file {path} is empty")
    seen: set[str] = set()
    for scene in scenes:
        name = scene.get("name")
        if not isinstance(name, str) or not name.strip():
            die("every scene needs a non-empty 'name'")
        if name in seen:
            die(f"duplicate scene name {name!r}")
        seen.add(name)
        kind = scene.get("kind")
        if kind not in KINDS:
            die(f"scene {name!r}: kind must be one of {sorted(KINDS)}")
        surfaces = scene.get("surfaces")
        if not isinstance(surfaces, list) or not surfaces or not all(
            isinstance(item, str) and item.strip() for item in surfaces
        ):
            die(f"scene {name!r}: 'surfaces' must be a non-empty list of names")
        if kind in {"contour", "vector"}:
            field = scene.get("field")
            if not isinstance(field, str) or not field.strip():
                die(f"scene {name!r}: {kind} needs a 'field'")
        if kind == "stack":
            layers = scene.get("layers")
            if not isinstance(layers, list) or not layers:
                die(f"scene {name!r}: stack needs a non-empty 'layers' list")
            for layer in layers:
                if not isinstance(layer, dict) or not isinstance(layer.get("npz"), str):
                    die(f"scene {name!r}: every stack layer needs an 'npz' path")
        view = scene.get("view", "isometric")
        if view not in VIEWS:
            die(f"scene {name!r}: view must be one of {sorted(VIEWS)}")
        resolved = scene.get("range", None)
        if resolved not in (None, "shared"):
            if (
                not isinstance(resolved, list)
                or len(resolved) != 2
                or not all(isinstance(value, (int, float)) for value in resolved)
                or float(resolved[0]) >= float(resolved[1])
            ):
                die(f"scene {name!r}: 'range' must be null, \"shared\" or [min, max]")
        ss = scene.get("spatial_stride")
        if ss is not None and ss != "auto" and not _is_pos_finite(ss):
            die(f"scene {name!r}: 'spatial_stride' must be 'auto' or positive finite")
        if scene.get("spatial_bins") is not None and not _is_pos_finite(scene.get("spatial_bins")):
            die(f"scene {name!r}: 'spatial_bins' must be positive finite")
        for flag in ("smooth", "in_plane", "show_outline", "show_scalar_bar", "ssao", "edl", "transparent_background"):
            if scene.get(flag) is not None and not isinstance(scene[flag], bool):
                die(f"scene {name!r}: {flag!r} must be a boolean")
        up = scene.get("up")
        if up is not None and (not isinstance(up, (list, tuple)) or len(up) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in up)):
            die(f"scene {name!r}: 'up' must be a 3-element list of finite numbers")
        if scene.get("projection") not in (None, "parallel", "perspective") or scene.get("anti_aliasing") not in (None, False, "ssaa", "fxaa", "msaa"):
            die(f"scene {name!r}: invalid projection or anti_aliasing")
    return scenes


def resolve_ranges(scenes: list[dict], entries: list[dict]) -> None:
    """Replace null / "shared" ranges with the numbers a renderer consumes."""
    groups: dict[tuple[str, str], list[float]] = {}
    unit_groups: dict[tuple[str, str], set[str]] = {}
    for scene, entry in zip(scenes, entries):
        if scene["kind"] not in {"contour", "vector"}:
            continue
        requested = scene.get("range")
        if isinstance(requested, list):
            entry["range"] = [float(requested[0]), float(requested[1])]
            entry["range_source"] = "explicit"
            continue
        minima = [float(r["min"]) for r in entry["surfaces"] if "min" in r and r["min"] is not None and math.isfinite(float(r["min"]))]
        maxima = [float(r["max"]) for r in entry["surfaces"] if "max" in r and r["max"] is not None and math.isfinite(float(r["max"]))]
        if not minima or not maxima:
            continue
        if requested == "shared":
            key = (scene["kind"], scene["field"])
            unit_groups.setdefault(key, set()).add(_unit_key(scene))
            if len(unit_groups[key]) > 1:
                die(f"scene {scene['name']!r}: incompatible/mixed units for shared field {scene['field']!r}: {sorted(unit_groups[key])}")
            groups.setdefault(key, []).extend([min(minima), max(maxima)])
            entry["range_source"] = "shared"
        else:
            entry["range"] = [min(minima), max(maxima)]
            entry["range_source"] = "own"
    for scene, entry in zip(scenes, entries):
        if entry.get("range_source") != "shared":
            continue
        values = groups.get((scene["kind"], scene["field"])) or []
        if not values:
            die(f"scene {scene['name']!r}: no finite values to share")
        entry["range"] = [float(min(values)), float(max(values))]


def worker_path(raw: str | None) -> Path:
    candidate = raw or os.environ.get("FLUENT_VIZ_WORKER")
    path = Path(candidate).expanduser() if candidate else DEFAULT_WORKER
    path = path.resolve()
    if not path.is_file() and not candidate and BUNDLED_WORKER.is_file():
        path = BUNDLED_WORKER
    if not path.is_file():
        die(
            f"worker not found at {path}; pass --worker, set FLUENT_VIZ_WORKER, or "
            "provide scripts/fluent_viz_worker.py in this project"
        )
    return path


def run_worker(python: str, worker: Path, arguments: list[str]) -> dict:
    process = subprocess.run(
        [python, str(worker), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if process.returncode != 0:
        detail = (process.stderr or process.stdout).strip()
        die(f"worker failed ({process.returncode}): {detail}")
    try:
        return json.loads(process.stdout)
    except json.JSONDecodeError as exc:
        die(f"worker returned non-JSON output: {exc}")


def formats(raw: str) -> list[str]:
    names = [item.strip().lower() for item in raw.split(",") if item.strip()]
    unknown = [name for name in names if name not in FORMATS]
    if unknown:
        die(f"unsupported formats {unknown}; choose from {sorted(FORMATS)}")
    return names or ["png"]


def resolve_manifest(manifest_path: Path) -> dict:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    scenes = [entry["scene"] for entry in manifest["scenes"]]
    resolve_ranges(scenes, manifest["scenes"])
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def cmd_probe(args: argparse.Namespace) -> int:
    worker = worker_path(args.worker)
    result = run_worker(args.python, worker, ["probe", "--case", args.case, "--data", args.data])
    print(json.dumps(result, indent=2))
    return 0


def _extract_then(args: argparse.Namespace, render: bool) -> int:
    worker = worker_path(args.worker)
    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    scenes = load_scenes(Path(args.scene).expanduser().resolve())
    scene_copy = out / "scenes.json"
    scene_copy.write_text(json.dumps(scenes, indent=2), encoding="utf-8")
    run_worker(
        args.python,
        worker,
        ["extract", "--case", args.case, "--data", args.data, "--scene", str(scene_copy), "--out", str(out)],
    )
    manifest_path = out / "manifest.json"
    manifest = resolve_manifest(manifest_path)
    summary = {
        "status": "ok",
        "manifest": str(manifest_path),
        "scenes": [
            {
                "name": entry["scene"]["name"],
                "kind": entry["scene"]["kind"],
                "range": entry.get("range"),
                "range_source": entry.get("range_source"),
            }
            for entry in manifest["scenes"]
        ],
    }
    if render:
        report = run_worker(
            args.python,
            worker,
            ["render", "--manifest", str(manifest_path), "--out", str(out), "--formats", args.formats],
        )
        summary["receipt"] = str(out / "render-receipt.json")
        summary["figures"] = report.get("figures")
    print(json.dumps(summary, indent=2))
    return 0


def cmd_figure(args: argparse.Namespace) -> int:
    formats(args.formats)
    return _extract_then(args, render=True)


def cmd_extract(args: argparse.Namespace) -> int:
    return _extract_then(args, render=False)


def cmd_render(args: argparse.Namespace) -> int:
    worker = worker_path(args.worker)
    manifest_path = Path(args.manifest).expanduser().resolve()
    if not manifest_path.is_file():
        die(f"manifest does not exist: {manifest_path}")
    resolve_manifest(manifest_path)
    out = Path(args.out).expanduser().resolve() if args.out else manifest_path.parent
    report = run_worker(
        args.python,
        worker,
        ["render", "--manifest", str(manifest_path), "--out", str(out), "--formats", args.formats],
    )
    print(json.dumps({"status": "ok", "receipt": str(out / "render-receipt.json"), "figures": report.get("figures")}, indent=2))
    return 0


def cmd_animate(args: argparse.Namespace) -> int:
    spec = Path(args.spec).expanduser().resolve()
    if not spec.is_file():
        die(f"animation spec does not exist: {spec}")
    out_dir = str(Path(args.out).expanduser().resolve())
    print(json.dumps(run_worker(args.python, worker_path(args.worker), ["animate", "--spec", str(spec), "--out", out_dir]), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline Fluent figures on a saved case/data pair.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(target: argparse.ArgumentParser) -> None:
        target.add_argument("--worker", default=None, help="path to the project worker")
        target.add_argument("--python", default=sys.executable, help="interpreter with reader/renderer")

    probe = sub.add_parser("probe", help="list surfaces, scalar fields, vector fields and one sample")
    for flag in ("--case", "--data"):
        probe.add_argument(flag, required=True)
    add_common(probe)
    probe.set_defaults(func=cmd_probe)

    for cmd_name, help_text, handler in (
        ("figure", "extract and render in one call", cmd_figure),
        ("extract", "read the pair and write npz + manifest", cmd_extract),
    ):
        p = sub.add_parser(cmd_name, help=help_text)
        for flag in ("--case", "--data", "--scene", "--out"):
            p.add_argument(flag, required=True)
        p.add_argument("--formats", default="png", help="comma list: png,pdf,svg,eps,ps")
        add_common(p)
        p.set_defaults(func=handler)

    render_cmd = sub.add_parser("render", help="render an existing manifest")
    render_cmd.add_argument("--manifest", required=True)
    render_cmd.add_argument("--out", default=None)
    render_cmd.add_argument("--formats", default="png")
    add_common(render_cmd)
    render_cmd.set_defaults(func=cmd_render)

    anim_cmd = sub.add_parser("animate", help="render an animation spec and GIF")
    anim_cmd.add_argument("--spec", required=True)
    anim_cmd.add_argument("--out", required=True)
    add_common(anim_cmd)
    anim_cmd.set_defaults(func=cmd_animate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
