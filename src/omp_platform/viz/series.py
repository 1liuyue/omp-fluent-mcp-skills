"""Bounded, explicit offline figure jobs and physical-time animations."""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from ..security import resolve_confined_path
from ..store import sha256_file
from .execute import execute
from .offline import prepare
from .renderer import _FIGURE_ID_RE
from .vizspec import digest


def _animation(frames, times, out):
    from PIL import ImageDraw, ImageFont

    target = resolve_confined_path("animation.gif", [out.resolve()])
    if target.exists():
        raise FileExistsError(target)
    spans = [b - a for a, b in itertools.pairwise(times)]
    durations = [max(10, round(200 * dt / min(spans) / 10) * 10) for dt in [*spans, spans[-1]]]
    if max(durations) > 655350:
        raise ValueError("VIZ_TIME_RATIO")
    images = []
    for row, t in zip(frames, times, strict=True):
        if sha256_file(Path(row["image_path"])) != row["image_sha256"]:
            raise ValueError("VIZ_SOURCE_DRIFT")
        with Image.open(row["image_path"]) as image:
            image.thumbnail((1024, 768), Image.Resampling.LANCZOS)
            frame = Image.new("RGB", (image.width, image.height + 30), "white")
            frame.paste(image, (0, 30))
            ImageDraw.Draw(frame).text(
                (10, 4), f"t = {t} s", font=ImageFont.load_default(size=17), fill="black"
            )
            images.append(frame.quantize(colors=256))
    with TemporaryDirectory(dir=out) as tmp:
        path = resolve_confined_path("frames.gif", [tmp])
        images[0].save(path, save_all=True, append_images=images[1:], loop=0, duration=durations, disposal=2)
        with Image.open(path) as result:
            if result.n_frames != len(images):
                raise ValueError("VIZ_FRAME_COUNT")
            for i in range(len(images)):
                result.seek(i)
                result.load()
        path.rename(target)
    return {"path": str(target), "sha256": sha256_file(target), "times_s": times, "duration_ms": durations}


def _frame_key(plan, records, style):
    times = {r.get("time_s") for r in records}
    if len(times) != 1 or None in times:
        raise ValueError("VIZ_FRAME_TIME")
    if not plan.scales or any(b.group is None for b in plan.boxes):
        raise ValueError("VIZ_SPATIAL_SERIES_REQUIRED")
    return times.pop(), digest(
        {
            "layout": plan.spec.layout.model_dump(),
            "publication": style,
            "views": [
                (p.renderer_id, p.style.model_dump(), p.slot.model_dump(), p.colorbar_group, p.title)
                for p in plan.spec.panels
            ],
            "groups": [g.model_dump() for g in plan.spec.colorbar_groups],
            "fields": [
                (r["ref"]["field_id"], r["ref"].get("component"), r.get("phase"), r.get("zone"))
                for r in records
            ],
            "geometry": [
                (
                    f.data.points_m,
                    f.data.faces,
                    f.data.normal,
                    f.data.paths,
                    f.data.association,
                    f.data.continuous,
                )
                for f in plan.fields
            ],
            "scales": [(s.group_id, s.unit, s.colormap, s.scale) for s in plan.scales],
        }
    )


def batch(document, base, out, *, check, backend):
    jobs, animate = document["batch"], document.get("animation", False)
    if (
        not isinstance(jobs, list)
        or not 1 <= len(jobs) <= 128
        or type(animate) is not bool
        or (animate and len(jobs) < 2)
        or set(document) - {"batch", "animation", "publication"}
    ):
        raise ValueError("VIZ_BATCH_INVALID")
    ids = [row["figure_id"] for row in jobs]
    if len({key.casefold() for key in ids}) != len(ids) or any(
        not _FIGURE_ID_RE.fullmatch(key) or ".." in key for key in ids
    ):
        raise ValueError("invalid_figure_id")
    if not check:
        out.mkdir(parents=True, exist_ok=True)
    results, times, limits, anchors = [], [], {}, {}
    first = None
    vector_limits = {}
    for key, row in zip(ids, jobs):
        job = {k: v for k, v in row.items() if k != "figure_id"}
        if "publication" in document:
            job.setdefault("publication", document["publication"])
        try:
            plan, inputs, style = prepare(job, base, backend=backend)
            if animate and hasattr(inputs,"analysis"):
                raise ValueError("VIZ_ANALYSIS_STATIC_PRODUCTS")
            if animate:
                from .layers import vector_maxima
                for group, peak in vector_maxima(plan).items():
                    vector_limits[group] = max(peak, vector_limits.get(group, 0.))
                t, view = _frame_key(plan, inputs.records, style)
                if times and t <= times[-1]:
                    raise ValueError("VIZ_FRAME_TIME")
                if first and first != view:
                    raise ValueError("VIZ_FRAME_GEOMETRY")
                first = view
                times.append(t)
                for scale in plan.scales:
                    low, high = limits.get(scale.group_id, scale.bounds)
                    limits[scale.group_id] = (min(low, scale.bounds[0]), max(high, scale.bounds[1]))
                anchors[key] = (job, plan.plan_sha256, inputs.paths)
            if check or animate:
                result = {"status": "checked", "sources": inputs.records, "image_rendered": False}
                if hasattr(inputs,"analysis"):
                    result["analysis"] = inputs.analysis["stats"]
                    result["analysis_resources"] = inputs.analysis["resources"]
                    result["product_pages"] = inputs.product_pages
            else:
                result = execute(
                    plan, out, key, backend=backend, publication=style, inputs=inputs, document=job
                )
            results.append(dict(result, figure_id=key))
        except (
            ValueError,
            OSError,
            LookupError,
            TypeError,
            RuntimeError,
            ArithmeticError,
            ImportError,
        ) as exc:
            if str(exc) in ("VIZ_FRAME_TIME", "VIZ_FRAME_GEOMETRY"):
                raise
            results.append(_failure(key, exc))
    if animate and not check:
        for i, key in enumerate(ids):
            if key not in anchors:
                continue
            job, anchor, hashes = anchors[key]
            try:
                plan, inputs, style = prepare(job, base, backend=backend)
                if anchor != plan.plan_sha256 or hashes != inputs.paths:
                    raise ValueError("VIZ_SOURCE_DRIFT")
                scales = tuple(s.model_copy(update={"bounds": limits[s.group_id]}) for s in plan.scales)
                plan = plan.model_copy(update={"scales": scales})
                plan = plan.model_copy(
                    update={"plan_sha256": digest(plan.model_dump(exclude={"plan_sha256"}))}
                )
                result = execute(
                    plan, out, key, backend=backend, publication=style, inputs=inputs, document=job,
                    vector_limits=vector_limits
                )
                results[i] = dict(result, figure_id=key)
            except (
                ValueError,
                OSError,
                LookupError,
                TypeError,
                RuntimeError,
                ArithmeticError,
                ImportError,
            ) as exc:
                results[i] = _failure(key, exc)
    failures = sum(r["status"] == "failed" for r in results)
    status = "checked" if check else "rendered"
    summary = {
        "status": ("failed" if failures == len(ids) else "partial") if failures else status,
        "delivery_eligible": False,
        "jobs": results,
        "failed": failures,
    }
    if animate and not check and not failures:
        try:
            summary["animation"] = _animation(results, times, out)
        except (ValueError, OSError, ArithmeticError) as exc:
            summary.update(status="partial", animation=_failure("animation", exc))
    return summary, summary["status"] == status


def _failure(key, exc):
    code = (
        str(exc)
        if isinstance(exc, ValueError) and re.fullmatch(r"[a-zA-Z0-9_]+", str(exc))
        else type(exc).__name__
    )
    return {"figure_id": key, "status": "failed", "reason": code, "image_rendered": False}
