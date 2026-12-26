"""Compare an initialized, explicitly phase-mapped SP0 Case/Data pair to the frozen fill."""
from __future__ import annotations

import math
from pathlib import Path
import re

import h5py
import numpy as np

from ..store import sha256_file
from .cff_pair import cell_shards, read_cell_field, validate_pair_header
from .regional_mesh import region_cells
from .vof import cell_geometry, patch_inventory, referenced_geometry


def _phase_field(data, group, count):
    field = data.get(f'results/1/{group}/cells/SV_VOF')
    if not isinstance(field, h5py.Group):
        raise ValueError('missing_cell_volume_fraction:' + group)
    for _, _, ds in cell_shards(field, count):
        if ds.ndim != 1 or ds.dtype.kind != 'f':
            raise ValueError('invalid_phase_field_layout:' + group)
    values = read_cell_field(field)
    if not np.isfinite(values).all() or values.min() < 0 or values.max() > 1:
        raise ValueError('invalid_cell_volume_fraction:' + group)
    return values


def audit_initial_pair(case, groups, spec, reference):
    """Diagnose supplied files only. Group order comes from external phase evidence, never the file order."""
    case = Path(case).resolve(strict=True)
    if (not case.name.endswith('.cas.h5') or len(groups) != 2 or len(set(groups)) != 2
            or not all(re.fullmatch(r'phase-[1-9][0-9]*', item) for item in groups)):
        raise ValueError('expected_initial_case_and_distinct_phase_groups')
    data = case.with_name(case.name[:-7] + '.dat.h5')
    hashes = [sha256_file(item) for item in (case, data)]
    if reference['source_sha256'] != spec['source']['sha256']:
        raise ValueError('vof_reference_source_mismatch')
    config = spec['vof']
    phases = [config['primary'], config['secondary']]
    with h5py.File(case, 'r') as cas, h5py.File(data, 'r') as dat:
        mesh, count, _ = validate_pair_header(case, cas, dat, spec['source'])
        geometry = referenced_geometry(mesh)
        if count != reference['cells'] or geometry != reference['referenced_geometry']:
            raise ValueError('vof_initial_mesh_size_or_bounds_mismatch')
        centers, volumes, owners, others = cell_geometry(mesh)
        spans, links = region_cells(mesh, spec, len(volumes), owners, others)
        if ({k: v['faces'] for k, v in links.items()} !=
                {k: v['faces'] for k, v in reference['connections'].items()}):
            raise ValueError('vof_initial_connection_mismatch')
        inside, expected = patch_inventory(centers, volumes, config['patch'])
        for role, span in spans.items():
            original = reference['regions'][role]
            if (len(volumes[span]) != original['cells'] or inside[span].sum() != original['selected_cells']
                    or not math.isclose(float(volumes[span].sum()), original['volume_m3'], rel_tol=1e-6)):
                raise ValueError('vof_initial_geometry_mismatch:' + role)
        first, second = (_phase_field(dat, name, len(volumes)) for name in groups)
    if hashes != [sha256_file(item) for item in (case, data)]:
        raise ValueError('vof_initial_files_changed')
    if config['patch']['phase'] == config['secondary']:
        expected = 1. - expected
    error = float(np.maximum(np.abs(first - expected), np.abs(second - (1. - expected))).max())
    closure = float(np.abs(first + second - 1.).max())
    if closure > 1.e-7 or error > 1.e-7:
        raise ValueError(f'vof_initial_field_mismatch:max_error={error:g},closure={closure:g}')
    totals = {phase: float(np.dot(field, volumes)) for phase, field in zip(phases, (first, second), strict=True)}
    if any(not math.isclose(total, reference['phase_volume_m3'][key], rel_tol=1e-6)
           for key, total in totals.items()):
        raise ValueError('vof_initial_phase_inventory_mismatch')
    regional = {}
    for role, span in spans.items():
        inventory = {name: float(np.dot(values[span], volumes[span]))
                     for name, values in zip(phases, (first, second), strict=True)}
        for name, total in inventory.items():
            target = reference['regions'][role]['phase_volume_m3'][name]
            if not math.isclose(total, target, rel_tol=1.e-6):
                raise ValueError('vof_initial_region_inventory_mismatch:' + role + ':' + name)
        regional[role] = dict(cells=len(first[span]), phase_volume_m3=inventory,
                              max_abs_fraction_error=float(np.abs(first[span] - expected[span]).max()))
    return dict(scope='supplied_initial_pair_only', qualified=False, group_mapping_source='caller', regions=regional,
                case_sha256=hashes[0], data_sha256=hashes[1], phase_groups=dict(zip(phases, groups, strict=True)),
                referenced_geometry=geometry, cells_compared=len(volumes), max_abs_fraction_error=error, max_abs_closure_error=closure,
                phase_volume_m3=totals)
