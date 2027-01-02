"""Version 2 analysis products and independent portable evidence replay."""

from __future__ import annotations

import csv
import json
import math
import zlib

import numpy as np

from ..security import resolve_confined_path
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT
from .analysis import compute, resolve_job
from .measurements import require
from .vizspec import RenderPlan, digest


def _save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf8")


def _tables(bundle):
    overlay = bundle["overlay"]
    if overlay:
        a, b = overlay.sides

        def records():
            yield (
                "left",
                "right",
                "source_a",
                "source_b",
                "area_m2",
                "baseline_degC",
                "candidate_degC",
                "delta_K",
            )
            for i, j, w, v in zip(overlay.left, overlay.right, overlay.area, overlay.delta, strict=True):
                yield (i + a.start, j + b.start, a.ids[i], b.ids[j], w, a.values[i], b.values[j], v)

        yield ".pairs.csv", records()
    if bundle["sides"]:

        def ecdf():
            from .distributions import distribution
            import shapely as sh

            yield ("side", "scope", "temperature_degC", "cumulative_area_fraction")
            for n, side in enumerate(bundle["sides"]):
                supports = [("native", sh.area(side.polygons))]
                if overlay:
                    idx = (overlay.left, overlay.right)[n]
                    supports.append(("common", np.bincount(idx, overlay.area, minlength=len(side.values))))
                for scope, weights in supports:
                    _, x, f = distribution(side.values, weights)
                    yield from ((n, scope, v, p) for v, p in zip(x, f))

        yield ".ecdf.csv", ecdf()
    for i, rows in enumerate(bundle["rows"]):

        def line(rows=rows):
            cols = sorted(set().union(*(r.keys() for r in rows)))
            yield cols
            yield from ([r.get(k) for k in cols] for r in rows)

        yield f".profile-{i}.csv", line()


def _raw_table(plan):
    yield ("series", "cell", "source_index", "region", "value", "unit")
    for index, f in enumerate(plan.fields):
        d = f.data
        zones = (name for name, count in d.regions for _ in range(count))
        for j, v in enumerate(d.values):
            yield (index, j, d.source_indices[j] if d.source_indices else j, next(zones, ""), v, d.unit)


def _stem(key, role):
    return key if role == "main" else key + "." + role


def _caption(bundle, role, language):
    s = bundle["stats"]
    q = bundle["question"]
    zh = language == "zh"
    if bundle["sides"] and not bundle["overlay"]:
        areas = ", ".join(
            f"{name} {row['area_m2'] * 1e6:.6g} mm²" for name, row in zip(s["labels"], s["native"])
        )
        note = {
            "main": "Raw cells and native peaks",
            "distribution": "Cumulative fraction of each native area at or below T",
            "transect": "Raw cells along S1–S2",
        }[role]
        if zh:
            note = {
                "main": "原始单元与各自峰值",
                "distribution": "温度不高于横轴值的面积占各自区域的比例",
                "transect": "沿 S1 至 S2 的原始单元值",
            }[role]
        return f"{note}. {areas}. " + (
            "仅统计自身区域，未比较共同域。" if zh else "Native areas only. No paired comparison was made."
        )
    if bundle["overlay"]:
        a, b = s["labels"]
        n, m = s["native"]
        x, y = s["common"]
        excluded = ", ".join(label for label, flag in zip((a, b), s["excluded_peaks"]) if flag)
        lead = (
            f"{a} 与 {b} 的 {q.region_role} 区域。各自面积 {n['area_m2'] * 1e6:.2f} 和 "
            f"{m['area_m2'] * 1e6:.2f} mm²。共同面积 {s['area_m2'] * 1e6:.2f} mm²，"
            f"覆盖率 {x['coverage']:.2%} 和 {y['coverage']:.2%}。"
            if zh
            else f"{a} and {b}, {q.region_role}. Native areas are {n['area_m2'] * 1e6:.2f} "
            f"and {m['area_m2'] * 1e6:.2f} mm². The common area of {s['area_m2'] * 1e6:.2f} mm² "
            f"covers {x['coverage']:.2%} and {y['coverage']:.2%}, respectively. "
        )
        if role == "main":
            body = (
                f"(a–b) 原始场及区域最高温。(c) 共同区域温差 {b} − {a}，独有区不参与相减。"
                f"(d) 平均温差 {s['mean_delta']:+.2f} K，两侧 P95 之差 {s['p95_difference']:+.2f} K，"
                f"升温面积占 {s['fractions']['warmer']:.2%}。"
                if zh
                else f"(a–b) Original cells and regional peaks. (c) {b} − {a} on the intersection only. "
                f"(d) The area-weighted mean differs by {s['mean_delta']:+.2f} K and the two P95 values "
                f"by {s['p95_difference']:+.2f} K. {s['fractions']['warmer']:.2%} of the common area is warmer in {b}. "
            )
        elif role == "direction":
            body = (
                f"以 {b} 减 {a}。按交片温差的正、负和零分类，空白为共同域以外。"
                "仅表示数值符号，未计入求解不确定度。"
                if zh
                else f"Sign of {b} minus {a} for each intersection of the original cells. "
                "White denotes locations outside the common domain. "
                "The sign does not establish statistical or numerical significance. "
            )
        elif role == "distribution":
            body = (
                "(a) 各自区域，(b) 共同区域。累计比例为温度不超过横轴值的面积除以该域总面积。P95 取首次达到 95% 的温度。"
                if zh
                else "(a) Native domains. (b) Common domain. Each step gives the area at or below T "
                "divided by the corresponding area. P95 is the first temperature reaching 95%. "
            )
        else:
            offset = [r["peak_offsets_m"][0] * 1000 for r in s["profiles"]]
            body = (
                f"(a–b) 区域峰值到线段距离分别为 {offset[0]:.3g} 和 {offset[1]:.3g} mm。"
                "(c–d) 沿 S1 至 S2 的原始单元值，区域边界处分段。"
                if zh
                else f"(a–b) Distances of the first regional peaks to S1–S2 are {offset[0]:.3g} and "
                f"{offset[1]:.3g} mm. (c–d) Cell values along S1–S2, separated at material boundaries. "
            )
        if excluded:
            body += (
                f"{excluded} 的原始峰值单元未进入共同域。"
                if zh
                else f"Native peak cells outside the intersection belong to {excluded}. "
            )
        if role == "transect":
            body += (
                "圆圈为原始区域峰值，菱形仅标出不同的测线峰值。"
                if zh
                else "Circles mark regional peaks. Diamonds denote distinct line peaks. "
            )
        if not s["time_verified"]:
            body += "未证实取样时刻一致。" if zh else "Matched sampling times are unverified. "
        return (
            lead
            + body
            + (
                "仅描述两组记录，未证实工况等价。"
                if zh
                else "Descriptive comparison only. Equivalent operating conditions have not been established."
            )
        )
    p = s["profiles"][0]
    unit = "m/s" if q.field_id == "speed" else "K"
    text = (
        f"{s['labels'][0]}。(a) 定位，(b–c) 单元值与显示重建，(d) 测线原值与交段中点重建，"
        "(e) 同一单元中心的重建值减原值。空缺表示没有有效交段或重建。"
        if zh
        else f"{s['labels'][0]}. (a) Location. (b–c) Cell data and display reconstruction. "
        "(d) Raw segments and reconstruction at segment midpoints. (e) Reconstructed minus raw at cell "
        "centres. Gaps indicate unsupported intervals or missing reconstruction. "
    )
    if p["bias_min"] is None:
        return text + ("没有可用重建。" if zh else "Reconstruction unavailable.")
    text += (
        f"显示偏差范围 {p['bias_min']:+.4g} 至 {p['bias_max']:+.4g} {unit}，求解误差未评估。"
        if zh
        else f"Display bias ranges from {p['bias_min']:+.4g} to {p['bias_max']:+.4g} {unit}. "
        "Solver error was not assessed. "
    )
    if p["peak_shift_m"] is not None:
        text += (
            "沿线峰位移动 " if zh else "Peak displacement along the line is "
        ) + f"{p['peak_shift_m'] * 1000:+.4g} mm."
    if p["max_abs_indices"]:
        peak = bundle["rows"][0][p["max_abs_indices"][0]]
        text += " 最大绝对偏差首次出现在距 S1 " if zh else " The largest absolute bias first occurs at s = "
        text += f"{peak['distance_m'] * 1000:.6g} mm."
    if p["reversals"]:
        text += (
            " 浅色条标出局部变化方向反转的区间。"
            if zh
            else " Shaded bands mark reversals of the local slope."
        )
    return text


def publish(plan, stage, key, inputs, document, style):
    from .audit import audit_figure_manifest
    from .mpl_helpers import print_style
    from .scientific_panels import draw_product

    bundle = inputs.analysis
    q, stats = bundle["question"], bundle["stats"]
    path = lambda suffix: stage / (key + suffix)
    path(".support.zlib").write_bytes(zlib.compress(plan.model_dump_json().encode(), 3))
    _save(path(".comparison.json"), stats)
    tables = []
    for suffix, rows in [(".csv", _raw_table(plan)), *_tables(bundle)]:
        tables.append(key + suffix)
        with path(suffix).open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
    products = []
    with print_style(style["preset"], spec=style) as resolved:
        for role in q.products:
            stem = _stem(key, role)
            png = stage / (stem + ".png")
            qc, marks = draw_product(role, plan, bundle, png, resolved)
            caption = stem + ".caption.md"
            (stage / caption).write_text(_caption(bundle, role, style["language"]) + "\n", encoding="utf8")
            products.append(
                dict(
                    product_id=stem,
                    role=role,
                    caption=caption,
                    formats=qc["formats"],
                    print_qc=qc,
                    marks=marks,
                    tables=tables,
                )
            )
    qc = products[0]["print_qc"]
    identity = dict(
        figure_id=key,
        measurement_version=2,
        analysis_sha256=stats["analysis_sha256"],
        plan_sha256=plan.plan_sha256,
        products=products,
    )
    _save(path(".measurements.json"), dict(identity, definition=q.model_dump(), results=stats))
    recipe = dict(
        identity,
        request=document,
        sources=inputs.records,
        backend="matplotlib",
        condition_evidence=stats["conditions"],
        publication=style,
        field_display=bundle["metadata"],
        print_qc=qc,
        layout_sha256=digest(products),
    )
    _save(path(".recipe.json"), recipe)
    entry = dict(identity)
    for fmt, code in (
        ("png", "image"),
        ("pdf", "pdf"),
        ("svg", "svg"),
        ("tiff", "tiff"),
        ("recipe.json", "recipe"),
    ):
        p = path("." + fmt)
        if p.exists():
            entry[code + "_rel_path"], entry[code + "_sha256"] = p.name, sha256_file(p)
    names = {v for k, v in entry.items() if k.endswith("_rel_path")}
    entry["supplement_sha256"] = {p.name: sha256_file(p) for p in stage.iterdir() if p.name not in names}
    manifest = stage / "figure_manifest.json"
    _save(manifest, dict(plan_sha256=plan.plan_sha256, figures=[entry], backend="matplotlib", print_qc=qc))
    result = audit_figure_manifest(manifest)
    if result["verdict"] != MECHANICAL_MAX_VERDICT or result["semantic_verified"] != [key]:
        raise ValueError(f"figure_semantic_mismatch {result}")
    return dict(
        status="rendered",
        image_rendered=True,
        delivery_eligible=False,
        print_qc=qc,
        image_sha256=entry["image_sha256"],
        manifest_sha256=sha256_file(manifest),
        plan_sha256=plan.plan_sha256,
        verdict=result["verdict"],
        qc=dict(verdict=result["verdict"], manifest=result),
        analysis=stats,
        analysis_resources=bundle["resources"],
    )


def _verify_table(path, expected):
    with path.open(encoding="utf-8-sig", newline="") as f:
        for actual, row in zip(csv.reader(f), expected, strict=True):
            for value, token in zip(row, actual, strict=True):
                if isinstance(value, (float, np.floating)):
                    require(math.isclose(float(token), value, abs_tol=0, rel_tol=1e-11), path.name)
                else:
                    require(token == ("" if value is None else str(value)), path.name)


def verify_products(base, entry, recipe):
    from .publication import inspect_print
    from .scientific_panels import read_marks, sheet_layout

    key = entry["figure_id"]

    def supplement(name):
        require(name in entry["supplement_sha256"], name)
        return resolve_confined_path(base / name, [base], must_exist=True)

    q, raw = resolve_job(recipe["request"])
    identity = {
        k: recipe[k]
        for k in ("figure_id", "products", "measurement_version", "analysis_sha256", "plan_sha256")
    }
    require(
        identity["measurement_version"] == 2 and all(entry[k] == v for k, v in identity.items()),
        "product binding",
    )
    payload = zlib.decompressobj()
    raw_plan = payload.decompress(supplement(key + ".support.zlib").read_bytes(), 512 * 1024 * 1024)
    require(payload.eof and not payload.unused_data, "support size or trailing data")
    plan = RenderPlan.model_validate_json(raw_plan)
    plan.verify()
    require(plan.plan_sha256 == recipe["plan_sha256"], "support hash")
    observations = recipe.get("observations", recipe["sources"])
    for f, panel, expected, record in zip(
        plan.fields, plan.spec.panels, raw["panels"], observations, strict=True
    ):
        ref = panel.sources[0]
        require(
            f.panel_id == expected["panel_id"]
            and panel.title == expected["title"]
            and len(panel.sources) == 1
            and all(getattr(ref, k) == v for k, v in expected["sources"][0].items())
            and digest(f.data.model_dump()) == f.sha256,
            "observation identity",
        )
        require(
            record["ref"] == ref.model_dump(mode="json")
            and record["count"] == len(f.data.values)
            and record["raw_range"] == [min(f.data.values), max(f.data.values)],
            "source observations",
        )
        if record.get("case_sha256"):
            require(record["case_sha256"] == f.data.source_case, "case binding")
            if "solution_sha256" in recipe:
                pair = recipe["sources"].get(ref.run_id) if isinstance(recipe["sources"], dict) else None
                expected_sha = (
                    (pair["case_sha256"], pair["data_sha256"])
                    if pair
                    else (recipe["case_sha256"], recipe["solution_sha256"])
                )
                require((record["case_sha256"], record["data_sha256"]) == expected_sha, "solution binding")
    style = recipe["publication"]
    refs = recipe["condition_evidence"]
    fixed = getattr(q, "fixed_conditions", ())
    require(set(refs) == set(fixed + getattr(q, "design_variables", ())), "conditions")
    for name, record in refs.items():
        require(
            len(record["hashes"]) == 2
            and record["fixed"] == (name in fixed)
            and (not record["fixed"] or len(set(record["hashes"])) == 1),
            "declared condition",
        )
    replay = compute(plan, q, style, reverse=True, conditions_record=refs)
    stats = json.loads(supplement(key + ".comparison.json").read_bytes())
    require(
        stats == replay["stats"] and stats["analysis_sha256"] == recipe["analysis_sha256"], "analysis replay"
    )
    if replay["overlay"]:
        _verify_claims(replay["overlay"], stats)
    require(recipe["field_display"] == json.loads(json.dumps(replay["metadata"])), "reconstruction method")
    evidence = json.loads(supplement(key + ".measurements.json").read_bytes())
    require(
        evidence == dict(identity, definition=q.model_dump(mode="json"), results=stats),
        "measurement references",
    )
    tables = []
    for suffix, rows in [(".csv", _raw_table(plan)), *_tables(replay)]:
        tables.append(key + suffix)
        _verify_table(supplement(key + suffix), rows)
    for role, item in zip(q.products, recipe["products"], strict=True):
        stem = _stem(key, role)
        require(
            (item["role"], item["product_id"], item["caption"], item["tables"])
            == (role, stem, stem + ".caption.md", tables),
            "product identity",
        )
        require(
            supplement(item["caption"]).read_text(encoding="utf8")
            == _caption(replay, role, style["language"]) + "\n",
            "product caption",
        )
        for fmt in ("-gray.png", "-deuteranopia.png"):
            supplement(stem + fmt)
        require(item["formats"] == style["export"], "product formats")
        for ext in item["formats"]:
            if role == "main" and ext != "tiff":
                code = "image" if ext == "png" else ext
                p = resolve_confined_path(base / entry[code + "_rel_path"], [base], must_exist=True)
            elif role == "main" and "tiff_rel_path" in entry:
                p = resolve_confined_path(base / entry["tiff_rel_path"], [base], must_exist=True)
            else:
                p = supplement(stem + "." + ext)
            if ext == "png":
                image = p
            if ext == "pdf":
                pdf = p
        require(image.with_suffix(".pdf") == pdf, "product pair")
        qc = item["print_qc"]
        _, _, split = sheet_layout(role, replay, style)
        require(bool(split) == ("continuation" in qc), "continuation required")
        if split:
            page = qc["continuation"]
            name = stem + ".part-2"
            require(page["stem"] == name, "continuation ID")
            for fmt in item["formats"]:
                supplement(name + "." + fmt)
            for suffix in ("-gray.png", "-deuteranopia.png"):
                supplement(name + suffix)
            second = page["print_qc"]
            current = inspect_print(
                supplement(name + ".png"),
                dict(
                    style,
                    panel_letters=second["panel_letters"],
                    font_substitutions=second["font_substitutions"],
                ),
            )
            require(
                all(second[k] == v for k, v in current.items())
                and read_marks(supplement(name + ".pdf")) == page["marks"],
                "continuation print replay",
            )
        measured = inspect_print(
            image, dict(style, panel_letters=qc["panel_letters"], font_substitutions=qc["font_substitutions"])
        )
        require(all(qc[k] == v for k, v in measured.items()), "print replay")
        require(read_marks(pdf) == item["marks"], "printed labels or positions")
    require(recipe["layout_sha256"] == digest(recipe["products"]), "layout")


def _verify_claims(overlay, stats):
    """Independent marginal CDF and sign audit without the rendering statistics helpers."""
    weights = overlay.area
    a, b = overlay.sides
    x, y = a.values[overlay.left], b.values[overlay.right]
    total = math.fsum(weights)

    def percentile(values):
        order = np.argsort(values, kind="stable")
        # Sum at ties first. Boundary cases within floating-point accumulation
        # tolerance are checked through both sides of the ECDF jump below.
        cumulative = np.cumsum(weights[order], dtype=np.longdouble)
        return float(values[order[np.searchsorted(cumulative, 0.95 * total)]])

    for vals, record in zip((x, y), stats["common"]):
        v = record["p95"]
        if v != percentile(vals):
            require(
                math.fsum(weights[vals < v]) <= total * (0.95 + 1e-12)
                and math.fsum(weights[vals <= v]) >= total * (0.95 - 1e-12),
                "P95 mass",
            )
    for name, mask in (("warmer", x < y), ("cooler", x > y), ("equal", x == y)):
        require(
            math.isclose(stats["fractions"][name] * total, math.fsum(weights[mask]), rel_tol=1e-12),
            "area sign",
        )
    require(stats["p95_difference"] == stats["common"][1]["p95"] - stats["common"][0]["p95"], "P95 sign")
    require(
        math.isclose(
            math.fsum((v - u) * w for u, v, w in zip(x, y, weights)) / total,
            stats["mean_delta"],
            abs_tol=1e-12,
        ),
        "paired mean",
    )
