"""VOF cell inventories and face flux evidence. A steady iteration is not a time step."""
from __future__ import annotations

import math

import h5py
import numpy as np

from .cff_pair import validate_pair_header
from .cff_reader import read_cff_face_field_merged
from .connectivity import zone_ranges
from .regional_mesh import region_cells
from .vof import cell_geometry, referenced_geometry
from .vof_readback import _phase_field


def balance(spec, totals, baseline, rates, links):
    cfg = spec['vof']
    vent = spec['bindings'][cfg['vent']]['zone']
    phases = (cfg['primary'], cfg['secondary'])
    rows = {role: dict.fromkeys((*phases, 'mixture'), 0.) for role in spec['regions']}
    openings = {vent: (spec['boundaries'][cfg['vent']]['region'], None)}
    for key, item in spec['interface_bindings'].items():
        face = item['zone']
        owner = links[face]['c0_region']
        ends = {spec['interfaces'][key][k] for k in ('region_a', 'region_b')}
        ends.remove(owner)
        openings[face] = (owner, ends.pop())
    if rates.keys() != openings.keys():
        raise ValueError('vof_flux_zone_mismatch')
    closure = {}
    for name, (a, b) in openings.items():
        row = rates[name]
        if set(row) != {*phases, 'mixture'} or any(type(v) not in (float, int) or not math.isfinite(v)
                                                    for v in row.values()):
            raise ValueError('missing_vof_mass_flow')
        closure[name] = row['mixture'] - sum(row[p] for p in phases)
        for p, rate in row.items():
            rows[a][p] += rate
            if b is not None:
                rows[b][p] -= rate
    drift = {}
    for p in phases:
        if not all(math.isfinite(x) and x > 0 for x in (totals[p], baseline[p])):
            raise ValueError('vof_invalid_inventory')
        drift[p] = (totals[p] - baseline[p]) / baseline[p]
    tol = cfg['vent_mass_abs_tol_kg_s']
    return dict(vent=vent, mass_flow_kg_s=rates, zone_mixture_minus_phases_kg_s=closure,
                regional_net_kg_s=rows, phase_volume_m3=totals, relative_volume_change=drift,
                within_mass_tolerance=all(abs(v) <= tol for row in [rates[vent], *rows.values(), closure]
                                          for v in row.values()),
                primary_volume_within_tolerance=abs(drift[cfg['primary']]) <= cfg['phase_volume_rel_tol'])


def inventory(case, data, spec, groups, reference, reports):
    with h5py.File(case, 'r') as cas, h5py.File(data, 'r') as dat:
        mesh, n, _ = validate_pair_header(case, cas, dat, spec['source'])
        if n != reference['cells'] or referenced_geometry(mesh) != reference['referenced_geometry']:
            raise ValueError('vof_inventory_mesh_changed')
        _, volumes, owners, others = cell_geometry(mesh)
        spans, links = region_cells(mesh, spec, n, owners, others)
        faces = zone_ranges(mesh)
        regional = {r: dict(cells=len(volumes[s]), phase_volume_m3={}) for r, s in spans.items()}
        for phase, group in groups.items():
            field = _phase_field(dat, group, n)
            for role, span in spans.items():
                regional[role]['phase_volume_m3'][phase] = float(np.dot(field[span], volumes[span]))
    raw = {}
    for phase, group in dict(groups, mixture='phase-1').items():
        record = read_cff_face_field_merged(data, phase_group=group)
        values = record['values']
        if values.shape != (len(owners),) or record['finite_count'] != len(owners):
            raise ValueError('vof_face_coverage')
        for zone in reports['mass_flow_kg_s']:
            span, _ = faces[zone]
            raw.setdefault(zone, {})[phase] = float(values[span].sum())
    totals = {p: sum(row['phase_volume_m3'][p] for row in regional.values()) for p in groups}
    monitor = balance(spec, totals, reference['phase_volume_m3'], reports['mass_flow_kg_s'], links)
    # Stored face orientation is out of c0. Report definitions are positive into c0.
    delta = {zone: {p: flow + raw[zone][p] for p, flow in row.items()}
             for zone, row in reports['mass_flow_kg_s'].items()}
    return dict(regions=regional, raw_cff_flux_sums=raw, report_plus_cff_kg_s=delta, balance=monitor)
