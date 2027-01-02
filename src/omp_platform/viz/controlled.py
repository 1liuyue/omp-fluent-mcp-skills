"""Run-bound execution of the same plans used by the standalone renderer."""
from __future__ import annotations

import json
from pathlib import Path

from ..ir.figure_intent import figure_id, obligations, select_backend, signature
from ..spec_identity import canonical_digest
from ..store import sha256_file
from .publication import DIRECTORY, rendered, stage_entry, stage_manifest


def _revision(previous, spec, request):
    """An edit freezes a complete new edition. Replacing a frozen obligation is explicit."""
    parent = previous and previous["publication_id"]
    old = (previous or {}).get("dependencies", {}).get("edition")
    if request is None:
        return old
    from ..ir.schema import FigureSpec

    if (not isinstance(request, dict) or set(request) - {"parent", "figures", "reason", "replace", "withdraw"}
            or not {"parent", "figures", "reason"} <= request.keys() or not isinstance(request["reason"], str)
            or not request["reason"].strip() or request["parent"] != parent
            or not isinstance(request["figures"], list) or not request["figures"]):
        raise ValueError("invalid_figure_revision")
    items = [FigureSpec.model_validate(i).model_dump(mode="json", exclude_none=True)
             for i in request["figures"]]
    new = obligations({"figures": items})
    before = obligations(old or spec)
    removed = sorted(before.keys() - new.keys())
    replaced = sorted(k for k in new.keys() & before.keys() if before[k] != new[k])
    if request.get("replace", []) != replaced or request.get("withdraw", []) != removed:
        raise ValueError("undeclared_figure_revision")
    return dict(parent=parent, figures=items, reason=request["reason"],
                removed=removed, added=sorted(new.keys() - before.keys()), replaced=replaced,
                withdrawn_frozen=sorted(obligations(spec).keys() - new.keys()))


def _archive(pub):
    """Keep the previous generation readable, without recursively copying earlier archives."""
    from ..security import atomic_copy_file, resolve_confined_path
    from .publication import stage_json

    previous = pub.previous
    if not previous:
        return
    prefix = DIRECTORY + "/versions/" + previous["publication_id"][:20] + "/"
    for row in previous["files"]:
        if row["role"] == "figure_history":
            continue
        old = row["rel_path"]
        name = prefix + Path(old).relative_to(DIRECTORY).as_posix()
        src = resolve_confined_path(pub.store.run_dir / old, [pub.store.run_dir], must_exist=True)
        dest = resolve_confined_path(pub.stage / name, [pub.stage])
        dest.parent.mkdir(exist_ok=True, parents=True)
        atomic_copy_file(src, dest)
        pub.add(name, "figure_history", expected_sha256=row["sha256"])
    stage_json(pub.store, pub, prefix + "publication.json", "figure_history", previous)


def read_figure_revision(store, publication_id):
    """Follow the committed ancestry. A file with the requested name alone proves nothing."""
    from ..security import resolve_confined_path
    from ..store._publication import verified_group

    row = verified_group(store, "figures")
    registered = {r["rel_path"]: r for r in store.list_artifacts() if not r["pruned"]}

    def verify(name, digest=None):
        item = registered.get(name)
        if not item or item["role"] != "figure_history" or (digest and item["sha256"] != digest):
            raise ValueError("figure_history_mismatch")
        path = resolve_confined_path(store.run_dir / name, [store.run_dir], must_exist=True)
        if sha256_file(path) != item["sha256"]:
            raise ValueError("figure_history_mismatch")
        return path

    while row and row.get("previous"):
        parent = row["previous"]
        prefix = DIRECTORY + "/versions/" + parent[:20] + "/"
        row = json.loads(verify(prefix + "publication.json").read_bytes())
        digest = canonical_digest({k: v for k, v in row.items() if k != "publication_id"})
        if row.get("publication_id") != parent or digest != parent or row.get("kind") != "figures":
            raise ValueError("figure_history_mismatch")
        if parent == publication_id:
            for item in row["files"]:
                if item["role"] != "figure_history":
                    name = Path(item["rel_path"]).relative_to(DIRECTORY).as_posix()
                    verify(prefix + name, item["sha256"])
            return row
    raise ValueError("figure_history_unavailable")


def _bind(store, pub, key, item, receipt, source, outcome, metadata):
    manifest = Path(outcome["manifest_path"])
    doc = json.loads(manifest.read_bytes())
    entry = doc["figures"][0]
    folder = manifest.parent
    recipe = json.loads((folder / entry["recipe_rel_path"]).read_bytes())
    from .measurements import verify
    verify(folder, entry, recipe)
    extras = dict(entry["supplement_sha256"])
    if entry.get("tiff_rel_path"):
        extras[entry["tiff_rel_path"]] = entry["tiff_sha256"]
    for name, expected in extras.items():
        from ..security import atomic_copy_file
        target = pub.stage / DIRECTORY / name
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_copy_file(folder / name, target)
        pub.add(DIRECTORY + "/" + name, "figure_supplement",
                producer="render_worker", expected_sha256=expected)
    for fmt, role in [("png", "image"), ("pdf", "pdf"), ("svg", "svg")]:
        if role + "_sha256" in entry and sha256_file(folder / (key + "." + fmt)) != entry[role + "_sha256"]:
            raise ValueError("figure_output_changed")
    intent = signature(item)
    if (doc["plan_sha256"] != outcome["plan_sha256"] or doc["plan_sha256"] != recipe["plan_sha256"]
            or sha256_file(manifest) != outcome["manifest_sha256"]
            or sha256_file(folder / entry["recipe_rel_path"]) != entry["recipe_sha256"]):
        raise ValueError("figure_basis_changed")
    recipe.update(metadata)
    recipe.update(figure_id=key, template=item.get("macro") or item.get("layout") or "panels",
                  source=source, case_sha256=receipt["cas_sha256"], solution_sha256=receipt["dat_sha256"],
                  intent_sha256=intent, resolved_backend=doc["backend"], print_qc=doc["print_qc"],
                  supplement_sha256=extras, data_sha256=doc["plan_sha256"],
                  preset=doc["print_qc"].get("preset", recipe.get("preset")),
                  execution_sha256=canonical_digest([intent, source, doc["plan_sha256"], doc["backend"],
                                                     doc["print_qc"], extras]))
    producer = "study" if pub.kind == "study" else "figure_render"
    bound = stage_entry(store, pub, recipe, producer=producer, png=Path(outcome["image_path"]),
                        qc=outcome["qc"])
    return bound, rendered(store, bound, recipe, outcome["qc"])


def render_set(store, pub, spec, receipt, source, key, template, preset, *, revision=None, backend="auto",
               **options):
    from .execute import execute
    from .offline import prepare
    from .solve_figures import legacy_plan

    edition = _revision(pub.previous, spec, revision)
    if edition:
        pub.dependencies["edition"] = edition
    planned = obligations(edition or spec)
    selected = planned.get(key)
    if not selected:
        # Unnamed old macros allowed a second labelled view. Never count that
        # view against (or substitute it for) the mandatory original.
        matches = [x for x in planned.values() if not x.get("figure_id")
                   and x.get("macro") == (template or "contour_2d")]
        if revision or len(matches) != 1:
            raise ValueError("unplanned_template_or_backend")
        selected = dict(matches[0], figure_id=key)
        figure_id(selected)
        planned[key] = selected
    if template and template != selected.get("macro"):
        raise ValueError("unplanned_template_or_backend")

    entries, results = [], {}
    for name, item in planned.items():
        engine = select_backend(item, backend if name == key else "auto")
        job = item.get("job")
        if job is not None:
            from ..ir.figure_intent import controlled_job
            controlled_job(job)
            if name == key and (options or preset and preset != job.get("publication", {}).get("preset", "sci-double-col")):
                raise ValueError("frozen_figure_style")
            plan, inputs, style = prepare(job, store.run_dir, backend=engine)
            extra = {"preset": style["preset"]}
        else:
            print_options = {**spec.get("figure_style", {}), **options}
            if preset:
                print_options["preset"] = preset
            print_options.setdefault("preset", "thesis-cn")
            plan, inputs, style, job, extra = legacy_plan(store, spec, receipt, item, print_options, engine)
        try:
            result = execute(plan, pub.stage, name, backend=engine, publication=style, inputs=inputs, document=job)
        except ValueError as exc:
            if str(exc) == "VIZ_SOURCE_DRIFT":
                raise ValueError("basis_changed") from exc
            raise
        bound, results[name] = _bind(store, pub, name, item, receipt, source, result, extra)
        entries.append(bound)
    _archive(pub)
    stage_manifest(store, pub, entries, replace_all=True)
    result = results[key]
    result["artifacts"] = pub.commit()
    result["rendered_figures"] = list(results)
    result["publication_id"] = store.get_kv("artifact_group:figures")["publication_id"]
    return result
