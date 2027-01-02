"""Resolve explicit local sources for the standalone VizSpec CLI."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Literal

from pydantic import StrictFloat

from ..security import resolve_confined_path
from ..store import sha256_file
from .macros import normalize_figure
from .planes import can_reconstruct
from .vizspec import FieldData, Frozen, compile_viz


class Table(Frozen):
    kind: Literal["csv", "xy", "trn"]
    path: str
    unit: str
    x: str | None = None
    x_unit: str = "m"
    time_s: StrictFloat | None = None


def _curve(path, source, column):
    rows, breaks = [], []
    if source.kind == "trn":
        if source.unit != "1":
            raise ValueError("VIZ_UNIT_MISMATCH")
        from ..post.trn_parser import parse_fluent_trn

        def add(row):
            if column in row["values"]:
                x = row["iter"]
                if rows and x != rows[-1][0] + 1:
                    breaks.append(len(rows))
                rows.append((x, row["values"][column]))

        report = parse_fluent_trn(path, on_residual=add)
        if report["non_finite_row_count"]:
            raise ValueError("VIZ_NONFINITE")
        x_unit = "iteration"
    else:
        x_unit = source.x_unit
        with path.open(encoding="utf-8-sig", newline="") as handle:
            if source.kind == "csv":
                reader = csv.DictReader(handle)
                names = reader.fieldnames or []
                if len(set(names)) != len(names) or source.x not in names or column not in names:
                    raise ValueError("VIZ_COLUMN_MISSING")
                for row in reader:
                    if None in row:
                        raise ValueError("VIZ_COLUMN_MISMATCH")
                    rows.append((float(row[source.x]), float(row[column])))
            else:
                for line in handle:
                    text = line.strip()
                    if not text or text.startswith(("#", ";", "(", ")")):
                        if rows and text.startswith("(") and rows[-1] is not None:
                            raise ValueError("VIZ_MULTIPLE_XY_SERIES")
                        continue
                    x, y = text.rstrip(")").split()
                    rows.append((float(x), float(y)))
    if not rows:
        raise ValueError("VIZ_EMPTY_FIELD")
    return FieldData(
        values=[v for _, v in rows],
        points_m=[[x] for x, _ in rows],
        unit=source.unit,
        x_unit=x_unit,
        breaks=breaks,
    )


class Inputs:
    def __init__(self, base, fields, sources, spec, time_s=None):
        self.base = Path(base).resolve()
        self.fields, self.sources = fields, sources
        self.paths, self.records, self.runs = {}, [], []
        self.frozen_specs = {}
        self.time_s = time_s
        self.arrows = {p.sources[0] for p in spec.panels if (p.renderer_id == "vector_quiver" or p.style.vectors) and p.sources}

    def file(self, name):
        path = resolve_confined_path(self.base / name, [self.base], must_exist=True)
        if path not in self.paths:
            self.paths[path] = sha256_file(path)
        return path

    def verify(self):
        if any(sha256_file(p) != value for p, value in self.paths.items()):
            raise ValueError("VIZ_SOURCE_DRIFT")
        if any(f.changed_dependencies(store) & {"numerical", "inputs"} for f, store in self.runs):
            raise ValueError("VIZ_SOURCE_DRIFT")

    def cff(self, ref, raw):
        from ..post.figure_source import CffSource, extract

        src = CffSource.model_validate(raw)
        if src.zones:
            from .regions import combine
            parts = [self.cff(ref, dict(raw, zone=zone, zones=None)) for zone in src.zones]
            return combine(parts)
        if ref.time_s is not None and ref.time_s != src.time_s:
            raise ValueError("VIZ_TIME_MISMATCH")
        if src.run:
            from ..post.facts import read_assessment_facts
            from ..post.solve_evidence import verified_solution
            from ..store import RunStore

            root = resolve_confined_path(self.base / src.run, [self.base], must_exist=True)
            resolve_confined_path(root / ".evidence/state.db", [root], must_exist=True)
            store = RunStore(root)
            facts = read_assessment_facts(store, depth="full")
            self.frozen_specs[ref.run_id] = facts.spec
            receipt, _ = verified_solution(facts, verify_fields=True)
            last = (receipt.get("stages") or [{}])[-1]
            measured_time = last.get("flow_time_end_s")
            if src.time_s is not None and src.time_s != measured_time:
                raise ValueError("VIZ_TIME_MISMATCH")
            if measured_time is not None:
                src = src.model_copy(update={"time_s": measured_time})
            self.runs.append((facts, store))
            case = self.file(root / "solve/final/final.cas.h5")
        else:
            case = self.file(src.case)
        if not case.name.endswith(".cas.h5"):
            raise ValueError("VIZ_CFF_PAIR_REQUIRED")
        data = self.file(case.with_name(case.name[:-7] + ".dat.h5"))
        if src.run and (
            receipt["cas_sha256"] != self.paths[case] or receipt["dat_sha256"] != self.paths[data]
        ):
            raise ValueError("VIZ_SOURCE_DRIFT")
        try:
            support, record = extract(
                case, data, src, ref.field_id, ref.component, vectors_needed=ref in self.arrows
            )
        except ValueError as exc:
            if str(exc).startswith("missing_field:"):
                raise ValueError("VIZ_FIELD_MISSING") from exc
            raise
        record.update(case_sha256=self.paths[case], data_sha256=self.paths[data])
        if "samples" in support:
            field = FieldData.from_postop(support["samples"], support["unit"])
        else:
            if "owners" in support:
                support["continuous"] = can_reconstruct(
                    support["faces"], support.pop("owners"), support.pop("adjacent")
                )
            field = FieldData.model_validate(support)
        if field.association == "cell" and record.get("zone"):
            from ..spec_identity import canonical_digest
            zone = record["zone"]
            roles = []
            if src.run:
                frozen = facts.spec
                for role, region in frozen.get("topology", {}).get("regions", {}).items():
                    material = region.get("material")
                    if region.get("zone") == zone and material in frozen.get("materials", {}):
                        roles.append((role, region["kind"], material, canonical_digest(frozen["materials"][material])))
            if len(roles) != 1:
                roles = []
            record.update(region_roles=roles)
            field = field.model_copy(update=dict(regions=((zone, len(field.values)),),
                                    region_roles=tuple(roles), phase=src.phase, time_s=record.get("time_s"),
                                    source_case=self.paths[case]))
        return field, record

    def __call__(self, ref):
        source = self.sources.get(ref.run_id, {}).get(ref.observation_id)
        inline = self.fields.get(ref.run_id, {}).get(ref.observation_id, {})
        if source is not None and ref.field_id in inline:
            raise ValueError("VIZ_AMBIGUOUS_SOURCE")
        if source is None:
            if ref.component is not None or ref.time_s is not None and ref.time_s != self.time_s:
                raise ValueError("VIZ_UNBOUND_SELECTOR")
            if ref.field_id not in inline:
                raise ValueError("VIZ_FIELD_MISSING")
            field = FieldData.model_validate(inline[ref.field_id])
            record = {"kind": "embedded", "time_s": self.time_s}
        elif source["kind"] == "cff":
            field, record = self.cff(ref, source)
        else:
            table = Table.model_validate(source)
            if ref.component or ref.time_s is not None and table.time_s != ref.time_s:
                raise ValueError("VIZ_UNBOUND_SELECTOR")
            path = self.file(table.path)
            field = _curve(path, table, ref.field_id)
            record = {"kind": table.kind, "data_sha256": self.paths[path], "time_s": table.time_s}
        if not field.values:
            raise ValueError("VIZ_EMPTY_FIELD")
        if ref.field_id in {"vof", "yplus", "wall_shear"} and field.continuous:
            raise ValueError("VIZ_DISCONTINUOUS_FIELD")
        if record.get("time_s") is not None:
            record["time_source"] = "declared"
        self.records.append(
            dict(
                record,
                ref=ref.model_dump(),
                raw_range=[min(field.values), max(field.values)],
                count=len(field.values),
                association=field.association,
            )
        )
        return field


def _check_support(plan, backend):
    from .planes import project
    from .vizspec import CHARTS

    kinds = {p.panel_id: p.renderer_id for p in plan.spec.panels}
    surfaces = {"contour_2d", "slice_3d", "iso_surface_3d", "locator_3d"}
    if backend:
        from .renderer import detect_render_backends

        if "scene_3d" in kinds.values():
            raise ValueError("VIZ_NATIVE_SCENE_UNSUPPORTED")
        if not surfaces.intersection(kinds.values()):
            raise ValueError("VIZ_BACKEND_NO_SURFACE")
        if detect_render_backends().get(backend) != "available":
            raise ValueError("VIZ_BACKEND_UNAVAILABLE")
        if any((p.style.window_m or p.style.zoom) and p.renderer_id in surfaces - {"contour_2d"} for p in plan.spec.panels):
            raise ValueError("VIZ_BACKEND_ZOOM_UNSUPPORTED")
    for item in plan.fields:
        d, kind = item.data, kinds[item.panel_id]
        if kind in {"xy_profile", "convergence_curve"} and not d.points_m:
            raise ValueError("VIZ_SUPPORT_MISMATCH")
        if kind in CHARTS:
            continue
        if kind.endswith("_3d"):
            if not d.points_m or len(d.points_m[0]) != 3:
                raise ValueError("VIZ_SUPPORT_MISMATCH")
            if kind in {"streamline_3d", "streamtube_3d"} and not d.paths:
                raise ValueError("VIZ_PATHS_REQUIRED")
        else:
            project(d.points_m, d.vectors if kind == "vector_quiver" else (), d.normal)
            if kind == "mesh_slice" and not d.faces:
                raise ValueError("VIZ_FACES_REQUIRED")


def prepare(document, base, *, backend=None):
    doc = dict(document)
    question = None
    if "analysis" in doc:
        from .analysis import resolve_job
        question, doc["vizspec"] = resolve_job(document)
        del doc["analysis"]
        options = doc.setdefault("publication", {})
        if backend not in (None, "matplotlib"):
            raise ValueError("VIZ_ANALYSIS_REQUIRES_MATPLOTLIB")
        if options.get("purpose") or options.get("distribution_regions") or options.get("composition"):
            raise ValueError("VIZ_AMBIGUOUS_COMPOSITION")
    fields = doc.pop("fields", {})
    sources = doc.pop("sources", {})
    style = doc.pop("publication", {} if sources else None)
    time_s = doc.pop("time_s", None)
    if "vizspec" in doc and len(doc) != 1:
        raise ValueError("VIZ_UNKNOWN_SETTING")
    if time_s is not None:
        import math

        if sources or type(time_s) not in (float, int) or not math.isfinite(time_s):
            raise ValueError("VIZ_FRAME_TIME")
    raw = doc.get("vizspec", doc)
    spec = normalize_figure(raw)
    if style is not None:
        from .print_bundle import print_layout

        if question:
            # Source selectors have no publication slots. Size the products after reading the field.
            height = style.get("max_height_mm")
            spec, style = print_layout(spec, {k:v for k,v in style.items() if k!="max_height_mm"},
                                       source_only=True)
            if height is not None:
                if height <= 0:
                    raise ValueError("VIZ_INVALID_LIMIT")
                style["max_height_mm"] = min(height, style.get("max_height_mm", height))
        else:
            spec, style = print_layout(spec, style, automatic="macro" in raw and not raw.get("layout"))
    inputs = Inputs(base, fields, sources, spec, time_s)
    from .vizspec import S7Policy
    policy = S7Policy(min_font_pt=5.) if (style or {}).get("journal") == "nature" else S7Policy()
    plan = compile_viz(spec, inputs, policy)
    _check_support(plan, None if question else backend)
    if question:
        from .analysis import compute, conditions
        inputs.analysis = compute(plan, question, style,
                                  conditions_record=conditions(question,inputs.frozen_specs))
        from .scientific_panels import sheet_layout
        inputs.product_pages={role:1+int(sheet_layout(role,inputs.analysis,style)[2] is not None)
                              for role in question.products}
    inputs.verify()
    return plan, inputs, style
