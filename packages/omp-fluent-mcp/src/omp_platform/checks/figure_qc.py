"""Measure figure dpi and check figure-kind evidence, using the standard library.

``manifest`` checks render receipts against each scene's declared print width
and consumes the field worker's distribution record. ``figures`` cross-checks
outputs.json by figure kind against the scene and the registered receipts.
``docx`` checks pixels and DrawingML extents in the delivered file. A clean
result is ``EVIDENCE-COMPLETE``. It is not a gate ``PASS``: that still needs a
named approver and a look at the figure. None of these commands can detect
upsampling or semantic physics errors.
Vector PDF/EMF/SVG artifacts are checked for existence and non-empty content,
not measured as raster images. They still need visual inspection.

"""
from __future__ import annotations

import argparse
import csv
import json
import math
import posixpath
import struct
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

_QC_OK = "EVIDENCE-COMPLETE"
EMU_PER_INCH = 914400
JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
VECTOR_SUFFIXES = frozenset({".pdf", ".emf", ".svg"})
VECTOR_MAGIC = {".pdf": b"%PDF-", ".emf": b"\x01\x00\x00\x00", ".svg": b"<"}
ASPECT_TOLERANCE = 0.01
GRAPHIC_ELEMENTS = frozenset(
    {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "image", "g"}
)
FIGURE_KINDS = frozenset({"contour", "vector", "mesh", "stack", "xy", "composite", "animation"})
FIELD_KINDS = frozenset({"contour", "vector", "stack"})
DIST_KEYS = (
    "finite_count", "quantiles", "near_low_fraction", "near_high_fraction",
    "association", "sampling_weight", "endpoint_definition",
)
REQUIRED = {
    "contour": ("variable", "selection", "time_or_set", "units", "location", "range", "source_data"),
    "vector": ("variable", "selection", "time_or_set", "units", "location", "range", "source_data"),
    "stack": ("variable", "selection", "time_or_set", "units", "range", "source_data"),
    "xy": ("variable", "selection", "units", "source_data"),
    "mesh": ("selection", "view", "source_data"),
    "composite": ("selection", "source_data"),
    "animation": ("variable", "selection", "time_or_set", "units", "range", "source_data"),
}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def image_size(data: bytes) -> tuple[int, int, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 57:
            raise ValueError("truncated PNG")
        if data[12:16] != b"IHDR" or b"IDAT" not in data or not data.endswith(b"IEND\xaeB`\x82"):
            raise ValueError("incomplete PNG structure")
        width, height = struct.unpack(">II", data[16:24])
        if width <= 0 or height <= 0:
            raise ValueError("empty PNG dimensions")
        return width, height, "png"
    if data.startswith(b"\xff\xd8"):
        index = 2
        while index + 4 <= len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            while index < len(data) and data[index] == 0xFF:
                index += 1
            if index >= len(data):
                break
            marker = data[index]
            index += 1
            if marker in (0x01, 0xD8, 0xD9):
                continue
            if index + 2 > len(data):
                break
            length = int.from_bytes(data[index : index + 2], "big")
            if length < 2 or index + length > len(data):
                break
            if marker in JPEG_SOF:
                if length < 7:
                    break
                height = int.from_bytes(data[index + 3 : index + 5], "big")
                width = int.from_bytes(data[index + 5 : index + 7], "big")
                return width, height, "jpeg"
            index += length
        raise ValueError("JPEG has no supported start-of-frame")
    raise ValueError("unsupported embedded image format")


def figure_record(
    name: str, data: bytes, width_inches: float, height_inches: float | None, floor: float, tolerance: float
) -> dict:
    record = {
        "figure": name,
        "floor_dpi": floor,
        "placed_width_inches": round(width_inches, 5),
        "issues": [],
    }
    try:
        width, height, image_format = image_size(data)
        dpi_x = width / width_inches
        record.update(
            {"pixels": [width, height], "format": image_format, "effective_dpi_x": round(dpi_x, 2)}
        )
        if dpi_x < floor - tolerance:
            record["issues"].append("width_below_floor")
        if height_inches is not None:
            dpi_y = height / height_inches
            record["placed_height_inches"] = round(height_inches, 5)
            record["effective_dpi_y"] = round(dpi_y, 2)
            if dpi_y < floor - tolerance:
                record["issues"].append("height_below_floor")
            ratio = (width / height) / (width_inches / height_inches)
            record["aspect_ratio_deviation"] = round(ratio - 1.0, 5)
            if abs(ratio - 1.0) > ASPECT_TOLERANCE:
                record["issues"].append("raster_stretched")
    except (ValueError, ZeroDivisionError) as exc:
        record["issues"].append(str(exc))
    record["status"] = _QC_OK if not record["issues"] else "FAIL"
    return record


def finish(records: list[dict], out: str | None) -> int:
    failed = sum(record["status"] == "FAIL" for record in records)
    unknown = sum(record["status"] == "UNKNOWN" for record in records)
    report = {
        "schema_version": 2,
        "tool": "figure_qc.py",
        "status": _QC_OK if records and not failed and not unknown else ("FAIL" if failed else "UNKNOWN"),
        "figures_checked": len(records),
        "figures_failed": failed,
        "figures_unknown": unknown,
        "figures_warned": sum(bool(r.get("warnings")) for r in records),
        "distribution_untested": sum((r.get("distribution") or {}).get("status") == "UNTESTED" for r in records),
        "figures": records,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if out:
        path = Path(out).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    return 0 if report["status"] == _QC_OK else 1


def vector_record(name: str, path: Path, suffix: str) -> dict:
    record = {"figure": name, "format": suffix.lstrip("."), "issues": []}
    try:
        data = path.read_bytes()
    except OSError as exc:
        record["issues"].append(str(exc))
        record["status"] = "FAIL"
        return record
    record["bytes"] = len(data)
    if not data:
        record["issues"].append("empty_vector_file")
    elif not data.startswith(VECTOR_MAGIC[suffix]):
        record["issues"].append("vector_magic_mismatch")
    elif suffix == ".svg":
        try:
            root = ET.fromstring(data)
            record["has_graphic"] = bool({local(n.tag) for n in root.iter()} & GRAPHIC_ELEMENTS)
            if not record["has_graphic"]:
                record["issues"].append("svg_no_graphic_elements")
        except ET.ParseError as exc:
            record["issues"].append(f"svg_parse_error: {exc}")
    record["status"] = _QC_OK if not record["issues"] else "FAIL"
    return record


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def distribution_check(kind: str | None, dist: object, policy: object) -> dict:
    """Consume the worker's measured record; a missing new metric stays UNTESTED."""
    out: dict = {"kind": kind, "status": "TESTED", "warnings": [], "issues": []}
    if kind == "mesh":
        return {**out, "status": "N/A", "reason": "mesh has no physical field"}
    if not isinstance(dist, dict):
        return {**out, "status": "UNTESTED", "reason": "render receipt has no distribution record"}
    q = dist.get("quantiles")
    undefined_bands = dist.get("untested_reason") in {"constant_field", "degenerate_range"}
    if (
        any(key not in dist or (dist[key] is None and not (undefined_bands and key in ("near_low_fraction", "near_high_fraction"))) for key in DIST_KEYS)
        or not isinstance(dist.get("finite_count"), int)
        or dist["finite_count"] < 0
        or not isinstance(q, dict)
        or len(q.get("probabilities") or []) != len(q.get("values") or [])
    ):
        return {**out, "status": "INVALID", "issues": ["distribution_incomplete"]}
    if not isinstance(policy, dict) or not _number(policy.get("near_endpoint_warn_fraction")):
        return {**out, "status": "UNTESTED", "reason": "warning threshold was not declared"}
    warn = float(policy["near_endpoint_warn_fraction"])
    for key in DIST_KEYS + (
        "non_finite_count", "data_range", "clipped_below_fraction", "clipped_above_fraction", "constant_field"
    ):
        out[key] = dist.get(key)
    out["warning_threshold"] = warn
    out["threshold_declared_in"] = policy.get("declared_in")
    out["warnings"] = [
        f"near_{side}_endpoint_fraction_above_warning"
        for side in ("low", "high")
        if _number(dist.get(f"near_{side}_fraction")) and dist[f"near_{side}_fraction"] > warn
    ]
    if dist.get("constant_field"):
        out["warnings"].append("constant_field_endpoint_bands_undefined")
    return out


def _scene_receipt_issues(scene: dict, item: dict) -> list[str]:
    issues = []
    if scene.get("field") and item.get("field") and scene["field"] != item["field"]:
        issues.append("field_mismatch")
    if scene.get("surfaces") and item.get("surfaces"):
        if sorted(map(str, scene["surfaces"])) != sorted(map(str, item["surfaces"])):
            issues.append("selection_mismatch")
    return issues


def _selection_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _match_render(data: dict | None, figure: dict, name: str) -> dict | None:
    if not data:
        return None
    stem = Path(str(figure.get("path") or name)).stem
    for item in data.get("receipts") or []:
        if isinstance(item, dict) and (
            item.get("scene") == stem
            or any(Path(str(f)).stem == stem for f in (item.get("files") or []))
        ):
            return item
    return None


def _xy_source_checks(base: Path, series: list, issues: list[str]) -> None:
    for item in series:
        if not isinstance(item, dict) or not isinstance(item.get("source"), str):
            continue
        source = (base / item["source"]).resolve()
        if source.suffix.lower() not in {".csv", ".json"}:
            continue  # inline provenance, not a data-file reference
        try:
            if not source.is_relative_to(base):
                raise ValueError("source not in run")
            x_col, y_col = str(item.get("x_col") or "x"), str(item.get("y_col") or "y")
            need_x = item.get("kind") != "histogram"
            if source.suffix.lower() == ".csv":
                with source.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                    points = [(float(r[x_col]), float(r[y_col])) for r in rows] if need_x else [(0.0, float(r[y_col])) for r in rows]
            else:
                payload = json.loads(source.read_text(encoding="utf-8"))
                columns = payload.get("columns", payload) if isinstance(payload, dict) else None
                if need_x:
                    pairs = zip(columns[x_col], columns[y_col], strict=True) if columns is not None else payload
                    points = [(float(x), float(y)) for x, y in pairs]
                else:
                    ys = columns[y_col] if columns is not None else payload
                    points = [(0.0, float(y)) for y in ys]
            if len(points) != item.get("point_count") or not all(math.isfinite(v) for p in points for v in p):
                raise ValueError("source count or finiteness mismatch")
            for axis, values in (zip(("x", "y"), zip(*points)) if need_x else [("y", [p[1] for p in points])]):
                if item.get(f"{axis}_data_limits") != [min(values), max(values)]:
                    raise ValueError("source extent mismatch")
        except (OSError, KeyError, ValueError, TypeError):
            issues.append(f"xy_source_unverifiable:{item['source']}")


def _xy_checks(figure: dict, receipt: dict, record: dict) -> None:
    """XY: axis names/units, series source, legend and line semantics; no colour bar."""
    axes = receipt.get("axes") if isinstance(receipt.get("axes"), dict) else {}
    series = receipt.get("series")
    issues = record["issues"]
    if receipt.get("status") not in (None, "ok"):
        issues.append("xy_receipt_error")
    if receipt.get("mode") != "series" and not isinstance(series, list):
        return
    if not axes:
        issues.append("xy_axes_missing")
    hist_only = isinstance(series, list) and bool(series) and all(isinstance(e, dict) and e.get("kind") == "histogram" for e in series)
    for axis in ("x", "y"):
        spec = axes.get(axis) or {}
        if not str(spec.get("label") or "").strip():
            issues.append(f"xy_{axis}_label_missing")
        if not (hist_only and axis == "x") and not str(spec.get("units") or "").strip() and not str(spec.get("definition") or "").strip():
            issues.append(f"xy_{axis}_units_missing")
    if not isinstance(series, list) or not series:
        issues.append("xy_series_missing")
        return
    sources = [entry.get("source") for entry in series if isinstance(entry, dict) and entry.get("source")]
    if sorted(_selection_list(figure.get("selection"))) != sorted(sources):
        issues.append("xy_selection_mismatch")
    labels = []
    for entry in series:
        if not isinstance(entry, dict):
            issues.append("xy_series_invalid")
            continue
        if not str(entry.get("source") or "").strip():
            issues.append("xy_series_source_missing")
        label = str(entry.get("label") or "").strip()
        if not label:
            issues.append("xy_series_label_missing")
        labels.append(label)
        if entry.get("kind") not in ("line", "scatter", "bar", "histogram", "spectrum"):
            issues.append("xy_series_kind_invalid")
        if not isinstance(entry.get("point_count"), int) or entry["point_count"] <= 0:
            issues.append("xy_series_point_count_invalid")
        for axis in ("x", "y"):
            declared = (axes.get(axis) or {}).get("units")
            seen = entry.get(f"{axis}_units")
            if declared and seen and declared != seen:
                issues.append(f"xy_{axis}_units_incompatible")
    if len(series) > 1 and len(set(labels)) != len(labels):
        issues.append("xy_legend_labels_duplicated")
    if any(isinstance(e, dict) and e.get("kind") == "line" for e in series):
        if any("line_series_repeated_x" in str(w) for w in (receipt.get("warnings") or [])):
            record["warnings"].append("line_series_repeated_x")
    y = axes.get("y") or {}
    if y.get("units") and y["units"] != figure.get("units"):
        issues.append("xy_y_units_mismatch")
    limits = receipt.get("y_limits")
    if isinstance(limits, list) and len(limits) == 2 and "inverted" in y and y["inverted"] != (limits[0] > limits[1]):
        issues.append("xy_y_inversion_mismatch")
    definition = str(y.get("definition") or "")
    if "cp" in (str(y.get("label") or "") + " " + str(figure.get("variable") or "")).lower():
        if not ("ref" in definition.lower() or "参考" in definition) or not (
            "dynamic" in definition.lower() or "动压" in definition
        ):
            issues.append("xy_cp_definition_missing")


def _field_checks(figure: dict, item: dict | None, record: dict) -> None:
    variable = str(figure.get("variable") or "")
    if figure.get("location") not in {"face", "node", "cell", "mixed", "volume"}:
        record["issues"].append("location_invalid")
    title = (
        figure.get("bar_title")
        or figure.get("colorbar_title")
        or (item or {}).get("bar_title")
        or (item or {}).get("field")
    )
    if not str(title or "").strip():
        dist = (item or {}).get("distribution") or {}
        if record["kind"] == "vector" and dist.get("derived_field") != "magnitude":
            record["warnings"].append("vector_without_colour_scale")
        else:
            record["issues"].append("colourbar_title_missing")
    if item:
        if variable and item.get("field") and variable != item["field"]:
            record["issues"].append("field_mismatch")
        if sorted(_selection_list(figure.get("selection"))) != sorted(map(str, item.get("surfaces") or [])):
            record["issues"].append("selection_mismatch")
        if item.get("units") and item["units"] != figure.get("units"):
            record["issues"].append("units_mismatch")
        declared = figure.get("range")
        if isinstance(declared, dict) and item.get("range") != [declared.get("min"), declared.get("max")]:
            record["issues"].append("display_range_mismatch")
        if item.get("view") and figure.get("view") and item["view"] != figure["view"]:
            record["issues"].append("view_mismatch")
        check = distribution_check(record["kind"], item.get("distribution"), item.get("distribution_policy"))
    else:
        check = {"status": "UNTESTED", "reason": "no render receipt registered", "issues": [], "warnings": []}
    record["distribution"] = check
    record["issues"].extend(check["issues"])
    record["warnings"].extend(check["warnings"])


def check_outputs(args: argparse.Namespace) -> int:
    """Cross-check outputs.json figures by declared kind against scene and receipts."""
    outputs_path = Path(args.outputs).expanduser().resolve()
    base = Path(args.run).expanduser().resolve() if args.run else outputs_path.parent
    data = _read_json(outputs_path) or {}
    records = []
    for index, figure in enumerate((data or {}).get("figures") or []):
        name = str(figure.get("path") or f"figures[{index}]") if isinstance(figure, dict) else f"figures[{index}]"
        record: dict = {"figure": name, "issues": [], "warnings": []}
        if not isinstance(figure, dict):
            record.update(status="FAIL", issues=["figure_not_object"])
            records.append(record)
            continue
        kind = figure.get("kind")
        record["kind"] = kind if kind in FIGURE_KINDS else "unspecified"
        if not (base / str(figure.get("path") or "")).is_file():
            record["issues"].append("figure_path_missing")
        receipt = figure.get("receipt")
        if not isinstance(receipt, dict):
            record["issues"].append("receipt_missing")
            receipt = {}
        render_data = _read_json(base / str(figure["render_receipt"])) if figure.get("render_receipt") else None
        if figure.get("render_receipt") and render_data is None:
            record["issues"].append("render_receipt_unreadable")
        item = _match_render(render_data, figure, name)
        if record["kind"] == "xy" and (render_data or {}).get("mode") in {"series", "legacy"}:
            receipt = render_data
        if figure.get("render_receipt") and record["kind"] in FIELD_KINDS and item is None:
            record["issues"].append("render_figure_missing")
        if receipt.get("mode") in ("series", "legacy") or isinstance(receipt.get("series"), list):
            record["kind"] = "xy"
        if record["kind"] == "xy":
            _xy_checks(figure, receipt, record)
            if isinstance(receipt.get("series"), list):
                _xy_source_checks(base, receipt["series"], record["issues"])
        elif record["kind"] == "mesh":
            record["distribution"] = {"status": "N/A", "reason": "mesh has no physical field"}
            if (figure.get("annotation") or figure.get("length_annotation")) and not str(
                figure.get("units") or ""
            ).strip():
                record["issues"].append("annotation_units_missing")
        elif record["kind"] in FIELD_KINDS:
            _field_checks(figure, item, record)
        if record["kind"] in FIGURE_KINDS:
            for key in REQUIRED[record["kind"]]:
                if not figure.get(key):
                    record["issues"].append(f"{key}_missing")
        elif not figure.get("variable") and item is None:
            # published evidence without kind: do not invent mandatory fields
            record["warnings"].append("variable_not_declared")
        if item and item.get("layout_overlaps"):
            record["issues"].append("layout_bbox_overlap_detected")
        record["status"] = _QC_OK if not record["issues"] else "FAIL"
        records.append(record)
    groups: dict[str, dict] = {}
    for figure, record in zip(data.get("figures", []), records):
        group = figure.get("comparison_group") if isinstance(figure, dict) else None
        if not isinstance(group, str) or not group:
            continue
        expected = groups.setdefault(group, figure.get("range"))
        if not isinstance(expected, dict) or figure.get("range") != expected:
            record["issues"].append("shared_display_range_mismatch")
            record["status"] = "FAIL"
    return finish(records, args.out)


def check_manifest(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    receipt_path = Path(args.receipt).expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    scenes = {entry["scene"]["name"]: entry["scene"] for entry in manifest["scenes"]}
    items = receipt.get("receipts") or []
    by_name: dict[str, dict] = {}
    records = []
    for item in items:
        name = item.get("scene")
        if not isinstance(name, str) or name not in scenes:
            records.append({"figure": name, "status": "FAIL", "issues": ["unexpected_receipt"]})
        elif name in by_name:
            records.append({"figure": name, "status": "FAIL", "issues": ["duplicate_receipt"]})
        else:
            by_name[name] = item
    for name, scene in scenes.items():
        item = by_name.get(name)
        if item is None:
            records.append({"figure": name, "status": "FAIL", "issues": ["missing_receipt"]})
            continue
        files = [
            Path(f) if Path(f).is_absolute() else receipt_path.parent / f for f in (item.get("files") or [])
        ]
        print_width = scene.get("print_inches")
        if print_width is None:
            records.append({"figure": name, "status": "FAIL", "issues": ["missing_print_inches"]})
            continue
        height = float(scene["print_height_inches"]) if scene.get("print_height_inches") else None
        raster = next((p for p in files if p.suffix.lower() in {".png", ".jpg", ".jpeg"}), None)
        if raster is not None:
            if not raster.is_file():
                records.append({"figure": name, "status": "FAIL", "issues": ["missing_raster_file"]})
                continue
            records.append(
                figure_record(
                    name, raster.read_bytes(), float(print_width), height,
                    float(scene.get("dpi_floor", args.floor)), args.tolerance,
                )
            )
            continue
        vector = next((p for p in files if p.suffix.lower() in VECTOR_SUFFIXES), None)
        records.append(
            vector_record(name, vector, vector.suffix.lower())
            if vector is not None
            else {"figure": name, "status": "FAIL", "issues": ["no_supported_figure_file"]}
        )
    for record in records:
        name = record["figure"]
        scene, item = scenes.get(name), by_name.get(name)
        record.setdefault("warnings", [])
        if scene is None or item is None:
            continue
        record["kind"] = scene.get("kind") or item.get("kind")
        check = distribution_check(
            record["kind"], item.get("distribution"), item.get("distribution_policy")
        )
        record["distribution"] = check
        record["issues"].extend(_scene_receipt_issues(scene, item) + check["issues"])
        record["warnings"].extend(check["warnings"])
        record["warnings"].extend(str(w) for w in (item.get("warnings") or []) if str(w) not in record["warnings"])
        if item.get("shading_mode") == "flat-cell" and not scene.get("diagnostic_facets"):
            record["warnings"].append("flat_cell_shading_check_if_diagnostic")
        if (item.get("welded_duplicate_vertices") or 0) > 0:
            record["warnings"].append("welded_seam_vertices_inspect_visually")
        if (item.get("outline_loops") or 0) > 1:
            record["warnings"].append("multiple_outline_loops_verify_topology")
        if item and item.get("layout_overlaps"):
            record["issues"].append("layout_bbox_overlap_detected")
        record["status"] = _QC_OK if not record["issues"] else "FAIL"
    return finish(records, args.out)


def relationship_targets(archive: zipfile.ZipFile) -> dict[str, str]:
    root = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
    targets = {}
    for node in root.iter():
        if local(node.tag) != "Relationship":
            continue
        target = node.get("Target", "")
        name = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("word", target))
        targets[node.get("Id", "")] = name
    return targets


def check_docx(args: argparse.Namespace) -> int:
    path = Path(args.file).expanduser().resolve()
    records = []
    with zipfile.ZipFile(path) as archive:
        targets = relationship_targets(archive)
        root = ET.fromstring(archive.read("word/document.xml"))
        for drawing in root.iter():
            if local(drawing.tag) not in ("inline", "anchor"):
                continue
            extent = next((n for n in drawing.iter() if local(n.tag) == "extent"), None)
            blip = next((n for n in drawing.iter() if local(n.tag) == "blip"), None)
            if extent is None or blip is None:
                records.append({"figure": "unresolved_drawing", "status": "UNKNOWN", "issues": ["unresolved_drawing"]})
                continue
            rel_id = next((v for k, v in blip.attrib.items() if local(k) == "embed"), None)
            if rel_id is None:
                records.append({"figure": "external_or_linked_image", "status": "UNKNOWN", "issues": ["linked_image_not_verified"]})
                continue
            name = targets.get(rel_id)
            if name not in archive.namelist():
                records.append({"figure": rel_id, "status": "FAIL", "issues": ["missing_image_part"]})
                continue
            records.append(
                figure_record(
                    name, archive.read(name), int(extent.get("cx", "0")) / EMU_PER_INCH,
                    int(extent.get("cy", "0")) / EMU_PER_INCH, args.floor, args.tolerance,
                )
            )
    return finish(records, args.out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("manifest", "docx"):
        child = sub.add_parser(command)
        child.add_argument("--floor", type=float, default=600.0)
        child.add_argument("--tolerance", type=float, default=1.0)
        child.add_argument("--out")
        if command == "manifest":
            child.add_argument("--manifest", required=True)
            child.add_argument("--receipt", required=True)
            child.set_defaults(func=check_manifest)
        else:
            child.add_argument("--file", required=True)
            child.set_defaults(func=check_docx)
    figures = sub.add_parser("figures")
    figures.add_argument("--outputs", required=True)
    figures.add_argument("--run", default=None, help="run directory resolving relative paths")
    figures.add_argument("--out")
    figures.set_defaults(func=check_outputs)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
