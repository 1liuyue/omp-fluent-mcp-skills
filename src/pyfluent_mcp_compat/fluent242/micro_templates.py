"""Small, dimensionless structured grids for the seven supported v4 role graphs."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
import math

from omp_platform.spec_identity import canonical_digest


class TemplateKind(StrEnum):
    PLANAR = "planar_2d"
    AXISYMMETRIC = "axisymmetric_2d"
    SINGLE = "single_fluid_3d"
    CHT = "conformal_cht_3d"
    NCI = "nonconformal_nci_3d"
    PERIODIC = "periodic_block_3d"
    SLIDING = "sliding_cylinders_3d"


class TopologyError(ValueError):
    pass


INCOMPLETE = "MQ_TOPOLOGY_INCOMPLETE"
UNSUPPORTED = "MQ_TOPOLOGY_UNSUPPORTED"
MISMATCH = "MQ_TOPOLOGY_MISMATCH"
BOUNDARIES = frozenset(("velocity-inlet", "mass-flow-inlet", "pressure-inlet", "pressure-outlet",
                        "outflow", "pressure-far-field", "wall", "symmetry", "axis", "fan", "porous-jump"))


@dataclass(frozen=True)
class TopologySignature:
    dimension: int
    two_dim_space: str | None
    region_kinds: tuple[str, ...]
    # Canonical vertex indices preserve incidence, including two identical fluid roles.
    interface_edges: tuple[tuple[int, int, str, str], ...]
    boundary_kinds: tuple[str, ...]
    boundary_owners: tuple[tuple[int, str], ...]
    periodic_mode: str
    motion_mode: str
    mesh_interfaces_mode: str

    @property
    def topology_sha256(self) -> str:
        return canonical_digest(asdict(self))


def _require(ok, code=INCOMPLETE):
    if not ok:
        raise TopologyError(code)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _direction(v):
    return isinstance(v, (list, tuple)) and len(v) == 3 and all(map(_number, v)) and any(v)


def _signature(spec):
    source, top = spec["source"], spec["topology"]
    dimension, space = source["dimension"], source.get("two_dim_space")
    _require(type(dimension) is int and dimension in (2, 3))
    _require(space in ("axisymmetric", "planar") if dimension == 2 else space is None)
    regions = top["regions"]
    _require(regions)
    _require(len(regions) <= 2, UNSUPPORTED)
    zones = set()

    def bind(zone):
        _require(isinstance(zone, str) and zone.strip())
        _require(zone not in zones, MISMATCH)
        zones.add(zone)

    moving = []
    owned = {name: [] for name in regions}
    for name, region in regions.items():
        bind(region["zone"])
        _require(region["kind"] in ("fluid", "solid"))
        motion = region.get("motion")
        if motion is not None:
            _require(motion["kind"] == "sliding", UNSUPPORTED)
            _require(_direction(motion["axis"]) and _number(motion["angular_speed_rad_s"]))
            _require(motion["angular_speed_rad_s"] != 0 and motion.get("velocity_m_s") is None, UNSUPPORTED)
            moving.append(name)
    _require(len(moving) <= 1, UNSUPPORTED)
    boundaries = spec.get("expanded_boundaries", spec["boundaries"])
    _require(isinstance(boundaries, dict))
    _require(not spec.get("boundary_defaults") or "expanded_boundaries" in spec)
    unbound = []
    for bc in boundaries.values():
        bind(bc["zone"])
        kind, owner = bc["kind"], bc.get("region")
        _require(kind in BOUNDARIES, UNSUPPORTED)
        if owner is None and len(regions) == 1:
            owner = next(iter(regions))
        if owner is None:
            unbound.append(kind)
        else:
            _require(owner in regions, MISMATCH)
            _require(regions[owner]["kind"] == "fluid" or kind in ("wall", "symmetry"), MISMATCH)
            owned[owner].append(kind)
    # At most two vertices, with no loops. Tied vertex labels are interchangeable.
    order = sorted(regions, key=lambda n: (regions[n]["kind"], n not in moving, sorted(owned[n])))
    owners = tuple(sorted([(-1, k) for k in unbound] +
                          [(i, k) for i, n in enumerate(order) for k in owned[n]]))
    kinds = tuple(sorted(k for _, k in owners))
    if space == "axisymmetric":
        _require("axis" in kinds)
    else:
        _require("axis" not in kinds, MISMATCH)

    edges = []
    for edge in top.get("interfaces", {}).values():
        ends, sides, conformal = edge["regions"], edge["zones"], edge["conformal"]
        _require(isinstance(ends, (list, tuple)) and len(ends) == 2)
        _require(ends[0] != ends[1] and all(n in regions for n in ends), MISMATCH)
        _require(type(conformal) is bool and isinstance(sides, (list, tuple)))
        _require(len(sides) in ((1, 2) if conformal else (2,)))
        for side in sides:
            bind(side)
        a, b = sorted(order.index(n) for n in ends)
        edges.append((a, b, edge["kind"], "conformal" if conformal else "nonconformal"))
    mode = top.get("mesh_interfaces_mode", "explicit")
    _require(mode in ("explicit", "prepaired-nci"), UNSUPPORTED)
    if mode == "prepaired-nci":
        _require(edges)
        _require(all(e[-1] == "nonconformal" for e in edges), MISMATCH)
    pairs = top.get("periodic_pairs", {})
    _require(len(pairs) <= 1, UNSUPPORTED)
    periodic = "none"
    for pair in pairs.values():
        bind(pair["zone"])
        bind(pair["shadow_zone"])
        periodic = pair["kind"]
        if periodic == "translational":
            _require(_direction(pair["translation_m"]))
            _require(all(pair.get(k) is None for k in ("axis", "angle_deg", "origin_m")), MISMATCH)
        else:
            _require(periodic == "rotational", UNSUPPORTED)
            _require(_direction(pair["axis"]) and _number(pair["angle_deg"]) and 0 < abs(pair["angle_deg"]) < 360)
            _require(pair.get("translation_m") is None, MISMATCH)
    return TopologySignature(dimension, space, tuple(regions[n]["kind"] for n in order),
                             tuple(sorted(edges)), kinds, owners, periodic,
                             "sliding" if moving else "none", mode)


def extract_topology_signature(spec) -> TopologySignature:
    """Accept a CaseGraphSpec or the compiler's frozen spec mapping."""
    try:
        return _signature(spec if isinstance(spec, dict) else spec.model_dump(exclude_none=True))
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise TopologyError(INCOMPLETE) from exc


@dataclass(frozen=True)
class MicroTemplate:
    kind: TemplateKind
    dimension: int
    space: str | None = None
    # Each alternative is a complete labelled two-vertex graph.
    connections: tuple[tuple[str, str, str], ...] = ()
    periodic_modes: tuple[str, ...] = ("none",)
    motion: str = "none"
    revision: int = 1

    def matches(self, sig: TopologySignature) -> bool:
        if (sig.dimension != self.dimension or sig.two_dim_space != self.space
                or sig.periodic_mode not in self.periodic_modes or sig.motion_mode != self.motion
                or ("axis" in sig.boundary_kinds) != (self.space == "axisymmetric")):
            return False
        if not self.connections:
            return sig.region_kinds == ("fluid",) and not sig.interface_edges
        return any(sig.region_kinds == ("fluid", other) and
                   sig.interface_edges == ((0, 1, kind, mode),)
                   for other, kind, mode in self.connections)


TEMPLATES = (
    MicroTemplate(TemplateKind.PLANAR, 2, "planar"),
    MicroTemplate(TemplateKind.AXISYMMETRIC, 2, "axisymmetric"),
    MicroTemplate(TemplateKind.SINGLE, 3),
    MicroTemplate(TemplateKind.CHT, 3, connections=(("solid", "thermal-contact", "conformal"),)),
    MicroTemplate(TemplateKind.NCI, 3, connections=(("fluid", "fluid-continuity", "nonconformal"),
                                                   ("solid", "thermal-contact", "nonconformal"))),
    MicroTemplate(TemplateKind.PERIODIC, 3, periodic_modes=("translational", "rotational")),
    MicroTemplate(TemplateKind.SLIDING, 3, connections=(("fluid", "sliding-mesh", "nonconformal"),),
                  motion="sliding"),
)


def select_template(signature: TopologySignature, templates=TEMPLATES) -> MicroTemplate:
    matches = [t for t in templates if t.matches(signature)]
    _require(matches, UNSUPPORTED)
    _require(len(matches) == 1, "MQ_TOPOLOGY_AMBIGUOUS")
    return matches[0]


@dataclass(frozen=True)
class Block:
    """Linear tensor product axes in (x,y[,z]) or (radius,theta,z), angles in radians."""
    kind: str
    shape: tuple[int, ...]
    bounds: tuple[tuple[float, float], ...]
    cylindrical: bool = False
    motion: str = "none"

    def coordinates(self):
        return tuple(tuple(lo + (hi - lo) * i / n for i in range(n + 1))
                     for n, (lo, hi) in zip(self.shape, self.bounds, strict=True))


@dataclass(frozen=True)
class StructuredMesh:
    signature: TopologySignature
    blocks: tuple[Block, ...]
    # Logical faces: block number, coordinate axis, low (-) or high (+).
    connections: tuple[tuple[str, str, str], ...]
    axis_face: str | None = None

    @property
    def cell_count(self):
        return sum(math.prod(b.shape) for b in self.blocks)

    def validate(self):
        _require(64 <= self.cell_count <= 200, MISMATCH)
        for block in self.blocks:
            _require(len(block.shape) == self.signature.dimension, MISMATCH)
            for axis in block.coordinates():
                _require(all(x < y for x, y in zip(axis, axis[1:])), MISMATCH)
        _require(self == _structured(self.signature, select_template(self.signature).kind), MISMATCH)


def _structured(sig, kind):
    unit = (0., 1.)
    cube = (unit,) * 3
    if sig.dimension == 2:
        return StructuredMesh(sig, (Block("fluid", (8, 8), cube[:2]),), (),
                              "0:y-" if kind == TemplateKind.AXISYMMETRIC else None)
    if kind == TemplateKind.SLIDING:
        rings = ((0.5, 1.), (1., 1.5))
        blocks = tuple(Block("fluid", (2, n, 2), (r, (0., math.tau), unit), True, motion)
                       for r, n, motion in zip(rings, (16, 20), ("sliding", "none")))
        return StructuredMesh(sig, blocks, (("0:r+", "1:r-", "sliding-mesh"),
                                            ("0:t-", "0:t+", "wrap"), ("1:t-", "1:t+", "wrap")))
    first = Block("fluid", (4, 4, 4), cube)
    if sig.interface_edges:
        mode = sig.interface_edges[0][-1]
        second = Block(sig.region_kinds[1], (4, 4 if mode == "conformal" else 5, 4),
                       ((1., 2.), unit, unit))
        return StructuredMesh(sig, (first, second), (("0:x+", "1:x-", mode),))
    if sig.periodic_mode == "rotational":
        sector = Block("fluid", (4, 4, 4), ((1., 2.), (0., math.pi / 4), unit), True)
        return StructuredMesh(sig, (sector,), (("0:t-", "0:t+", "rotational"),))
    pairs = (("0:x-", "0:x+", "translational"),) if kind == TemplateKind.PERIODIC else ()
    return StructuredMesh(sig, (first,), pairs)


def generate_mesh(signature: TopologySignature) -> StructuredMesh:
    mesh = _structured(signature, select_template(signature).kind)
    mesh.validate()
    return mesh
