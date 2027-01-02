"""Quantitative statements bound to the actual panel, independent of print layout."""
from __future__ import annotations

import csv
import json
import math
import zlib
from itertools import groupby

import numpy as np

VERSION = 1


def require(ok, context):
    if not ok:
        raise ValueError(f"VIZ_EVIDENCE_MISMATCH {context}")


def save_grid(path, view):
    # Preserve the pre-colour array with its mask. Never decode an RGB screenshot.
    values = np.asarray(view.data, dtype="<f8").copy()
    mask = np.ma.getmaskarray(view)
    values[mask] = 0
    path.write_bytes(zlib.compress(np.packbits(mask).tobytes() + values.tobytes(), 3))


def read_grid(path, info):
    h, w = info["shape"]
    require(0 < h <= 16384 and 0 < w <= 16384 and h*w <= 16777216, "grid shape")
    n = (h*w+7)//8
    length = n+8*h*w
    decoder = zlib.decompressobj()
    raw = decoder.decompress(path.read_bytes(), length+1)
    require(decoder.eof and not decoder.unused_data and len(raw) == length, "grid encoding")
    mask = np.unpackbits(np.frombuffer(raw, "u1", count=n), count=h*w).reshape(h, w)
    a = np.ma.array(np.frombuffer(raw, "<f8", offset=n).reshape(h, w), mask=mask)
    require(a.count() == info["valid_count"] > 0 and np.isfinite(a.compressed()).all(), "grid validity")
    for label, locate in (("minimum", np.ma.argmin), ("maximum", np.ma.argmax)):
        point = info[label]
        ij = np.unravel_index(locate(a), a.shape)
        expected = np.array(info["origin_m"]) + np.array(info["grid_spacing_m"])*ij[::-1]
        require(point["index_yx"] == list(ij) and point["value"] == float(a[ij])
                and np.allclose(point["position_m"], expected, atol=1e-14, rtol=1e-12), label)
    return a


def field_label(ref):
    if ref["kind"] == "difference":
        return field_label(ref["lhs"]) + " − " + field_label(ref["rhs"])
    return f"{ref['run_id']} {ref['field_id']}" + (" " + ref["component"] if ref.get("component") else "")


def definitions(plan):
    """Store identifiers and selectors, never a pre-computed caption or extrema."""
    definitions = []
    for i, panel in enumerate(plan.spec.panels):
        fields = [(j, f) for j, f in enumerate(plan.fields) if f.panel_id == panel.panel_id]
        for seq, ((index, f), ref) in enumerate(zip(fields, panel.sources, strict=True)):
            definitions.append(dict(panel_id=panel.panel_id, panel_index=i, series_id=seq,
                                    column=index, count=len(f.data.values), unit=f.data.unit,
                                    field_sha256=f.sha256, source=ref.model_dump(mode="json"),
                                    regions=f.data.regions, region_roles=f.data.region_roles,
                                    threshold=panel.style.threshold, mark_peak=panel.style.mark_peak,
                                    vectors=panel.style.vectors, scale_bar_m=panel.style.scale_bar_m,
                                    source_case=f.data.source_case, phase=f.data.phase, time_s=f.data.time_s,
                                    renderer=panel.renderer_id, window_m=panel.style.window_m,
                                    line_m=panel.style.profile_m, normal=f.data.normal))
    return definitions


def make_series(spec, values, profile, grid):
    panel = spec["panel_id"]
    key = f"{panel}/{spec['series_id']}"
    rows = []

    def add(name, support, sample, **details):
        rows.append(dict(measurement_id=f"{key}/{name}", support=support,
                         value=float(sample), unit=spec["unit"], **details))

    def extremes(name, support, array):
        a = np.ma.masked_invalid(np.asarray(array, float))
        if not a.count():
            return
        for stat, choose in (("min", np.ma.argmin), ("max", np.ma.argmax)):
            j = int(choose(a))
            add(name+"_"+stat, support, a[j], index=j, ties=int(np.ma.sum(a == a[j])),
                valid_count=int(a.count()), selection="first")

    extremes("source", "source", values)
    if profile is not None:
        for col in ("original", "same_center", "at_midpoint"):
            extremes(col, "profile."+col, [r[col] for r in profile])
        j = max(range(len(profile)), key=lambda k: profile[k]["original"])
        peak = profile[j]
        if peak["same_center"] is not None:
            add("paired", "profile.same_center_at_raw_peak", peak["same_center"], index=j,
                cell=peak["cell"], position_m=[peak["x_m"], peak["y_m"]])
    if grid is not None:
        for stat in ("minimum", "maximum"):
            point = grid[stat]
            add("grid_"+stat, "visible_grid", point["value"], index_yx=point["index_yx"],
                position_m=point["position_m"], valid_count=grid["valid_count"])
    return dict(panel_id=panel, series_id=spec["series_id"], measurements=rows)


def captions(defs, series):
    zh, en, refs = [], [], []
    for spec, row in zip(defs, series, strict=True):
        numbers = {m["measurement_id"].rsplit("/", 1)[1]: m for m in row["measurements"]}
        used = []

        def show(name):
            item = numbers[name]
            used.append(item["measurement_id"])
            return format(item["value"], ".6g")

        unit = spec["unit"].replace("degC", "°C").replace("delta_°C", "K")
        title = f"({chr(97+spec['panel_index'])}) {field_label(spec['source'])}"
        if spec["renderer"] == "cell_profile":
            peak = show("original_max")
            cn, eng = f"测线原始峰值 {peak} {unit}", f"raw transect peak {peak} {unit}"
            if "paired" in numbers:
                paired = show("paired")
                cn += f"，该中心重建值 {paired} {unit}"
                eng += f", reconstruction at that centre {paired} {unit}"
            if "same_center_max" in numbers:
                peak = show("same_center_max")
                cn += f"，相交单元中心重建最大值 {peak} {unit}"
                eng += f", maximum across reconstructed cell centres {peak} {unit}"
        elif "grid_maximum" in numbers:
            peak = show("grid_maximum")
            cn, eng = f"可见网格采样最大值 {peak} {unit}", f"visible display-grid maximum {peak} {unit}"
        else:
            lo, hi = show("source_min"), show("source_max")
            cn, eng = f"完整选区原值范围 {lo} 至 {hi} {unit}", f"full source range {lo} to {hi} {unit}"
        if spec["mark_peak"]:
            raw = show("source_max")
            cn += f"。圆圈标出选区原始峰值 {raw} {unit}"
            eng += f". The circle marks the raw maximum of {raw} {unit} over the selected domain"
            if spec["line_m"] and spec.get("distinct_peak"):
                cn += "，菱形表示不重合的测线峰值"
                eng += ". A diamond marks the distinct transect peak"
        if spec["vectors"]:
            cn += "。箭头表示面内速度"
            eng += ". Arrows indicate in-plane velocity"
        if spec["renderer"] == "cell_profile" and len(spec["regions"]) > 1:
            labels = ", ".join(f"R{i+1} = {name}" for i, (name, _) in enumerate(spec["regions"]))
            cn += "。分区 " + labels
            eng += ". Regions " + labels
        zh.append(f"{title}，{cn}。")
        en.append(f"{title}, {eng}.")
        refs.append(dict(panel_id=row["panel_id"], series_id=row["series_id"], measurements=used))
    if any(d["renderer"] == "cell_profile" for d in defs):
        zh.append("水平段表示原始交段。如有重建曲线，曲线取交段中点，同点比较取单元重心。不同区域分段显示。")
        en.append("Horizontal segments denote cell intersections. Where available, reconstruction curves use "
                  "segment midpoints and paired values use centroids. Regions are shown separately.")
    return " ".join(zh)+"\n\n"+" ".join(en)+"\n", refs


def write_evidence(plan, stage, key, doc, specs):
    series = []
    for spec in specs:
        pid = spec["panel_id"]
        field = plan.fields[spec["column"]]
        grid = doc["layers"].get(pid, {}).get("display_grid")
        series.append(make_series(spec, field.data.values, doc["profiles"].get(pid), grid))
    caption, refs = captions(specs, series)
    evidence = dict(version=VERSION, figure_id=key, plan_sha256=plan.plan_sha256,
                    definitions=specs, series=series, caption_refs=refs)
    (stage/f"{key}.measurements.json").write_text(json.dumps(evidence, allow_nan=False), encoding="utf8")
    (stage/f"{key}.caption.md").write_text(caption, encoding="utf8", newline="\n")


def verify_profile(rows, spec):
    """Recompute geometry and signed differences, including changes in gradient direction."""
    a, b, c, d = spec["line_m"]
    length = math.hypot(c-a, d-b)
    tol = 128*np.finfo(float).eps*max(length, abs(a), abs(b), abs(c), abs(d))
    previous = None
    for row in rows:
        begin, end = row["start_m"], row["end_m"]
        location = ((row["x_m"]-a)*(c-a)+(row["y_m"]-b)*(d-b))/length
        require(-tol <= begin < end <= length+tol and
                math.isclose(location, row["distance_m"], abs_tol=tol, rel_tol=1e-12), "transect position")
        if previous is not None:
            gap = begin - previous["end_m"]
            split = gap > tol or row["region"] != previous["region"]
            require(gap >= -tol and row["segment_start"] == split, "transect continuity")
            if not split and previous["same_center"] is not None and row["same_center"] is not None:
                dx = row["distance_m"]-previous["distance_m"]
                for name, col in (("raw", "original"), ("display", "same_center")):
                    dy = row[col]-previous[col]
                    require(row[name+"_step"] == dy and row[name+"_slope"] == (
                        dy/dx if dx > tol else None), "signed transect difference")
                delta = row["raw_step"]
                threshold = 128*np.finfo(float).eps*max(abs(row["original"]), abs(previous["original"]))
                ratio = 1-abs(row["display_step"]/delta) if abs(delta)>threshold else None
                require(row["attenuation"] == ratio, "transect attenuation")
        else:
            require(row["segment_start"], "transect origin")
        previous = row


def verify_printed_pairs(base, entry, pairs):
    if not pairs:
        return
    import pymupdf
    from ..security import resolve_confined_path
    for page, labels in pairs.items():
        filename = (entry["figure_id"]+f".part-{page+1}.pdf" if page else entry["pdf_rel_path"])
        path = resolve_confined_path(base/filename, [base], must_exist=True)
        try:
            with pymupdf.open(path) as doc:
                printed = " ".join(doc[0].get_text().split()).replace("−", "-")
        except (RuntimeError, pymupdf.FileDataError) as exc:
            raise ValueError("VIZ_PDF_READBACK") from exc
        for label in labels:
            require(label in printed, "printed profile label")
            printed = printed.replace(label, "", 1)


def verify(base, entry, recipe):
    """Read original numeric columns and actual grid bytes, independently of caption references."""
    if ("analysis" in (recipe.get("request") or {}) or "products" in recipe or "products" in entry
            or entry["figure_id"]+".support.zlib" in entry.get("supplement_sha256",{})
            or entry.get("measurement_version") == 2):
        from .products import verify_products
        return verify_products(base, entry, recipe)
    from ..security import resolve_confined_path
    key = entry["figure_id"]
    require(recipe.get("measurement_version") == entry.get("measurement_version") == VERSION, "measurement version")
    specs = recipe["measurement_definitions"]

    def file(suffix):
        name = key + suffix
        require(name in entry["supplement_sha256"], name)
        return resolve_confined_path(base/name, [base], must_exist=True)

    evidence = json.loads(file(".measurements.json").read_bytes())
    diag = json.loads(file(".diagnostics.json").read_bytes())
    require(bool(specs) and all(s["column"] == i for i, s in enumerate(specs)), "invalid definitions")
    require(evidence["version"] == VERSION and evidence["figure_id"] == key and
            evidence["plan_sha256"] == recipe["plan_sha256"] and
            evidence["definitions"] == specs and len(evidence["series"]) == len(specs), "source binding")
    sheets = recipe.get("sheets", [])
    if sheets:
        require([pid for ids in sheets for pid in ids] ==
                [s["panel_id"] for s in specs if not s["series_id"]], "page order")
        for i in range(2, len(sheets)+1):
            for ext in recipe["sheet_formats"]:
                file(f".part-{i}.{ext}")
    pairs = {}
    weights = {}
    for index, stem in enumerate(recipe.get("distributions", [])):
        require(stem == f"{key}.distribution-{index}", "distribution id")
        name = f".distribution-{index}"
        file(name+".pdf")
        file(name+".png")
        curves = json.loads(file(name+".json").read_bytes())["curves"]
        with file(name+".csv").open(encoding="utf-8-sig", newline="") as handle:
            groups = groupby(csv.DictReader(handle), lambda r: (int(r["column"]), r["scope"]))
            for curve, (identity, rows) in zip(curves, groups, strict=True):
                require(identity == (curve["column"], curve["scope"]), "regional column")
                areas = []
                for j, r in enumerate(rows, curve["offset"]):
                    require(int(r["index"]) == j, "regional index")
                    areas.append(float(r["area_m2"]))
                weights.setdefault(identity[0], []).append((curve, areas))
    with file(".csv").open(encoding="utf-8-sig", newline="") as handle:
        source = csv.reader(handle)
        header = next(source)
        require(header[:3] == ["panel", "series", "index"] and header[8:10] == ["value", "unit"], "columns")
        groups = groupby(source, lambda r: int(r[1]))
        for spec, (index, group), claimed in zip(specs, groups, evidence["series"], strict=True):
            pid = spec["panel_id"]
            require(index == spec["column"], pid)
            profile = diag["profiles"].get(pid)
            grid = diag["layers"].get(pid, {}).get("display_grid")
            cells = {row["cell"]: row for row in profile or []}
            vals, areas, regions = [], [], []
            for j, row in enumerate(group):
                require(row[0] == pid and int(row[2]) == j and row[9] == spec["unit"], pid)
                v = float(row[8])
                require(math.isfinite(v), pid)
                vals.append(v)
                if index in weights:
                    areas.append(float(row[16]) if row[16] else None)
                    regions.append(row[14])
                if j in cells:
                    r = cells[j]
                    require(v == r["original"] and row[14] == (r["region"] or ""), pid+" profile source")
            require(len(vals) == spec["count"] and len(vals) > 0, pid)
            for curve, weight in weights.pop(index, []):
                from .distributions import distribution
                start = curve["offset"]
                cut = slice(start, start+len(weight))
                require(set(regions[cut]) == {curve["region"]} and
                        regions.count(curve["region"]) == len(weight), "region identity")
                if all(a is not None for a in areas[cut]):
                    native = np.array(areas[cut])
                    require(np.all(np.asarray(weight) <= native*(1+1e-8)), "common coverage")
                    if curve["scope"] == "native":
                        require(np.allclose(weight, native, atol=0, rtol=1e-8), "native weights")
                    require(math.isclose(curve["coverage"], sum(weight)/sum(native), rel_tol=1e-8), "coverage")
                stats, _, _ = distribution(vals[cut], weight)
                require(all(curve[k] == v for k, v in stats.items()), "regional statistics")
            i = spec["panel_index"]
            if spec["renderer"] == "cell_profile":
                require(profile and min(cells) >= 0 and max(cells) < len(vals), pid+" profile")
                verify_profile(profile, spec)
                peak = max(profile, key=lambda row: row["original"])
                if peak["same_center"] is not None:
                    page = next((j for j, ids in enumerate(sheets) if pid in ids), 0)
                    pairs.setdefault(page, []).append(f"Raw {peak['original']:.4g} At centre {peak['same_center']:.4g}")
                with file(f".profile-{i}.csv").open(encoding="utf-8-sig", newline="") as handle2:
                    for r, actual in zip(profile, csv.DictReader(handle2), strict=True):
                        require(all(actual[k] == ("" if value is None else str(value))
                                    for k, value in r.items()), pid+" transect")
            if grid:
                read_grid(file(f".grid-{i}.bin"), grid)
            expected = make_series(spec, vals, profile, grid)
            require(claimed == expected, pid+" measurements")
            for m in claimed["measurements"]:
                if m["support"] == "visible_grid":
                    continue
                column = m["support"].split(".")[-1]
                if column == "same_center_at_raw_peak":
                    require(profile[m["index"]]["original"] == max(r["original"] for r in profile), pid)
                    continue
                samples = vals if column == "source" else [r[column] for r in profile if r[column] is not None]
                op = min if m["measurement_id"].endswith("_min") else max
                require(op(samples) == m["value"], m["measurement_id"])
    verify_printed_pairs(base, entry, pairs)
    require(not weights, "unknown column")
    caption, refs = captions(specs, evidence["series"])
    require(refs == evidence["caption_refs"], "caption references")
    require(file(".caption.md").read_text(encoding="utf8") == caption, "caption text")
