"""Replay 3D internal-flow port quantities directly from terminal CFF faces."""
from __future__ import annotations

import math

import h5py
import numpy as np

from ..convergence.transient_metrics import port_metrics, port_zones
from ..meshing.gmsh_volume import FLUENT_FACE_CODES
from ..store import sha256_file
from .cff_pair import _scalar
from .cff_reader import read_cff_face_field_merged
from .connectivity import zone_ranges


def _measure(name, span, mass, pressure, inlet):
    flux = mass[span]  # CFF positive outwards
    static = pressure[span]
    count = span.stop - span.start
    if (count <= 0 or len(flux) != count or len(static) != count
            or not np.isfinite(flux).all() or not np.isfinite(static).all()):
        raise ValueError("incomplete_terminal_port_faces:" + name)
    net = -math.fsum(flux)
    if not (net > 0 if inlet else net < 0):
        raise ValueError("invalid_terminal_port_direction:" + name)
    weights = np.abs(flux)
    gross = math.fsum(weights)
    # Include reversed faces with positive weights in the static pressure mean.
    value = math.fsum(static * (weights / gross))
    if not all(map(math.isfinite, (value, net, gross))):
        raise ValueError("invalid_terminal_port_integral:" + name)
    reversed_faces = flux[flux > 0] if inlet else flux[flux < 0]
    return dict(faces=count, mass_flow_kg_s=net, pressure_pa=value,
                reversed_faces=len(reversed_faces), reverse_kg_s=math.fsum(abs(reversed_faces)))


def _compare(name, field, report, *, mass=False):
    delta = abs(field - report)
    if not math.isfinite(delta) or not math.isclose(field, report, rel_tol=1e-6 if mass else 1e-7,
                                                   abs_tol=1e-12 if mass else 1e-10):
        raise ValueError("terminal_field_report_mismatch:" + name)
    return delta


def check_terminal_ports(run, conditions, receipt):
    """Require agreement on every port, pairwise drop and net discharge fraction."""
    reports = receipt["fluxes"]
    metrics, balance = port_metrics(conditions, reports)
    if not balance["direction_ok"]:
        raise ValueError("invalid_reported_port_direction")
    case, data = (run / "solve/final" / ("final." + key + ".h5") for key in ("cas", "dat"))
    with h5py.File(case, "r") as handle:
        mesh = handle["meshes/1"]
        zones = zone_ranges(mesh)
        topo = mesh["faces/zoneTopology"]
        types = dict(zip(topo["name"].asstr()[0].split(";"), map(_scalar, topo["zoneType"][:]), strict=True))
    if set(conditions) != {k for k, (_, internal) in zones.items() if not internal}:
        raise ValueError("terminal_boundary_set_mismatch")
    if any(types[z] != FLUENT_FACE_CODES[bc["kind"]] for z, bc in conditions.items()):
        raise ValueError("terminal_boundary_kind_mismatch")
    n_faces = max(span.stop for span, _ in zones.values())
    mass, pressure = (read_cff_face_field_merged(data, key, scalar_face_count=n_faces)["values"]
                      for key in ("SV_FLUX", "SV_P"))
    inlets, exits = port_zones(conditions)
    ports = {}
    for name in inlets + exits:
        item = _measure(name, zones[name][0], mass, pressure, name in inlets)
        ports[name] = item
        for key in ("mass_flow_kg_s", "pressure_pa"):
            item[key + "_error"] = _compare(key + ":" + name, item[key], reports[name][key],
                                            mass=key == "mass_flow_kg_s")
    drops, shares = {}, {}
    for inlet in inlets:
        for outlet in exits:
            key = f"drop_pa:{inlet}:{outlet}"
            value = ports[inlet]["pressure_pa"] - ports[outlet]["pressure_pa"]
            drops[key] = dict(value=value, absolute_error=_compare(key, value, metrics[key]))
    if len(exits) > 1:
        total = math.fsum(ports[z]["mass_flow_kg_s"] for z in exits)
        reported = math.fsum(reports[z]["mass_flow_kg_s"] for z in exits)
        for z in exits:
            value = ports[z]["mass_flow_kg_s"] / total
            expected = reports[z]["mass_flow_kg_s"] / reported
            shares[z] = dict(value=value, absolute_error=_compare("split:" + z, value, expected))
    if sha256_file(case) != receipt["cas_sha256"] or sha256_file(data) != receipt["dat_sha256"]:
        raise ValueError("changed_terminal_port_fields")
    return dict(scope="terminal_faces_only", pressure_weight="absolute_mass_flux", ports=ports,
                drops_pa=drops, net_discharge_fractions=shares)
