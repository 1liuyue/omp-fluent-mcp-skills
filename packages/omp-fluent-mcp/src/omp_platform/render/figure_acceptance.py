"""Deterministic acceptance gate for delivered figure suites.

``journal_figure_audit`` proves the artifact exists and is internally consistent; it cannot
judge whether a panel actually shows what the paper needs. The published acceptance checklist
(`references/journal-standards.md` §9) names the judgement items per archetype. This module
refuses submission until that judgement is recorded per figure: every rendered figure has an
entry, the entry names the archetype and a non-receipt-only inspection method, it claims every
required item as passed, and it reviewed as many panels as the recipe renders.

Usage:
    python -m omp_platform.render.figure_acceptance <run_dir> [--write-template]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_PKG_ROOT = Path(__file__).resolve().parents[2]
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from omp_platform.evidence import load_evidence_module

INSPECTION_METHODS = frozenset(load_evidence_module("gate_table").INSPECTION_METHODS)
ALLOWED_INSPECTION_METHODS = INSPECTION_METHODS - {"receipt-only"}

UNIVERSAL_ITEMS = (
    "panel_completeness",
    "units_and_legend",
    "no_blank_or_clipped",
)

ARCHETYPE_ITEMS: dict[str, tuple[str, ...]] = {
    "locator_matrix": ("lighting_and_translucency", "shared_colorbar_and_clabel"),
    "hero_callout": ("connectors_clear_of_roi", "dimensions_and_flow_arrows"),
    "scheme_matrix": ("sampling_layout_fidelity", "recommended_box_and_labels"),
    "parametric_row": ("frozen_ranges_across_panels", "parameter_labels_per_panel"),
    "gallery_3d": ("consistent_camera_pose", "legible_slice_planes"),
    "oblique_plane_paths": ("chord_planes_and_beams", "per_pair_colorbars"),
    "validation_xy": ("uncertainty_definition_visible", "axes_and_ticks_inward"),
    "graphical_abstract": ("toc_readable_at_500px", "no_title_or_caption_inside"),
}

def required_items(archetype: str) -> tuple[str, ...]:
    """Items a figure of this archetype must record; unknown archetypes still owe the universal set."""
    return UNIVERSAL_ITEMS + ARCHETYPE_ITEMS.get(str(archetype).strip(), ())


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _layout_paths(run_dir: Path) -> tuple[Path, Path]:
    evidence = run_dir / ".evidence"
    if not evidence.is_dir():
        return run_dir / "figures", run_dir / "qa"
    version = "v1"
    current_path = evidence / "current.json"
    if current_path.is_file():
        try:
            current = _load_json(current_path)
            if isinstance(current, dict) and isinstance(current.get("result_version"), str):
                version = current["result_version"]
        except Exception:
            pass
    return run_dir / "results" / version / "figures", evidence / version / "qa"


def load_recipes(run_dir: Path) -> dict[str, dict[str, Any]]:
    figs, _ = _layout_paths(run_dir)
    recipes: dict[str, dict[str, Any]] = {}
    for path in sorted(figs.glob("recipe_*.json")):
        recipe = _load_json(path)
        if not isinstance(recipe, dict):
            continue
        fig_id = str(recipe.get("fig_id") or path.stem.removeprefix("recipe_"))
        recipes[fig_id] = recipe
    return recipes


def evaluate(run_dir: str | Path) -> dict[str, Any]:
    """Return ``{submission_ready, figures, problems}`` for one composed suite run."""
    root = Path(run_dir)
    problems: list[str] = []
    figs, qa = _layout_paths(root)
    recipes = load_recipes(root)
    if not recipes:
        return {
            "submission_ready": False,
            "figures": {},
            "problems": [f"no recipe_*.json under {figs}"],
        }

    acceptance_path = qa / "acceptance.json"
    if not acceptance_path.is_file():
        return {
            "submission_ready": False,
            "figures": {},
            "problems": [
                f"{acceptance_path} is missing: record the per-figure checklist from "
                "references/journal-standards.md §9 before claiming a figure suite"
            ],
        }
    try:
        doc = _load_json(acceptance_path)
    except Exception as exc:
        return {
            "submission_ready": False,
            "figures": {},
            "problems": [f"{acceptance_path} is not valid JSON: {exc}"],
        }
    entries = doc.get("figures") if isinstance(doc, dict) else None
    if not isinstance(entries, dict):
        return {
            "submission_ready": False,
            "figures": {},
            "problems": [f"{acceptance_path} must contain a 'figures' object"],
        }

    figure_results: dict[str, Any] = {}
    for fig_id, recipe in recipes.items():
        entry = entries.get(fig_id)
        if not isinstance(entry, dict):
            problems.append(f"{fig_id}: no acceptance entry")
            figure_results[fig_id] = {"ready": False}
            continue
        fig_problems: list[str] = []
        archetype = str(recipe.get("archetype") or "").strip()
        claimed = str(entry.get("archetype") or "").strip()
        if claimed != archetype:
            fig_problems.append(f"archetype {claimed!r} != recipe {archetype!r}")
        method = str(entry.get("inspection_method") or "").strip()
        if method not in ALLOWED_INSPECTION_METHODS:
            fig_problems.append(
                "inspection_method must be one of "
                f"{sorted(ALLOWED_INSPECTION_METHODS)}; got {method!r}"
            )
        expected_panels = len(recipe.get("panels") or [])
        reviewed = entry.get("panels_reviewed")
        if not isinstance(reviewed, int) or reviewed != expected_panels:
            fig_problems.append(f"panels_reviewed {reviewed!r} != rendered {expected_panels}")
        items = entry.get("items") if isinstance(entry.get("items"), dict) else {}
        for item in required_items(archetype):
            if items.get(item) is not True:
                fig_problems.append(f"item {item} is not recorded as passed")
        figure_results[fig_id] = {
            "ready": not fig_problems,
            "archetype": archetype,
            "problems": fig_problems,
        }
        problems.extend(f"{fig_id}: {p}" for p in fig_problems)

    for fig_id in sorted(set(entries) - set(recipes)):
        problems.append(f"{fig_id}: acceptance entry has no rendered recipe")

    return {
        "submission_ready": not problems,
        "figures": figure_results,
        "problems": problems,
    }


def write_template(run_dir: str | Path) -> Path:
    """Write an all-false checklist skeleton the operator fills after opening the panels."""
    root = Path(run_dir)
    recipes = load_recipes(root)
    figures = {
        fig_id: {
            "archetype": str(recipe.get("archetype") or ""),
            "inspection_method": "",
            "panels_reviewed": 0,
            "items": {item: False for item in required_items(str(recipe.get("archetype") or ""))},
            "notes": "",
        }
        for fig_id, recipe in recipes.items()
    }
    _, qa = _layout_paths(root)
    path = qa / "acceptance.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"figures": figures}, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a figure suite's acceptance checklist.")
    parser.add_argument("run_dir", type=Path, help="run directory containing figures/ and qa/")
    parser.add_argument(
        "--write-template",
        action="store_true",
        help="write qa/acceptance.json with every item false, then exit 1",
    )
    args = parser.parse_args(argv)
    if args.write_template:
        path = write_template(args.run_dir)
        print(json.dumps({"template": str(path)}, indent=2))
        return 1
    result = evaluate(args.run_dir)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["submission_ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
