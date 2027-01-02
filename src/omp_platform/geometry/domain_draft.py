"""Bind an explicit domain choice to the native complement and its STEP round trip."""
import json
import math
from pathlib import Path
import re

from ._candidate_units import resolve_units
from ._domain_candidates import decide, validate_rules, verify, verify_solid
from .domain_io import Project, decode, digest, require, write
from .features import _EXTRACT, _point
from .step_audit import audit_step_file
from ..store import sha256_file

_PORTS = {"pressure-inlet", "velocity-inlet", "mass-flow-inlet", "pressure-outlet", "wall"}


def selection_rules(selection):
    require(selection.keys() == {"source_sha256", "candidate_id", "kind", "candidate_point_m",
                                 "ports", "fluid", "wall", "obstacles"}
            and selection["kind"] in ("through_passage", "sealed_cavity"), "invalid_domain_selection")
    _point(selection["candidate_point_m"])
    ports = selection["ports"]
    names = [selection["fluid"], selection["wall"], *ports, *selection["obstacles"].values()]
    require(all(isinstance(n, str) and re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,62}", n)
                for n in names), "invalid_zone_name")
    reserved = {"interior", "default", "default-interior", "solid"}
    require(len({n.lower() for n in names} | reserved) == len(names)+len(reserved), "zone_collision")
    require(all(p.keys() == {"type", "selector"} and p["type"] in _PORTS for p in ports.values()),
            "invalid_boundary_type")
    rules = {n: p["selector"] for n, p in ports.items()}
    validate_rules(rules)
    return rules


def bind(native, resolution, selection):
    point = _point(selection["candidate_point_m"])
    rules = selection_rules(selection)
    verify(native, resolution, point)
    result = decide(native["sources"], native["regions"], point, rules)
    require(result["status"] == "advisory" and result["selected_candidate"] == selection["candidate_id"],
            result.get("reason", "wrong_candidate"))
    item, = [i for i in native["regions"] if i["candidate_id"] == selection["candidate_id"]]
    require(selection["kind"] == item["kind"] and selection["source_sha256"] == item["source_sha256"]
            and set(selection["obstacles"]) == {str(o["material"]) for o in item["obstacles"]},
            "domain_inventory_mismatch")
    ports = {v: k for k, v in result["bindings"].items()}
    export = native["export"]
    verify_solid(export, 1, point)
    require(export["selection"]["inside"] and export["shells"] == item["shells"]
            and math.isclose(export["volume_m3"], item["volume_m3"], rel_tol=1e-6), "wrong_export")
    mapping = {}
    for f in item["faces"]:
        zone = selection["wall"]
        if f["kind"] == "opening":
            zone = ports[f["id"]]
        elif f["kind"] == "obstacle_wall":
            zone = selection["obstacles"][str(f["material"])]
        group = [g for g in export["faces"] if g["source_face"] == f["id"]]
        require(abs(sum(g["area_m2"] for g in group)/f["area_m2"]-1) <= 1e-6
                and all(g["material"] == f["material"] and g["kind"] == f["kind"] for g in group),
                "incomplete_export_group")
        mapping[f["id"]] = zone
    return mapping


def dimension(evidence, evidence_hash):
    return dict(schema_version=1, draft_sha256=evidence["draft_sha256"], evidence_sha256=evidence_hash,
                source=evidence["source"], units=evidence["units"], selection=evidence["selection"],
                mapping_sha256=digest(evidence["mapping"]), measurements=evidence["native"]["export"],
                ai_check=dict(status="verified"))


def draft(project, step, selection, executable):
    p = Project(project)
    source = p.registered(step, "direct_import")
    path = p.path(step)
    choice = p.read(selection)
    selection_rules(choice)
    require(source["sha256"] == choice["source_sha256"], "wrong_source")
    require(executable and Path(executable).is_file() and Path(executable).stem.lower() == "freecadcmd",
            "freecadcmd_not_found")
    audit = audit_step_file(path)
    units = resolve_units(path, audit)
    with p.slot(), p.stage("geometry") as (stage, target):
        out = stage / "domain.step"
        env = dict(OMP_STEP_INPUT=path, OMP_CAD_READER=Path(__file__).with_name("freecad_worker.py"),
                   OMP_CAD_DOMAIN="candidates", OMP_DOMAIN_POINT=json.dumps(choice["candidate_point_m"]),
                   OMP_SELECTED_STEP=out)
        stdout, stderr = p.run([str(Path(executable).resolve()), "-c", _EXTRACT], env, 90)
        marker = b"OMP_FEATURES="
        require(stdout.count(marker) == 1 and marker not in stderr, "unverified_geometry_read")
        native = decode(stdout.split(marker)[1].splitlines()[0])
        require("blocked" not in native, native.get("blocked"))
        mapping = bind(native, units, choice)
        exported = resolve_units(out, audit_step_file(out))
        require(exported["model_unit"] == "mm", "draft_unit_mismatch")
        evidence = dict(project=str(p.root), directory=p.relative(target), source=source,
                        source_audit=audit, units=units, draft_units=exported, native=native,
                        selection_path=p.relative(p.path(selection)), selection_sha256=p.observe(selection),
                        selection=choice, mapping=mapping, draft_sha256=sha256_file(out))
        write(stage / "domain-evidence.json", evidence)
        check = dimension(evidence, digest(evidence))
        write(stage / "dimension-check.json", dict(check, human_signoff=dict(approved=False)))
    return dict(status="draft_created", directory=p.relative(target), draft_sha256=check["draft_sha256"],
                human_signoff_required=True, geometry_promoted=False, mesh_qualified=False)


def signed_geometry(p, geometry):
    require(not Path(geometry).is_absolute(), "expected_relative_geometry")
    entry = p.registered(geometry, "promoted_from_work_geometry")
    draft_path = p.path(entry["draft_rel_path"])
    folder = draft_path.parent
    require(folder.parent == p.root / "work/geometry" and draft_path.name == "domain.step"
            and p.observe(draft_path) == entry["sha256"], "changed_draft")
    check_path = folder / "dimension-check.json"
    require(entry["dimension_check_rel_path"] == p.relative(check_path)
            and p.observe(check_path) == entry["dimension_check_sha256"], "changed_signoff")
    check = p.read(check_path)
    human = check.pop("human_signoff")
    require(human["approved"] is True and isinstance(human["reviewer"], str)
            and human["reviewer"].strip() == entry["human_reviewer"] and entry["human_reviewer"]
            and entry["operator"].strip(), "incomplete_signoff")
    file = folder / "domain-evidence.json"
    ev = p.read(file)
    require(ev["project"] == str(p.root) and ev["directory"] == p.relative(folder)
            and ev["draft_sha256"] == entry["sha256"]
            and digest(check) == digest(dimension(ev, p.observe(file))), "invalid_domain_binding")
    src = p.registered(ev["source"]["rel_path"], "direct_import")
    path = p.path(src["rel_path"])
    audit = audit_step_file(path)
    require(src == ev["source"] and audit == ev["source_audit"] and resolve_units(path, audit) == ev["units"]
            and resolve_units(draft_path, audit_step_file(draft_path)) == ev["draft_units"]
            and ev["draft_units"]["model_unit"] == "mm", "changed_geometry_proof")
    choice = p.read(ev["selection_path"])
    require(p.observe(ev["selection_path"]) == ev["selection_sha256"] and choice == ev["selection"]
            and bind(ev["native"], ev["units"], choice) == ev["mapping"], "changed_selection")
    return dict(promoted=entry, selection=choice, mapping=ev["mapping"], cad=ev["native"]["export"],
                evidence_sha256=p.observe(file))
