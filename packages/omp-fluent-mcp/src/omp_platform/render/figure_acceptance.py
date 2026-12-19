"""Deterministic acceptance gate for delivered figure suites.

``journal_figure_audit`` proves the artifact exists and is internally consistent; it cannot
judge whether a panel actually shows what the paper needs. The published acceptance checklist
(`references/journal-standards.md` §9) names the judgement items per archetype. This module
refuses submission until that judgement is recorded per figure: every rendered figure has an
entry, the entry names the archetype and a non-receipt-only inspection method, it claims every
required item as passed, it reviewed as many panels as the recipe renders, and its
``review_subject`` is bound to the current run revision, normalized recipe digest, panel IDs
and rendered artifact digests. Machine QA is recorded separately and never substitutes for the
human checklist. Unbound legacy entries stay readable but are reported as ``UNVERIFIED`` and
cannot be marked submission-ready.

Usage:
    python -m omp_platform.render.figure_acceptance <run_dir> [--write-template]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_PKG_ROOT = Path(__file__).resolve().parents[2]
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from omp_platform.evidence import load_evidence_module
from omp_platform.evidence_io import RunLayout

INSPECTION_METHODS = frozenset(load_evidence_module("gate_table").INSPECTION_METHODS)
ALLOWED_INSPECTION_METHODS = INSPECTION_METHODS - {"receipt-only"}
REVIEW_SUBJECT_SCHEMA = 1
REVIEW_SUBJECT_CANONICALIZATION = "recipe-json-sort-keys-compact-utf8-v1"
_ARTIFACT_SUFFIXES = (".pdf", ".png", ".tif", ".tiff", ".svg", ".eps", ".jpg", ".jpeg")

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
    layout = RunLayout(run_dir)
    if layout.legacy:
        return layout.run_dir / "figures", layout.run_dir / "qa"
    version = layout.current_version
    return (
        layout.run_dir / "results" / version / "figures",
        layout.version_dir(version) / "qa",
    )


def _run_revision(root: Path) -> str:
    layout = RunLayout(root)
    return "legacy" if layout.legacy else layout.current_version


def _load_recipes_with_paths(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Path]]:
    figs, _ = _layout_paths(root)
    recipes: dict[str, dict[str, Any]] = {}
    paths: dict[str, Path] = {}
    for path in sorted(figs.glob("recipe_*.json")):
        recipe = _load_json(path)
        if not isinstance(recipe, dict):
            continue
        fig_id = str(recipe.get("fig_id") or path.stem.removeprefix("recipe_"))
        recipes[fig_id] = recipe
        paths[fig_id] = path
    return recipes, paths


def load_recipes(run_dir: Path) -> dict[str, dict[str, Any]]:
    return _load_recipes_with_paths(Path(run_dir))[0]


def canonical_recipe_digest(recipe: dict[str, Any]) -> str:
    payload = json.dumps(
        recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def recipe_panel_ids(recipe: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for index, panel in enumerate(recipe.get("panels") or []):
        raw = panel.get("id") if isinstance(panel, dict) else None
        ids.append(str(raw) if raw not in (None, "") else f"panel_{index + 1}")
    return ids


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_entries(
    recipe: dict[str, Any], recipe_path: Path
) -> tuple[list[dict[str, Any]], list[str]]:
    raw = recipe.get("output")
    if not raw:
        return [], ["recipe does not declare an output path"]
    base = recipe_path.parent
    primary = Path(str(raw))
    target = primary if primary.is_absolute() else (base / primary)
    candidates: list[Path] = []
    seen: set[str] = set()

    def add(candidate: Path) -> None:
        key = str(candidate.resolve()) if candidate.exists() else str(candidate)
        if key not in seen:
            seen.add(key)
            candidates.append(candidate)

    add(target)
    if target.parent.is_dir():
        for suffix in _ARTIFACT_SUFFIXES:
            add(target.with_suffix(suffix))
    artifacts: list[dict[str, Any]] = []
    missing: list[str] = []
    for candidate in candidates:
        if candidate.is_file():
            try:
                rel = candidate.resolve().relative_to(base.resolve()).as_posix()
            except ValueError:
                rel = candidate.resolve().as_posix()
            artifacts.append(
                {
                    "path": rel,
                    "sha256": _sha256_file(candidate),
                    "size": candidate.stat().st_size,
                }
            )
        elif candidate == target:
            missing.append(str(raw))
    artifacts.sort(key=lambda item: item["path"])
    return artifacts, missing


def _product_digest(artifacts: list[dict[str, Any]]) -> str | None:
    if not artifacts:
        return None
    signature = [{"path": item["path"], "sha256": item["sha256"]} for item in artifacts]
    payload = json.dumps(signature, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _build_review_subject(
    recipe: dict[str, Any], recipe_path: Path, run_revision: str
) -> tuple[dict[str, Any], list[str]]:
    artifacts, missing = _artifact_entries(recipe, recipe_path)
    subject = {
        "schema": REVIEW_SUBJECT_SCHEMA,
        "canonicalization": REVIEW_SUBJECT_CANONICALIZATION,
        "run_revision": run_revision,
        "recipe_sha256": canonical_recipe_digest(recipe),
        "panel_ids": recipe_panel_ids(recipe),
        "artifacts": artifacts,
        "product_digest": _product_digest(artifacts),
    }
    return subject, missing


def build_review_subject(
    recipe: dict[str, Any], recipe_path: str | Path, *, run_revision: str
) -> dict[str, Any]:
    """Build the review subject that a checklist entry must record to stay valid."""
    subject, _ = _build_review_subject(recipe, Path(recipe_path), run_revision)
    return subject


def _artifact_signature(artifacts: Any) -> list[tuple[str, str]] | None:
    if not isinstance(artifacts, list):
        return None
    signature: list[tuple[str, str]] = []
    for item in artifacts:
        if not isinstance(item, dict):
            return None
        path = item.get("path")
        digest = item.get("sha256")
        if not isinstance(path, str) or not isinstance(digest, str):
            return None
        signature.append((path, digest))
    return sorted(signature)


def _subject_mismatches(recorded: dict[str, Any], current: dict[str, Any]) -> list[str]:
    mismatches: list[str] = []
    if recorded.get("schema") != current["schema"]:
        mismatches.append(f"schema {recorded.get('schema')!r} != {current['schema']!r}")
    if recorded.get("canonicalization") != current["canonicalization"]:
        mismatches.append(
            f"canonicalization {recorded.get('canonicalization')!r} != {current['canonicalization']!r}"
        )
    if recorded.get("run_revision") != current["run_revision"]:
        mismatches.append(
            f"run_revision {recorded.get('run_revision')!r} != {current['run_revision']!r}"
        )
    if recorded.get("recipe_sha256") != current["recipe_sha256"]:
        mismatches.append("recipe content changed")
    if recorded.get("panel_ids") != current["panel_ids"]:
        mismatches.append("panel ids changed")
    if _artifact_signature(recorded.get("artifacts")) != _artifact_signature(current["artifacts"]):
        mismatches.append("rendered artifact digests changed")
    if recorded.get("product_digest") != current["product_digest"]:
        mismatches.append("product digest changed")
    return mismatches


def evaluate(run_dir: str | Path) -> dict[str, Any]:
    """Return ``{submission_ready, figures, problems}`` for one composed suite run."""
    root = Path(run_dir)
    problems: list[str] = []
    figs, qa = _layout_paths(root)
    recipes, recipe_paths = _load_recipes_with_paths(root)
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

    revision = _run_revision(root)
    figure_results: dict[str, Any] = {}
    stale_figures: list[str] = []
    unverified_figures: list[str] = []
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

        current_subject, missing_artifacts = _build_review_subject(
            recipe, recipe_paths[fig_id], revision
        )
        recorded_subject = entry.get("review_subject")
        if not isinstance(recorded_subject, dict):
            review_status = "UNVERIFIED"
            fig_problems.append(
                "review_subject missing: checklist recorded but cannot be bound to the "
                "current recipe and rendered artifacts"
            )
            unverified_figures.append(fig_id)
        elif not current_subject["artifacts"]:
            review_status = "UNVERIFIED"
            detail = f" ({', '.join(missing_artifacts)})" if missing_artifacts else ""
            fig_problems.append(
                "no rendered artifact identity available for review_subject" + detail
            )
            unverified_figures.append(fig_id)
        else:
            mismatches = _subject_mismatches(recorded_subject, current_subject)
            if mismatches:
                review_status = "STALE"
                fig_problems.append(
                    "STALE: review_subject does not match current recipe/rendered artifacts: "
                    + "; ".join(mismatches)
                )
                stale_figures.append(fig_id)
            else:
                review_status = "READY"
        machine_qa = entry.get("machine_qa")
        figure_results[fig_id] = {
            "ready": not fig_problems,
            "archetype": archetype,
            "review_status": review_status,
            "problems": fig_problems,
            "current_review_subject": current_subject,
            "machine_qa": dict(machine_qa) if isinstance(machine_qa, dict) else None,
        }
        problems.extend(f"{fig_id}: {p}" for p in fig_problems)

    for fig_id in sorted(set(entries) - set(recipes)):
        problems.append(f"{fig_id}: acceptance entry has no rendered recipe")

    return {
        "submission_ready": not problems,
        "figures": figure_results,
        "problems": problems,
        "stale_figures": stale_figures,
        "unverified_figures": unverified_figures,
    }


def write_template(run_dir: str | Path) -> Path:
    """Write an all-false checklist skeleton bound to the current recipes/artifacts."""
    root = Path(run_dir)
    recipes, recipe_paths = _load_recipes_with_paths(root)
    revision = _run_revision(root)
    figures = {}
    for fig_id, recipe in recipes.items():
        subject, _ = _build_review_subject(recipe, recipe_paths[fig_id], revision)
        figures[fig_id] = {
            "archetype": str(recipe.get("archetype") or ""),
            "inspection_method": "",
            "panels_reviewed": 0,
            "items": {item: False for item in required_items(str(recipe.get("archetype") or ""))},
            "review_subject": subject,
            "machine_qa": {"status": "not_recorded"},
            "notes": "",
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
