"""Compare a saved VOF velocity field against a flat fill on the same mesh ordering."""
from __future__ import annotations

import h5py
import numpy as np

from .cff_pair import validate_pair_header
from .vof_guard import velocity_magnitude
from .connectivity import zone_ranges
from .regional_mesh import region_cells
from .vof import cell_geometry, patch_inventory, referenced_geometry
from .vof_hydrostatics import submerged_fraction
from .vof_readback import _phase_field
from ..store import sha256_file
from ..tx.vof_static import compile_pressure


def spatial_overlap(speed, centers, volumes, initial, final, wet, boundaries, axis, threshold):
    """Count the intersection of a speed exceedance and the geometric interface, without causality."""
    count = len(speed)
    if (not count or not np.isfinite(threshold) or threshold <= 0. or axis not in (0, 1, 2)
            or centers.shape != (count, 3) or not np.isfinite(centers).all()
            or any(a.shape != (count,) or not np.isfinite(a).all() for a in (speed, volumes, initial, final, wet))
            or np.any(speed < 0.) or np.any(volumes <= 0.) or np.any((initial != 0.) & (initial != 1.))
            or np.any((final < 0.) | (final > 1.)) or np.any((wet < -1.e-7) | (wet > 1. + 1.e-7))):
        raise ValueError('invalid_vof_overlap_fields')
    fast = speed > threshold
    cut = (wet > 1.e-7) & (wet < 1. - 1.e-7)
    peak = int(speed.argmax())
    change = (final - initial) * volumes
    position = centers[fast, axis]
    touching = {}
    for name, indices in boundaries.items():
        if indices.ndim != 1 or indices.dtype.kind not in 'iu' or np.any((indices < 0) | (indices >= count)):
            raise ValueError('invalid_boundary_indices')
        ids = np.unique(indices)
        touching[name] = dict(cells=len(ids), fast=int(fast[ids].sum()), includes_peak=bool(peak in ids))
    return dict(threshold_m_s=threshold, comparison='strictly_greater_than', fast_cells=int(fast.sum()),
                fast_axis_range_m=[float(position.min()), float(position.max())] if position.size else None,
                fast_cut_cells=int((cut & fast).sum()), cut_cells=int(cut.sum()),
                fast_initial_primary_cells=int((fast & (initial == 1.)).sum()),
                fast_final_secondary_only=int((fast & (final == 0.)).sum()),
                fast_final_mixed=int((fast & (final > 0.) & (final < 1.)).sum()),
                primary_volume_change_m3=float(change.sum()),
                fast_primary_volume_change_m3=float(change[fast].sum()),
                cut_primary_volume_change_m3=float(change[cut].sum()),
                boundary_adjacency=touching,
                peak=dict(cff_cell_id=peak+1, xyz_m=centers[peak].tolist(), speed_m_s=float(speed[peak]),
                          initial_primary=float(initial[peak]), final_primary=float(final[peak]),
                          geometric_primary=float(wet[peak]), initially_cut=bool(cut[peak])))


def _bound_groups(spec, pair):
    """Read roles and phase domain IDs from the hash-bound native reopen of this pair."""
    roles = {role: spec['vof'][role] for role in ('primary', 'secondary')}
    domains = pair['active_phase_domains']
    if (pair.get('status') != 'ok' or pair.get('counters_unchanged') is not True
            or not pair.get('zone_material_evidence', {}).get('named_phase_fields_match')
            or roles != pair['active_phase_order'] or set(roles.values()) != set(domains)
            or any(domains[p]['material'] != spec['materials'][p]['name'] for p in domains)):
        raise ValueError('vof_overlap_unverified_phase_roles')
    ids = [domains[p]['domain_id'] for p in roles.values()]
    if len(set(ids)) != 2 or any(type(i) is not int or i <= 1 for i in ids):
        raise ValueError('vof_overlap_invalid_phase_ids')
    return {p: 'phase-' + str(i) for p, i in zip(roles.values(), ids, strict=True)}


def velocity_overlap(case, data, spec, reference, pair, thresholds):
    """Check a supplied endpoint only. Reconstruct the initial mask on that endpoint's mesh."""
    hashes = pair['hashes']
    phase_groups = _bound_groups(spec, pair)
    paths = dict(case=case, data=data)
    if any(sha256_file(path) != hashes[k] for k, path in paths.items()):
        raise ValueError('vof_overlap_pair_hash_mismatch')
    if not thresholds:
        raise ValueError('vof_overlap_missing_thresholds')
    init = compile_pressure(spec, reference['bbox_m'])
    with h5py.File(case, 'r') as cas, h5py.File(data, 'r') as dat:
        mesh, n, _ = validate_pair_header(case, cas, dat, spec['source'])
        if (reference['source_sha256'] != spec['source']['sha256'] or n != reference['cells']
                or referenced_geometry(mesh) != reference['referenced_geometry']):
            raise ValueError('vof_overlap_mesh_mismatch')
        centers, volumes, owners, others = cell_geometry(mesh)
        region_cells(mesh, spec, n, owners, others)
        wet = submerged_fraction(mesh, volumes, owners, others, init['axis'], init['level_m'])
        _, initial = patch_inventory(centers, volumes, spec['vof']['patch'])
        if int(initial.sum()) != reference['selected_cells'] or not np.isclose(
                np.dot(initial, volumes), reference['phase_volume_m3'][spec['vof']['primary']], atol=0., rtol=1.e-6):
            raise ValueError('vof_overlap_initial_mask_mismatch')
        final, other = [_phase_field(dat, group, n) for group in phase_groups.values()]
        if np.abs(final + other - 1.).max() > 1.e-7:
            raise ValueError('vof_overlap_closure')
        speed = velocity_magnitude(dat, n)
        faces = zone_ranges(mesh)
        boundary = {name: owners[span] for name, (span, interior) in faces.items() if not interior}
        for binding in spec['interface_bindings'].values():
            name = binding['zone']
            span, _ = faces[name]
            boundary[name] = np.concatenate((owners[span], others[span]))
    results = [spatial_overlap(speed, centers, volumes, initial, final, wet, boundary, init['axis'], cutoff)
               for cutoff in thresholds]
    if any(sha256_file(path) != hashes[k] for k, path in paths.items()):
        raise ValueError('vof_overlap_pair_changed')
    return dict(scope='saved_endpoint_with_reconstructed_flat_fill', live_solve=False, qualified=False,
                cells=n, hashes=hashes, phase_groups=phase_groups, samples=results)
