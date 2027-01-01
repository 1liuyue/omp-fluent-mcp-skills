"""Validate native evidence before applying any geometric or semantic filter."""
import hashlib
import json
import math
import re

from .features import _match_openings, _opening_assignment, match_faces
from ..verdicts import Verdict

FLAGS = dict(read_only=True, promoted=False, requires_geometry_signoff=True,
             mesh_qualified=False, physical_verdict=Verdict.UNKNOWN.value)


def check(condition):
    if not condition:
        raise ValueError("inconsistent_domain_evidence")


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def positive(value):
    return number(value) and value > 0


def vector(value):
    return isinstance(value, list) and len(value) == 3 and all(map(number, value))


def normal(value):
    return vector(value) and abs(math.hypot(*value) - 1) <= 1e-8


def close(a, b):
    return positive(a) and positive(b) and abs(a - b) <= 1e-8 * b


def validate_rules(rules):
    match_faces([], rules)
    for role, rule in rules.items():
        if (not isinstance(role, str) or not role.strip() or role.strip() != role
                or any(not isinstance(rule[k], str) or not rule[k].strip()
                       for k in ("surface", "id") if k in rule)
                or ("id" in rule and not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", rule["id"]))
                or ("normal" in rule and not normal(rule["normal"]))):
            raise ValueError("invalid_port_selector")


def verify_point(probe, expected=None):
    check(vector(probe["point_m"]) and type(probe["inside"]) is bool
          and positive(probe["tolerance_m"]) and probe["tolerance_m"] >= 1e-10
          and number(probe["clearance_m"]) and probe["clearance_m"] >= 0
          and (not probe["inside"] or probe["clearance_m"] > probe["tolerance_m"]))
    if expected is None:
        check(probe["inside"])
    else:
        check(math.dist(probe["point_m"], expected) <= 1e-14 * math.hypot(*expected))


def verify_solid(item, index, point):
    check(type(item["region"]) is int and item["region"] == index and item["valid"] is True
          and item["closed"] is True and positive(item["volume_m3"])
          and type(item["shells"]) is int and item["shells"] >= 1
          and type(item["face_count"]) is int and isinstance(item["faces"], list)
          and item["face_count"] == len(item["faces"]) > 0)
    verify_point(item["witness"])
    if point is not None:
        verify_point(item["selection"], point)
    else:
        check("selection" not in item)
    lo, hi = item["bbox_m"]
    check(vector(lo) and vector(hi) and all(a < b for a, b in zip(lo, hi)))
    for coords in [item["centroid_m"], item["witness"]["point_m"]]:
        check(vector(coords) and all(a <= c <= b for a, c, b in zip(lo, coords, hi)))
    for j, f in enumerate(item["faces"], 1):
        check(f["id"] == f"{index}:{j}" and positive(f["area_m2"]) and vector(f["centroid_m"])
              and isinstance(f["surface"], str) and f["surface"]
              and f["planar"] is (f["surface"] == "Plane")
              and (normal(f["outward_normal"]) if f["planar"] else f["outward_normal"] is None)
              and type(f["loops"]) is int and f["loops"] > 0)
    check(close(math.fsum(f["area_m2"] for f in item["faces"]), item["area_m2"]))


def identify(item, kind, resolution):
    # Native numbering and face order are local to this import.
    faces = sorted((f["kind"], f["surface"], f["area_m2"], f["centroid_m"], f["outward_normal"])
                   for f in item["faces"])
    description = [resolution["sha256"], kind, item["volume_m3"], item["centroid_m"], item["bbox_m"], faces]
    key = hashlib.sha256(json.dumps(description, allow_nan=False).encode()).hexdigest()
    item.update(candidate_id=key, kind=kind, source_sha256=resolution["sha256"],
                source_unit=resolution["model_unit"], frame="OCCT_global_SI", geometry_verified=True,
                exclusions=[], missing_evidence=[])


def verify_balance(entry, limit):
    a, b, scale = (entry[k] for k in ("before_m3", "after_m3", "scale_m3"))
    check(all(map(positive, [a, b, scale])) and number(entry["relative_error"])
          and 0 <= entry["relative_error"] <= limit and abs(a-b) / scale <= limit)


def verify(data, resolution, point):
    source, sources = data["source"], data["sources"]
    groups, regions = data["materials"], data["regions"]
    check(data["native_unit"] == "mm" and data["sha256"] == resolution["sha256"]
          and source["valid"] is True and source["sewn"] is False
          and all(type(source[k]) is int for k in ("solids", "faces", "shells"))
          and 1 <= source["solids"] == len(sources) <= 32 and 1 <= source["faces"] <= 4096
          and len(regions) <= 64 and isinstance(regions, list) and isinstance(groups, list))
    for i, item in enumerate(sources, 1):
        verify_solid(item, i, point)
        check(all(f["kind"] == "source_surface" for f in item["faces"]))
        identify(item, "source_body", resolution)
        item.update(opening_count=0, openings=[], obstacles=[], walls=[])
        item["missing_evidence"].append("source_body_fluid_intent")
    check(sum(s["face_count"] for s in sources) == source["faces"]
          and sum(s["shells"] for s in sources) == source["shells"])
    check(sorted(n for g in groups for n in g["sources"]) == list(range(1, len(sources)+1)))
    for g in groups:
        check(vector(g["centroid_m"]) and positive(g["outer_area_m2"])
              and all(type(n) is int for n in g["sources"])
              and close(math.fsum(sources[n-1]["volume_m3"] for n in g["sources"]), g["volume_m3"]))
    verify_point(data["exterior_probe"])
    verify_balance(data["conservation"], 1e-8)
    owners, raw, ports = data["unsealed_owners"], data["unsealed_volumes_m3"], data["opening_regions"]
    check(raw and all(map(positive, raw)) and positive(data["exterior_volume_m3"])
          and len(owners) == len(data["overlap_ratios"]) == len(regions)
          and all(number(x) and 0 <= x <= 1e-9 for x in data["overlap_ratios"])
          and all(type(x) is int for x in owners + ports)
          and sorted(x for x in owners if x) == list(range(1, len(raw)))
          and type(data["rim_count"]) is int and type(data["internal_sections"]) is int
          and 0 <= data["internal_sections"] <= data["rim_count"] <= 128
          and data["rim_count"] == len(ports) + data["internal_sections"]
          and len(data["partitions"]) == (1 + bool(data["internal_sections"]) if data["rim_count"] else 0))
    for entry in data["partitions"]:
        verify_balance(entry, 1e-7)
        check(close(entry["scale_m3"], math.fsum(s["volume_m3"] for i, s in enumerate(regions, 1)
                                                if not ports or i in ports)))
    seen = {}
    for i, item in enumerate(regions, 1):
        verify_solid(item, i, point)
        openings, walls, obstacles = [], [], {}
        for f in item["faces"]:
            m = f["material"]
            check(type(m) is int and 1 <= m <= len(groups) and close(f["covered_m2"], f["area_m2"]))
            if f["kind"] == "opening":
                check(f["planar"] and f["loops"] == 1 and type(f["rim"]) is int and f["rim"] not in seen
                      and close(f["covered_m2"], f["rim_area_m2"]) and normal(f["rim_normal"])
                      and math.sumprod(f["rim_normal"], f["outward_normal"]) >= 1 - 1e-8)
                seen[f["rim"]] = i
                openings.append(f)
            else:
                check(f["kind"] in ("wall", "obstacle_wall") and "rim" not in f)
                walls.append(f)
                if f["kind"] == "obstacle_wall":
                    obstacles.setdefault(m, []).append(f)
        check(walls and len(obstacles) + 1 == item["shells"])
        inserts = []
        for m, faces in obstacles.items():
            group = groups[m-1]
            area = math.fsum(f["area_m2"] for f in faces)
            check(close(area, group["outer_area_m2"]))
            inserts.append(dict(material=m, region=i, area_m2=area, centroid_m=group["centroid_m"],
                                sources=group["sources"], walls=[f["id"] for f in faces]))
        owner = owners[i-1]
        check((owner == 0) == bool(openings) and (not owner or close(raw[owner], item["volume_m3"])))
        kind = ("through_passage" if len(openings) >= 2 else
                "single_opening_pocket" if openings else "sealed_cavity")
        item.update(openings=openings, opening_count=len(openings), obstacles=inserts,
                    walls=[f["id"] for f in walls], wall_area_m2=math.fsum(f["area_m2"] for f in walls))
        identify(item, kind, resolution)
    check(seen == dict(enumerate(ports, 1)))
    for m, group in enumerate(groups, 1):
        external = group["external_m2"]
        check(number(external) and external >= 0)
        walls = math.fsum(f["covered_m2"] for s in regions for f in s["faces"]
                          if f["material"] == m and f["kind"] != "opening")
        check(close(external + walls, group["area_m2"]))


def port_match(faces, rules):
    physical = {name: {k: v for k, v in rule.items() if k != "id"} for name, rule in rules.items()}
    # An index without a physical constraint cannot eliminate another candidate.
    anchors = {name: rule or {"surface": "Plane"} for name, rule in physical.items()}
    result = _match_openings(faces, anchors)
    if len(faces) != len(rules):
        reason = "role_count_mismatch"
    elif not result["bindings"]:
        _, ambiguous = _opening_assignment(result["candidates"])
        reason = "interchangeable_openings" if ambiguous else "no_complete_assignment"
    elif not all(physical.values()):
        reason = "physical_opening_anchors_required"
    elif result["bindings"] != _match_openings(faces, rules)["bindings"]:
        reason = "face_id_conflicts_with_geometry"
    else:
        return result
    return dict(result, reason=reason, bindings={}, status="confirmation_required",
                alternatives=result["alternatives"] or faces)


def distinguish(faces):
    for key, delta in (("centroid_m", 2e-8), ("outward_normal", 2e-6)):
        if len(faces) > 1 and all(math.dist(f[key], other[key]) > delta
                                  for i, f in enumerate(faces) for other in faces[:i]):
            return "centroid_m" if key == "centroid_m" else "normal"
    return "provide_distinct_physical_port_constraints"


def decide(sources, regions, point, rules):
    questions = []
    result = dict(status="confirmation_required", bindings={}, selected_candidate=None,
                  candidates=regions, source_bodies=sources, clarifications=questions)

    def ask(subject, reason, options, evidence):
        questions.append(dict(subject=subject, reason=reason, alternatives=options, requested_evidence=evidence))
        result["reason"] = reason
        return result

    if not regions:
        if point is not None:
            result.update(status="blocked", source_hits=[s["region"] for s in sources
                                                         if s["selection"]["inside"]])
        return ask("domain", "no_internal_region", [s["candidate_id"] for s in sources],
                   "confirm_source_body_intent_or_supply_closed_planar_rims")
    pool = []
    for item in regions:
        if point is not None and not item["selection"]["inside"]:
            item["exclusions"].append("point_not_strictly_inside")
        if rules:
            match = port_match(item["openings"], rules)
            item["port_constraints"] = match
            if match.get("reason") in ("role_count_mismatch", "no_complete_assignment"):
                item["exclusions"].append(match["reason"])
        if not item["exclusions"]:
            pool.append(item)
    if point is not None:
        hits = [s for s in regions if s["selection"]["inside"]]
        bodies = [s["region"] for s in sources if s["selection"]["inside"]]
        if len(hits) != 1 or bodies:
            result.update(status="blocked", source_hits=bodies)
            reason = ("conflicting_interpretations" if hits else
                      "point_in_material" if bodies else "point_not_strictly_inside")
            return ask("candidate_point_m", reason, [s["witness"] for s in regions], "strict_interior_point_m")
        pool = hits
    if not pool and len(regions) == 1:
        pool = regions
    if len(pool) != 1:
        options = [dict(candidate_id=s["candidate_id"], kind=s["kind"], volume_m3=s["volume_m3"],
                        opening_count=s["opening_count"], candidate_point_m=s["witness"]["point_m"],
                        exclusions=s["exclusions"]) for s in pool or regions]
        return ask("domain", "multiple_domains" if pool else "no_matching_port_inventory", options,
                   "candidate_point_m" if pool else "correct_port_count_and_constraints")
    item, = pool
    key = item["candidate_id"]
    if sum(s["candidate_id"] == key for s in regions) != 1:
        return ask("domain", "geometry_signature_collision", [s["witness"] for s in regions],
                   "distinct_geometry_required")
    result["selected_candidate"] = key
    if rules:
        match = item["port_constraints"]
        if not match["bindings"]:
            reason, options = match["reason"], match["alternatives"]
            evidence = {"role_count_mismatch": "one_role_per_opening",
                        "face_id_conflicts_with_geometry": "remove_stale_face_id"}.get(
                            reason, distinguish(options))
            return ask("port_roles", reason, options, evidence)
    if item["kind"] == "single_opening_pocket":
        return ask("domain", "confirm_single_opening_pocket", item["openings"], "confirm_pocket_intent")
    if item["openings"] and not rules:
        item["missing_evidence"].append("port_roles")
        return ask("port_roles", "unbound_openings", item["openings"], distinguish(item["openings"]))
    if not item["openings"] and point is None:
        return ask("domain", "confirm_enclosed_fluid", [item["witness"]], "candidate_point_m")
    result.update(status="advisory", bindings=item["port_constraints"]["bindings"] if rules else {})
    return result
