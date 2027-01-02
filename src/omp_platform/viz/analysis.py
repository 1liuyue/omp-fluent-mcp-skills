"""Question-first jobs shared by standalone, Run and Study execution."""

from __future__ import annotations

import math
import time
from typing import Literal, Annotated

import numpy as np
from pydantic import Field, StrictFloat, TypeAdapter, model_validator

from .vizspec import Frozen, Name, Positive, digest


class Observation(Frozen):
    run_id: Name
    observation_id: Name
    label: str = Field(min_length=1, max_length=42, pattern=r"^[^\r\n]+$")


Line = tuple[StrictFloat, StrictFloat, StrictFloat, StrictFloat]


class Question(Frozen):
    measurement_version: Literal[2] = 2
    field_id: Literal["temperature", "speed"]
    profile_m: Line | None = None
    window_m: Line | None = None
    range: tuple[StrictFloat, StrictFloat] | None = None

    @model_validator(mode="after")
    def geometry(self):
        if self.window_m:
            a, b, c, d = self.window_m
            if a >= b or c >= d:
                raise ValueError("VIZ_WINDOW")
            if self.profile_m:
                x, y, u, v = self.profile_m
                if not (a <= min(x, u) <= max(x, u) <= b and c <= min(y, v) <= max(y, v) <= d):
                    raise ValueError("VIZ_LINE_OUTSIDE_WINDOW")
        if self.range and self.range[0] >= self.range[1]:
            raise ValueError("VIZ_INVALID_RANGE")
        return self


class Comparison(Question):
    kind: Literal["hotspot_comparison"]
    field_id: Literal["temperature"] = "temperature"
    baseline: Observation
    candidate: Observation
    region_role: Name
    difference: Literal["candidate_minus_baseline"] = "candidate_minus_baseline"
    scopes: tuple[Literal["native", "common"], ...] = ("native", "common")
    products: tuple[Literal["main", "distribution", "transect", "direction"], ...] = ("main", "distribution")
    tolerance_k: Positive | None = None
    limit_degC: StrictFloat | None = None
    threshold_source: Name | None = None
    fixed_conditions: tuple[Name, ...] = ()
    design_variables: tuple[Name, ...] = ()

    @property
    def observations(self):
        return self.baseline, self.candidate

    @model_validator(mode="after")
    def check(self):
        if (
            len({(r.run_id, r.observation_id) for r in self.observations}) != 2
            or len({r.label.strip().casefold() for r in self.observations}) != 2
        ):
            raise ValueError("VIZ_DISTINCT_OBSERVATIONS")
        if self.scopes not in (("native", "common"), ("native",)):
            raise ValueError("VIZ_PAIRED_SCOPES_REQUIRED")
        if self.scopes == ("native",) and (
            self.limit_degC is not None or self.tolerance_k is not None or "direction" in self.products
        ):
            raise ValueError("VIZ_PAIRED_SCOPES_REQUIRED")
        if (
            not self.products
            or self.products[0] != "main"
            or len(set(self.products)) != len(self.products)
            or ("transect" in self.products) != bool(self.profile_m)
            or self.window_m
            and not self.profile_m
            and "direction" not in self.products
        ):
            raise ValueError("VIZ_PRODUCT_REQUIREMENTS")
        if (self.limit_degC is not None or self.tolerance_k is not None) and not self.threshold_source:
            raise ValueError("VIZ_THRESHOLD_SOURCE")
        paths = self.fixed_conditions + self.design_variables
        if len(set(paths)) != len(paths) or any(
            not all(k.split("."))
            or k.split(".")[0]
            not in ("boundaries", "physics", "materials", "execution", "topology", "source")
            for k in paths
        ):
            raise ValueError("VIZ_CONDITION_PATH")
        return self


class Reconstruction(Question):
    kind: Literal["reconstruction_effect"]
    source: Observation
    profile_m: Line
    reference_speed: Positive | None = None
    products: tuple[Literal["main"]] = ("main",)

    @property
    def observations(self):
        return (self.source,)

    @model_validator(mode="after")
    def check(self):
        if self.reference_speed and self.field_id != "speed":
            raise ValueError("VIZ_VECTOR_REQUIRED")
        return self


_parse = TypeAdapter(Annotated[Comparison | Reconstruction, Field(discriminator="kind")])


def resolve_job(job):
    """Only generate selectors here. No geometry or user text controls publication rights."""
    q = _parse.validate_python(job["analysis"])
    if any(not r.label.strip() for r in q.observations):
        raise ValueError("VIZ_MISSING_LABEL")
    sources = job.get("sources", {})
    fields = job.get("fields", {})
    if "vizspec" in job or set(job) - {"sources", "publication", "analysis", "fields"}:
        raise ValueError("VIZ_AMBIGUOUS_SOURCE")
    keys = {(k, o) for group in (sources, fields) for k, items in group.items() for o in items}
    if keys != {(r.run_id, r.observation_id) for r in q.observations}:
        raise ValueError("VIZ_UNBOUND_SELECTOR")
    panels = []
    for i, ob in enumerate(q.observations):
        source = sources.get(ob.run_id, {}).get(ob.observation_id, {})
        inline = fields.get(ob.run_id, {}).get(ob.observation_id, {}).get(q.field_id, {})
        unit = (
            source.get("output_unit") or inline.get("unit") or ("K" if q.field_id == "temperature" else "m/s")
        )
        if unit not in (("degC", "°C", "K") if q.field_id == "temperature" else ("m/s",)):
            raise ValueError("VIZ_UNIT_MISMATCH")
        ref = dict(run_id=ob.run_id, observation_id=ob.observation_id, field_id=q.field_id, unit=unit)
        style = dict(
            display="cell" if isinstance(q, Comparison) else "smooth",
            vectors=bool(getattr(q, "reference_speed", None)),
        )
        panels.append(
            dict(
                panel_id=f"source-{i}",
                slot=dict(row=i, col=0),
                renderer_id="contour_2d",
                sources=[ref],
                style=style,
                title=ob.label,
            )
        )
    return q, dict(
        layout=dict(rows=len(panels), cols=1, height_pt=214 * len(panels), width_pt=500), panels=panels
    )


def conditions(q, specs):
    """Only record digests for explicitly named paths inside verified snapshots."""
    result = {}
    if not isinstance(q, Comparison):
        return result
    for path in q.fixed_conditions + q.design_variables:
        hashes = []
        for member in q.observations:
            value = specs.get(member.run_id)
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if value is None:
                raise ValueError(f"VIZ_CONDITION_UNVERIFIED {path}")
            hashes.append(digest(value))
        fixed = path in q.fixed_conditions
        if fixed and hashes[0] != hashes[1]:
            raise ValueError(f"VIZ_CONDITION_MISMATCH {path}")
        result[path] = dict(fixed=fixed, hashes=hashes)
    return result


def profile_findings(rows, line):
    length = math.dist(line[:2], line[2:])
    gaps, flips = [], []
    end = 0.0
    for i, row in enumerate(rows):
        if row["start_m"] - end > 128 * np.finfo(float).eps * max(length, *map(abs, line)):
            gaps.append([end, row["start_m"]])
        end = row["end_m"]
        if row.get("raw_slope") is not None and row["raw_slope"] * row["display_slope"] < 0:
            flips.append([i - 1, i])
        v = row["same_center"]
        row["bias"] = None if v is None else v - row["original"]
    if length - end > length * 1.0e-12:
        gaps.append([end, length])
    valid = [i for i, r in enumerate(rows) if r["bias"] is not None]

    def peaks(col, indices):
        if not indices:
            return []
        maximum = max(rows[i][col] for i in indices)
        return [i for i in indices if rows[i][col] == maximum]

    raw = peaks("original", range(len(rows)))
    shown = peaks("same_center", valid)
    shift = None
    if len(raw) == len(shown) == 1 and len(valid) == len(rows):
        shift = rows[shown[0]]["distance_m"] - rows[raw[0]]["distance_m"]
    extreme = max((abs(rows[i]["bias"]) for i in valid), default=None)
    return dict(
        gaps_m=gaps,
        reversals=flips,
        peak_indices=raw,
        reconstructed_indices=shown,
        peak_shift_m=shift,
        raw_peak=rows[raw[0]]["original"],
        valid_centres=len(valid),
        at_peak=rows[raw[0]]["same_center"] if len(raw) == 1 else None,
        bias_min=min((rows[i]["bias"] for i in valid), default=None),
        bias_max=max((rows[i]["bias"] for i in valid), default=None),
        max_abs_indices=[i for i in valid if abs(rows[i]["bias"]) == extreme],
    )


def _process_peak_bytes():
    """OS high-water mark for this process, never an estimate of exclusive job usage."""
    import sys

    if sys.platform == "win32":
        import psutil

        try:
            return getattr(psutil.Process().memory_info(), "peak_wset", None)
        except (psutil.Error, OSError):
            return None
    if sys.platform in ("darwin", "linux"):
        import resource

        try:
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        except OSError:
            return None
        return peak if sys.platform == "darwin" else peak * 1024
    return None


def compute(plan, q, style, *, reverse=False, conditions_record=None):
    from .comparison import compare, selected, native_stats
    from .diagnostics import profile
    from .print_bundle import reconstructions

    started = time.perf_counter()
    data = [f.data for f in plan.fields]
    overlay = None
    recon, metadata = {}, {}
    stats = dict(
        kind=q.kind,
        products=list(q.products),
        profiles=[],
        interpretation="descriptive",
        labels=[s.label for s in q.observations],
        field_sha256=[f.sha256 for f in plan.fields],
    )
    stats.update(
        conditions=conditions_record or {},
        source_cells=[len(d.values) for d in data],
        coordinate_unit="m",
        phase_by_source=[d.phase for d in data],
        times_s=[d.time_s for d in data],
    )
    if isinstance(q, Comparison):
        if "common" in q.scopes:
            overlay = compare(
                *data, q.region_role, threshold_k=q.tolerance_k, limit_c=q.limit_degC, reverse=reverse
            )
            stats.update(overlay.stats)
            sides = overlay.sides
            stats["threshold_source"] = q.threshold_source
            stats["findings"] = []
            if stats["opposing_trends"]:
                stats["findings"].append("mean_and_p95_opposite")
            if stats["p95_difference"] < 0 and stats["fractions"]["warmer"] > 0.5:
                stats["findings"].append("lower_p95_majority_warmer")
            if any(stats["excluded_peaks"]):
                stats["findings"].append("native_peak_outside_intersection")
        else:
            sides = tuple(selected(d, q.region_role, native_only=True) for d in data)
            stats.update(
                native=[native_stats(side) for side in sides],
                unit="degC",
                comparison="native_only",
                conditions_verified=False,
            )
    else:
        sides = ()
        recon, metadata = reconstructions(plan, style, None)
        stats["reconstruction"] = "available" if recon else "unsupported"
        if q.reference_speed and not data[0].vectors:
            raise ValueError("VIZ_VECTOR_REQUIRED")
    rows = []
    if q.profile_m:
        for i, field in enumerate(data):
            if field.association != "cell":
                raise ValueError("VIZ_ORIGINAL_REQUIRED")
            line = profile(field, q.profile_m, recon.get(f"source-{i}"))
            if sides and field.unit == "K":
                for row in line:
                    row["original"] -= 273.15
            result = profile_findings(line, q.profile_m)
            if sides:
                p = np.asarray(q.profile_m).reshape(2, 2)
                v = p[1] - p[0]

                def distance(peak, p=p, v=v):
                    t = np.clip(np.dot(peak["xy_m"] - p[0], v) / np.dot(v, v), 0.0, 1.0)
                    return float(np.linalg.norm(p[0] + t * v - peak["xy_m"]))

                result["peak_offsets_m"] = [distance(pk) for pk in stats["native"][i]["peaks"]]
            rows.append(line)
            stats["profiles"].append(result)
    values = [np.asarray(d.values) - (273.15 if sides and d.unit == "K" else 0.0) for d in data]
    low, high = min(float(v.min()) for v in values), max(float(v.max()) for v in values)
    if q.range and (q.range[0] > low or q.range[1] < high):
        raise ValueError("VIZ_RANGE_CLIPS_SOURCE")
    stats["range"] = list(q.range or ((low, high) if high > low else (low - 0.5, high + 0.5)))
    stats["resource_estimate"] = dict(
        uncompressed_pairs_numeric_bytes=64 * stats.get("pieces", 0),
        raw_values_bytes=8 * sum(stats["source_cells"]),
    )
    stats["analysis_sha256"] = digest([q.model_dump(), stats])
    return dict(
        resources=dict(
            analysis_elapsed_s=time.perf_counter() - started,
            process_peak_rss_bytes=_process_peak_bytes(),
            candidate_pairs=overlay.candidate_pairs if overlay else None,
        ),
        question=q,
        overlay=overlay,
        sides=sides,
        stats=stats,
        rows=rows,
        recon=recon,
        metadata=metadata,
        values=values,
    )
