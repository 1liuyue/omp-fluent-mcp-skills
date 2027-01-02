"""Stable intent identity; no renderer imports when inspecting historical snapshots."""
from __future__ import annotations

import re

from ..spec_identity import canonical_digest


def figure_id(item):
    key = item.get("figure_id") or item.get("macro") or item.get("layout")
    if not key or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", key) or ".." in key or key.startswith("explore-"):
        raise ValueError("invalid_figure_id")
    return key


def obligations(spec):
    items = spec.get("figures", [])
    ids = [figure_id(item) for item in items]
    if len(set(key.casefold() for key in ids)) != len(items):
        raise ValueError("duplicate_figure_id")
    products = {key.casefold() for key in ids}
    for key,item in zip(ids,items):
        job = item.get("job")
        if isinstance(job,dict) and isinstance(job.get("analysis"),dict):
            # In the shared publication folder a child product owns its full stem.
            for role in ("", ".distribution", ".transect", ".direction"):
                for page in ("", ".part-2"):
                    for variant in ("", "-gray", "-deuteranopia"):
                        suffix=role+page+variant
                        if suffix and (key+suffix).casefold() in products:
                            raise ValueError("duplicate_product_id")
    return dict(zip(ids, items))


def signature(item):
    return canonical_digest({"figure_id": figure_id(item), "intent": item})


def backend_policy(item):
    order = item.get("backend_order")
    if order is None:
        return None
    if (item.get("backend", "auto") != "auto" or not isinstance(order, list) or not order
            or any(name not in ("matplotlib", "pyvista", "paraview") for name in order)
            or len(set(order)) != len(order)):
        raise ValueError("VIZ_INVALID_BACKEND_ORDER")
    return order


def select_backend(item, override="auto"):
    """Only discovery can skip an explicitly listed candidate. Never hide a render failure."""
    order = backend_policy(item)
    chosen = item.get("backend") or "auto"
    if override != "auto":
        if chosen not in ("auto", override) or order and override not in order:
            raise ValueError("unplanned_template_or_backend")
        return override
    if order is None:
        return None if chosen == "auto" else chosen
    from ..viz.renderer import detect_render_backends
    available = detect_render_backends()
    for engine in order:
        if available.get(engine) == "available":
            return None if engine == "matplotlib" else engine
    raise ValueError("VIZ_BACKEND_UNAVAILABLE")


def controlled_job(job, *, members=None):
    """Only allow CFF selectors on the current verified solution. No paths or embedded data."""
    from ..viz.macros import normalize_figure
    from ..viz.print_bundle import PrintOptions
    from ..post.figure_source import CffSource

    if (set(job) - {"sources", "vizspec", "publication", "analysis"} or
            sum(isinstance(job.get(k), dict) for k in ("analysis", "vizspec")) != 1):
        raise ValueError("VIZ_CONTROLLED_JOB")
    sources = job.get("sources")
    allowed = {"self"} if members is None else set(members)
    if not sources or not isinstance(sources, dict) or not sources.keys() <= allowed:
        raise ValueError("VIZ_CONTROLLED_SOURCE")
    for observations in sources.values():
        if not observations or not isinstance(observations, dict):
            raise ValueError("VIZ_CONTROLLED_SOURCE")
        for source in observations.values():
            if not isinstance(source, dict) or source.get("run") != "." or "case" in source:
                raise ValueError("VIZ_CONTROLLED_SOURCE")
            CffSource.model_validate(source)
    if "analysis" in job:
        from ..viz.analysis import resolve_job
        _, raw = resolve_job(job)
        spec = normalize_figure(raw)
    else:
        spec = normalize_figure(job["vizspec"])
    if spec.reference_overlays:
        raise ValueError("VIZ_UNVERIFIED_OVERLAY")
    for p in spec.panels:
        for src in p.sources:
            for ref in ((src.lhs, src.rhs) if src.kind == "difference" else (src,)):
                if ref.run_id not in sources or ref.observation_id not in sources[ref.run_id]:
                    raise ValueError("VIZ_UNBOUND_SELECTOR")
    options = PrintOptions.model_validate(job.get("publication", {}))
    if "analysis" in job and (options.purpose or options.distribution_regions or options.composition):
        raise ValueError("VIZ_AMBIGUOUS_COMPOSITION")
    if options.purpose:
        from ..viz.composition import validate_question
        validate_question(spec, options.purpose)
    return spec
