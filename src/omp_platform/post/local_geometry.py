"""Analytical geometry and per-branch partitions for paired sizing studies."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from ..tx.case_spec_ir import is_finite_number


def _vector(value):
    if not isinstance(value, list) or len(value) != 3 or not all(map(is_finite_number, value)):
        raise ValueError("invalid_geometry_vector")
    return np.asarray(value, dtype=float)


def _positive(value):
    if not is_finite_number(value) or value <= 0:
        raise ValueError("positive_geometry_length_required")
    return value


@dataclass(frozen=True)
class Branch:
    kind: str
    root: np.ndarray
    normal: np.ndarray
    length: float
    radius: float

    @property
    def end(self):
        return self.root + self.length * self.normal

    def contains(self, samples):
        delta = samples - self.root
        along = delta @ self.normal
        distance = np.linalg.norm(delta - along[:, None] * self.normal, axis=1)
        return (along >= -1.e-10) & (along <= self.length + 1.e-10) & (distance <= self.radius + 1.e-10)


def branch_masks(samples, far, branches):
    """Count each far centroid or edge midpoint in exactly one straight branch."""
    indices = np.flatnonzero(far)
    covered = np.zeros(len(indices), dtype=int)
    result = {}
    for name, branch in branches.items():
        inside = branch.contains(samples[indices])
        mask = np.zeros(len(samples), dtype=bool)
        mask[indices[inside]] = True
        result["branch:" + name] = mask
        covered += inside
    if not np.all(covered == 1):
        raise ValueError("ambiguous_or_uncovered_far_sample")
    return result


def _wall_match(faces, expected):
    remaining = list(faces)
    for surface, loops, area, center, normal in expected:
        found = [i for i, f in enumerate(remaining)
                 if f["surface"] == surface and f["loops"] == loops
                 and math.isclose(f["area_m2"], area, rel_tol=1.e-6)
                 and math.dist(f["centroid_m"], center) < 1.e-7
                 and (normal is None or math.dist(f["outward_normal"], normal) < 1.e-7)]
        if len(found) != 1:
            raise ValueError("unmatched_cad_wall")
        remaining.pop(found[0])
    if remaining:
        raise ValueError("unexpected_cad_wall")


@dataclass(frozen=True)
class Passage:
    origin: np.ndarray
    axis: np.ndarray
    length: float
    radius: float
    branches: dict[str, Branch]

    def verify(self, params):
        """Match each opening by role, geometry and orientation, and every wall once."""
        cad = params["cad"]
        wall = params["recipe"]["remaining_wall"]
        if params["kinds"][wall] != "wall" or cad["roles"].keys() != params["kinds"].keys():
            raise ValueError("wrong_wall_or_port_inventory")
        volume = math.pi * self.radius**2 * self.length
        caps = {k: v for k, v in cad["roles"].items() if k != wall}
        if self.branches:
            if set(caps) != set(self.branches):
                raise ValueError("unmatched_branch_roles")
            expected = {name: (branch.kind, branch.end, branch.normal, branch.radius)
                        for name, branch in self.branches.items()}
        else:
            if len(caps) != 2:
                raise ValueError("expected_two_caps")
            expected = {}
            for role in caps:
                kind = params["kinds"][role]
                inlet = kind == "velocity-inlet"
                expected[role] = (kind, self.origin if inlet else self.origin + self.length*self.axis,
                                  -self.axis if inlet else self.axis, self.radius)
            if {v[0] for v in expected.values()} != {"velocity-inlet", "pressure-outlet"}:
                raise ValueError("required_inlet_and_outlet")
        for role, (kind, center, normal, radius) in expected.items():
            if len(caps[role]) != 1 or params["kinds"][role] != kind:
                raise ValueError("wrong_port_role")
            cap = caps[role][0]
            if (cap["planar"] is not True or cap["surface"] != "Plane" or cap["loops"] != 1
                    or not math.isclose(cap["perimeter_m"], 2*math.pi*radius, rel_tol=1.e-6)
                    or not math.dist(cap["centroid_m"], center) < 1.e-7
                    or not math.isclose(cap["area_m2"], math.pi*radius**2, rel_tol=1.e-6)
                    or not math.dist(cap["outward_normal"], normal) < 1.e-7):
                raise ValueError("wrong_analytic_port")
        walls = [("Cylinder", 1, 2*math.pi*self.radius*self.length,
                  self.origin + .5*self.length*self.axis, None)]
        if self.branches:
            for b in self.branches.values():
                volume += math.pi * b.radius**2 * b.length
                walls.append(("Cylinder", 1, 2*math.pi*b.radius*b.length, (b.root+b.end)/2, None))
            for end in (0, 1):
                center = self.origin + end*self.length*self.axis
                normal = (2*end-1)*self.axis
                holes = [b for b in self.branches.values() if b.normal @ normal > 0]
                area = self.radius**2 - math.fsum(b.radius**2 for b in holes)
                moment = sum(b.radius**2 * (b.root-center) for b in holes)
                walls.append(("Plane", 1+len(holes), math.pi*area, center-moment/area, normal))
        _wall_match(cad["roles"][wall], walls)
        if not math.isclose(cad["volume_m3"], volume, rel_tol=1.e-6):
            raise ValueError("wrong_analytic_volume")
        return volume


def passage(plan, width):
    geo, cfg = plan["geometry"], plan["controls"]
    ball, = plan["local"]
    origin = _vector(geo["origin_mm"]) * .001
    vector = _vector(geo["axis_mm"]) * .001
    length = _positive(math.hypot(*vector))
    axis = vector / length
    radius = _positive(geo["radius_mm"]) * .001
    delta = _vector(ball["center_m"]) - origin
    axial = float(delta @ axis)
    radial = float(np.linalg.norm(delta - axial*axis))
    r = _positive(ball["radius_m"])
    thickness = cfg["first_height_m"] * math.fsum(cfg["growth"]**i for i in range(cfg["layers"]))
    if (not width > 0 or not cfg["min_size_m"] <= _positive(ball["size_m"]) < cfg["max_size_m"]
            or min(axial, length-axial, radius-radial-thickness) <= r+width):
        raise ValueError("requires_interior_refinement_ball")
    branches = {}
    if geo["kind"] == "round_plenum":
        far = plan["screen"]["far_radius_multiple"] * r
        if not far > math.hypot(max(axial, length-axial), radial + radius):
            raise ValueError("far_field_intersects_chamber")
        for name, spec in geo["branches"].items():
            kind = spec["kind"]
            if kind not in {"velocity-inlet", "pressure-outlet"}:
                raise ValueError("invalid_branch_kind")
            end = int(kind == "pressure-outlet")
            offset = _vector(spec["offset_mm"]) * .001
            root = origin + end*vector + offset
            b = Branch(kind, root, (2*end-1)*axis, .001*_positive(spec["length_mm"]),
                       .001*_positive(spec["radius_mm"]))
            if (abs(offset @ axis) > 1.e-10 or b.radius <= thickness
                    or np.linalg.norm(offset) + b.radius + 2*thickness >= radius
                    or any(math.dist(root, other.root) <= other.radius + b.radius + 2*thickness
                           for other in branches.values() if other.kind == kind)):
                raise ValueError("invalid_or_overlapping_branch")
            branches[name] = b
        if len(branches) < 3 or len({b.kind for b in branches.values()}) != 2:
            raise ValueError("multiport_end_groups_required")
    elif geo["kind"] != "cylinder" or "branches" in geo:
        raise ValueError("unsupported_sizing_geometry")
    return Passage(origin, axis, length, radius, branches)
