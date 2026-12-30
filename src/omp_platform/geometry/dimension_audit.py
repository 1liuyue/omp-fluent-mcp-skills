"""Independent STEP and dimensional evidence for project geometry promotion."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import sys
from xml.sax.saxutils import escape

from omp_platform.ir.mesh_intent import MeshIntentSpec
from omp_platform.ir.schema import SourceSpec
from omp_platform.security import atomic_write_json, atomic_write_text, resolve_confined_path
from omp_platform.security.paths import file_stamp
from omp_platform.store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .parametric_templates import ParametricDomainPlan, project_root, valid_step
from .step_audit import audit_step_file


def _number(value):
    return type(value) in (int, float) and abs(value) <= sys.float_info.max


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _vector(value):
    return value if isinstance(value, (tuple, list)) and len(value) == 3 else (None,) * 3


def _measurements(plan, features, rel_tol, abs_tol_m):
    rows = []

    def compare(name, expected, actual, power=1):
        # Scale the absolute floor in the quantity's own units.
        tolerance = max(abs_tol_m ** power, rel_tol * abs(expected)) if power else 0.
        if not math.isfinite(tolerance):
            raise ValueError("invalid_tolerance")
        if not _number(actual):
            actual = None
        delta = actual - expected if actual is not None else None
        if delta is not None and not math.isfinite(delta):
            delta = None
        ok = delta is not None and abs(delta) <= tolerance
        if power and expected > 0 and actual is not None:
            ok &= actual > 0
        if name.startswith("extent_") and actual is not None:
            ok &= actual >= 0
        rows.append(dict(name=name, expected=expected, measured=actual, delta=delta,
                         tolerance=tolerance, passed=ok))

    extent = _vector(features.get("extent_m"))
    for axis, expected, measured in zip("xyz", plan.expected_extents_m, extent):
        compare(f"extent_{axis}_m", expected, measured)
    dimensions = _mapping(features.get("dimensions_m"))
    # Only infer dimensions uniquely determined by the overall envelope.
    by_axis = {"length": 0, "height": 1, "depth": 2, "diameter": 1, "outer_diameter": 1}
    for d in plan.expected_dimensions_m:
        measured = dimensions.get(d.name, extent[by_axis[d.name]] if d.name in by_axis else None)
        compare(d.name + "_m", d.value_m, measured)
    if plan.dimension == 3:
        compare("volume_m3", plan.expected_volume_m3, features.get("volume_m3"), 3)
    else:
        compare("area_m2", plan.expected_area_m2, features.get("area_m2"), 2)
    count = features.get("region_count")
    compare("region_count", len(plan.expected_regions), count if type(count) is int else None, 0)
    if len(plan.expected_regions) > 1:
        volumes = _mapping(features.get("region_volumes_m3"))
        for region in plan.expected_regions:
            compare(region.role + "_volume_m3", region.volume_m3, volumes.get(region.role), 3)
    ports = _mapping(features.get("ports"))
    for port in plan.expected_ports:
        sample = _mapping(ports.get(port.name))
        compare(port.name + "_area_m2", port.area_m2, sample.get("area_m2"), 2)
        normal = sample.get("normal", sample.get("outward_normal"))
        if port.normal == "radial":
            compare(port.name + "_radial", 1, int(normal == "radial") if isinstance(normal, str) else None, 0)
        else:
            for axis, expected, measured in zip("xyz", port.normal, _vector(normal)):
                compare(f"{port.name}_normal_{axis}", expected, measured)
    return rows


def _profile(plan):
    """Dimension the nominal XY projection above the measured feature table."""
    length, height, _ = plan.expected_extents_m
    scale = min(740 / length, 130 / height)
    w, h = length * scale, height * scale
    x, y = (1060 - w) / 2, 170 - h / 2
    p = {name: value * scale for name, value in plan.parameters_m.items()}
    parts = [f'<g transform="translate({x:.5f} {y:.5f})" stroke="#19324a" fill="#dfedf7">']
    if plan.template_id == "step_channel":
        a, b, step = h - p["inlet_height"], h - p["outlet_height"], p["upstream_length"]
        parts.append(f'<path d="M0 {h} V{a} H{step} V{b} H{w} V{h} Z"/>')
    else:
        parts.append(f'<rect width="{w}" height="{h}"/>')
        if plan.template_id == "concentric_cht":
            d = p["inner_diameter"]
            parts.append(f'<rect y="{(h-d)/2}" width="{w}" height="{d}" fill="#fff"/>')
        if plan.shape:
            cx, cy, d = p["center_x"], h - p["center_y"], p["size"]
            if plan.shape == "circle":
                parts.append(f'<circle cx="{cx}" cy="{cy}" r="{d/2}" fill="#fff"/>')
            else:
                parts.append(f'<rect x="{cx-d/2}" y="{cy-d/2}" width="{d}" height="{d}" fill="#fff"/>')
    parts.extend([
        f'<path d="M0 -8 V-22 M{w} -8 V-22 M0 -15 H{w} M-8 0 H-22 M-8 {h} H-22 M-15 0 V{h}"/>',
        '<g stroke="none" fill="#19324a" text-anchor="middle">',
        f'<text x="{w/2}" y="-22">X {length:.8g} m</text>',
        f'<text transform="translate(-24 {h/2}) rotate(-90)">Y {height:.8g} m</text>',
        '</g></g>',
    ])
    return parts


def _sheet(plan, record):
    check = record["ai_check"]
    rows = check["measurements"]
    height = 310 + 26 * len(rows)
    title = f'{plan.template_id} / {plan.dimension}D     {check["status"].upper()}'
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1060" height="{height}" viewBox="0 0 1060 {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<g font-family="monospace" font-size="14" fill="#19324a">',
        f'<text x="20" y="28" font-size="20">{escape(title)}</text>',
        f'<text x="20" y="54">STEP SHA-256 {record["draft_sha256"]}   unit {record["length_unit"]}</text>',
        *_profile(plan),
        '<rect x="12" y="254" width="1036" height="26" fill="#dfedf7"/>',
    ]
    columns = (20, 300, 465, 630, 795, 965)
    for x, label in zip(columns, ("Feature (SI)", "Expected", "Measured", "Delta", "Tolerance", "Result")):
        parts.append(f'<text x="{x}" y="272">{label}</text>')
    for i, row in enumerate(rows):
        y = 300 + i * 26
        color, result = ("#116447", "PASS") if row["passed"] else ("#af2334", "FAIL")
        values = [row[k] for k in ("expected", "measured", "delta", "tolerance")]
        labels = [row["name"], *("missing" if v is None else f"{v:.8g}" for v in values), result]
        for x, label in zip(columns, labels):
            parts.append(f'<text x="{x}" y="{y}" fill="{color}">{escape(label)}</text>')
    return "\n".join([*parts, "</g></svg>", ""])


def _output(path, draft, suffix):
    candidate = Path(path).absolute()
    if (".." in candidate.parts or candidate.suffix.lower() != suffix
            or any(s.casefold() == "inputs" for s in candidate.parts)
            or draft.parent.parts[-2:] != ("work", "geometry")):
        raise ValueError("invalid_dimension_output")
    return resolve_confined_path(candidate, [draft.parent])


def audit_draft_dimensions(plan: ParametricDomainPlan, draft_path, measured_features, *,
                           rel_tol=1e-4, abs_tol_m=1e-6, output_check_path=None, svg_sheet_path=None):
    """Compare independent SI measurements, never inferring missing data from the plan.

    Supply extent_m, area_m2 (2D) or volume_m3 (3D), region_count and ports
    keyed by name with area_m2 and normal. Supply non-envelope dimensions in
    dimensions_m and CHT volumes by role in region_volumes_m3.
    """
    plan.validate_binding()
    if any(not _number(t) or t < 0 for t in (rel_tol, abs_tol_m)):
        raise ValueError("invalid_tolerance")
    draft = Path(draft_path).absolute()
    if ".." in draft.parts or draft.suffix.lower() not in (".step", ".stp"):
        raise ValueError("invalid_draft_path")
    draft = resolve_confined_path(draft, [draft.anchor], must_exist=True)
    file_stamp(draft, exclusive=True)
    audit = audit_step_file(draft)
    features = _mapping(measured_features)
    rows = _measurements(plan, features, rel_tol, abs_tol_m)
    status, verdict = "failed", Verdict.FAIL
    if valid_step(plan, audit):
        if measured_features is None or measured_features == {}:
            status, verdict = "incomplete", Verdict.UNKNOWN
        elif (features.get("draft_sha256", audit["sha256"]) == audit["sha256"]
              and features.get("coord_unit", "m") == "m" and all(r["passed"] for r in rows)):
            status, verdict = "verified", MECHANICAL_MAX_VERDICT
    record = dict(
        draft_sha256=audit["sha256"], plan_digest=plan.plan_digest, verdict=verdict,
        length_unit=audit["length_unit"],
        ai_check=dict(status=status, step_audit=audit, measurements=rows, rel_tol=rel_tol, abs_tol_m=abs_tol_m),
        human_signoff=dict(approved=False, reviewer=""),
    )
    if svg_sheet_path is not None:
        atomic_write_text(_output(svg_sheet_path, draft, ".svg"), _sheet(plan, record))
    if output_check_path is not None:
        atomic_write_json(_output(output_check_path, draft, ".json"), record)
    return record


@dataclass(frozen=True, slots=True)
class GeometryHandoff:
    """Store snapshots so mutating a returned IR model cannot change this binding."""
    plan_digest: str
    _source_json: str
    _intent_json: str

    @property
    def source(self) -> SourceSpec:
        return SourceSpec.model_validate_json(self._source_json)

    @property
    def mesh_intent(self) -> MeshIntentSpec:
        return MeshIntentSpec.model_validate_json(self._intent_json)


_MISMATCH = "PROMOTED_GEOMETRY_HASH_MISMATCH"


def _evidence(root, relative, prefix):
    if (not isinstance(relative, str) or not relative.startswith(prefix + "/")
            or "\\" in relative or ".." in Path(relative).parts or Path(relative).as_posix() != relative):
        raise ValueError("INVALID_PROMOTION_PATH")
    path = resolve_confined_path(relative, [root], must_exist=True)
    if not path.is_relative_to(root / prefix) or path.relative_to(root).as_posix() != relative:
        raise ValueError("INVALID_PROMOTION_PATH")
    file_stamp(path, exclusive=True)
    return path


def _check_manifests(root, entry):
    # manager.promote_geometry uses the singular name. Also check an additional
    # inputs_manifest when supplied, never letting it replace manager evidence.
    for name in ("input_manifest.json", "inputs_manifest.json"):
        path = resolve_confined_path("inputs/" + name, [root])
        if name == "inputs_manifest.json" and not path.exists():
            continue
        file_stamp(path, exclusive=True)
        entries = _mapping(json.loads(path.read_bytes())).get("entries")
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError(_MISMATCH)
        matches = [e for e in entries if e.get("rel_path") == entry["rel_path"]]
        if name == "input_manifest.json":
            if len(matches) != 1 or matches[0] != entry:
                raise ValueError(_MISMATCH)
        for match in matches:
            if (match.get("sha256") != entry["sha256"]
                    or any(match[k] != entry.get(k) for k in
                           ("dimension_check_sha256", "dimension_check_rel_path") if k in match)):
                raise ValueError(_MISMATCH)


def handoff_promoted_geometry_to_mesh_intent(project_dir, promotion_record, plan, *,
                                             backend="fluent-watertight", sizing=None,
                                             boundary_layers=None, native_meshing_ops=None) -> GeometryHandoff:
    """Accept manager's promotion receipt or its entry and re-read the signed evidence."""
    plan.validate_binding()
    root = project_root(project_dir)
    record = _mapping(promotion_record)
    if "entry" in record and record.get("status") != "promoted":
        raise ValueError("PROMOTION_REQUIRED")
    entry = _mapping(record.get("entry", record))
    path = _evidence(root, entry.get("rel_path"), "inputs/geometry")
    if any(record[k] != entry.get(k) for k in ("rel_path", "sha256", "dimension_check_sha256") if k in record):
        raise ValueError(_MISMATCH)
    if entry.get("source_type") != "promoted_from_work_geometry" or entry.get("category") != "geometry":
        raise ValueError("PROMOTION_REQUIRED")
    if sha256_file(path) != entry.get("sha256"):
        raise ValueError(_MISMATCH)
    check_path = _evidence(root, entry.get("dimension_check_rel_path"), "work/geometry")
    raw = check_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry.get("dimension_check_sha256"):
        raise ValueError(_MISMATCH)
    _check_manifests(root, entry)
    check = _mapping(json.loads(raw))
    if check.get("draft_sha256") != entry["sha256"] or check.get("plan_digest") != plan.plan_digest:
        raise ValueError(_MISMATCH)
    signoff = _mapping(check.get("human_signoff"))
    reviewer = signoff.get("reviewer")
    if (_mapping(check.get("ai_check")).get("status") != "verified"
            or signoff.get("approved") is not True or not isinstance(reviewer, str)
            or not reviewer.strip() or reviewer.strip() != entry.get("human_reviewer")):
        raise ValueError("signoff_incomplete")
    audit = audit_step_file(path)
    if (audit["sha256"] != entry["sha256"] or not valid_step(plan, audit)
            or check.get("length_unit") != audit["length_unit"]):
        raise ValueError(_MISMATCH)

    planar = dict(two_dim_space="planar", planar_depth_m=1., reference_depth_m=1.) if plan.dimension == 2 else {}
    unit = "in" if audit["length_unit"] == "inch" else audit["length_unit"]
    source = SourceSpec(kind="cad", rel_path=entry["rel_path"], sha256=audit["sha256"],
                        dimension=plan.dimension, coord_unit=unit, **planar)
    intent = MeshIntentSpec(
        backend=backend,
        domain_extraction="multi_region_assembly" if len(plan.expected_regions) > 1 else "direct_fluid",
        region_rules=[dict(pattern=r.role, action=r.role) for r in plan.expected_regions],
        sizing=sizing, boundary_layers=[] if boundary_layers is None else boundary_layers,
        native_meshing_ops=[] if native_meshing_ops is None else native_meshing_ops,
    )
    return GeometryHandoff(plan.plan_digest, source.model_dump_json(), intent.model_dump_json())
