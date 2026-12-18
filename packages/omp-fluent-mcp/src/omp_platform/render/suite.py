"""Sequential composition in an existing versioned run. Never promote results."""
from pathlib import Path
import re
from uuid import uuid4

from ..evidence_io import RunLayout, find_run_root
from ..figure_pipeline import render_publication_figure


def render_suite(*, specs, run_dir, journal="nature_double", dry_run=True):
    root = Path(run_dir).resolve()
    if find_run_root(root) != root or RunLayout(root).legacy:
        raise ValueError("a current run root is required")
    if not isinstance(specs, list) or not 1 <= len(specs) <= 12 or type(dry_run) is not bool:
        raise ValueError("expected 1..12 recipes and boolean dry_run")
    names, scenes = set(), []
    for recipe in specs:
        name = recipe["name"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name.lower() in names:
            raise ValueError("unique portable figure names required")
        names.add(name.lower())
        if "scene" in recipe:
            scene = recipe["scene"]
            if not scene.get("range") or not scene.get("field"):
                raise ValueError("freeze scene field and range before comparison")
            scenes.append({k: scene.get(k) for k in ("range", "field", "cmap", "camera", "view")})
    if scenes and (len(scenes) != len(specs) or any(v != scenes[0] for v in scenes)):
        raise ValueError("mixed scenes or inconsistent comparison settings")
    results = []
    if not dry_run:
        staging = root / ".evidence" / "figure-previews" / uuid4().hex
        if not staging.resolve().is_relative_to(root):
            raise ValueError("invalid preview directory")
        staging.mkdir(parents=True, exist_ok=False)
        for spec in specs:
            item = render_publication_figure(spec=spec, out_dir=str(staging / spec["name"]),
                                             journal=journal, _stage_only=True)
            results.append(item)
            if item.get("status") != "ok":
                return dict(status="error", error_code="result_incomplete", results=results)
    return dict(status="ok", dry_run=dry_run, names=sorted(names), results=results,
                submission_ready=False, next_action="review each panel and run figure_acceptance")
