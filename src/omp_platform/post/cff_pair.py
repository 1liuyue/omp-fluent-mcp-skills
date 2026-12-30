"""Bounded-memory validation of single-phase restarts and external Fluent CFF pairs."""
from __future__ import annotations

import math
import re
from pathlib import Path

import h5py
import numpy as np


def _scalar(values) -> int:
    value = np.asarray(values).item()
    if type(value) is not int:
        raise ValueError('CFF index must be integral')
    return value


def cell_shards(group: h5py.Group, count: int | None = None):
    parts = []
    for ds in group.values():
        if not isinstance(ds, h5py.Dataset) or ds.ndim not in (1, 2) or not ds.shape[0]:
            raise ValueError(f'Invalid cell shard in {group.name}')
        if len(group) == 1 and not {'minId', 'maxId'}.intersection(ds.attrs):
            first, last = 1, ds.shape[0]
        else:
            first, last = (_scalar(ds.attrs[k]) for k in ('minId', 'maxId'))
        if last - first + 1 != ds.shape[0]:
            raise ValueError(f'Cell ID span mismatch: {ds.name}')
        parts.append((first, last, ds))
    parts.sort(key=lambda part: part[0])
    cursor = 1
    for first, last, ds in parts:
        if first != cursor or ds.shape[1:] != parts[0][2].shape[1:]:
            raise ValueError(f'Gap, overlap or shape mismatch: {ds.name}')
        cursor = last + 1
    if not parts or (count is not None and cursor != count + 1):
        raise ValueError(f'Incomplete field: {group.name}')
    return parts


def read_cell_field(group: h5py.Group, column: int | None = None) -> np.ndarray:
    parts = cell_shards(group)
    tail = parts[0][2].shape[1:]
    if column is not None and not 0 <= column < (tail[0] if tail else 1):
        raise IndexError(f'Invalid species column {column}')
    result = np.empty((parts[-1][1], *(tail if column is None else ())), dtype=np.float64)
    for first, last, ds in parts:
        if column is not None and tail:
            result[first-1:last] = ds[:, column]
        else:
            ds.read_direct(result, dest_sel=np.s_[first-1:last])
    return result


def species_order(case: h5py.File, mixture: str) -> list[str]:
    settings = case['settings/Rampant Variables'].asstr()[0]
    pattern = r'\(' + re.escape(mixture) + r'\s+mixture\s+\(chemical-formula[^)]*\)\s+\(species\s+\(names\s+([^)]+)\)'
    found = re.findall(pattern, settings)
    if len(found) != 1:
        raise ValueError('Cannot resolve mixture species ordering')
    return found[0].split()


def _field_block(ds):
    """Avoid repeatedly inflating large compressed chunks. Bound each slice to 16 MiB."""
    width = ds.dtype.itemsize * math.prod(ds.shape[1:])
    if not 0 < width <= 16 << 20:
        raise ValueError('invalid_field_row_width')
    return min((16 << 20) // width, ds.chunks[0] if ds.chunks else 32768)


def _regional_fields(mesh, cells, spec, count, dimension, *, external=False):
    """Flow arrays may omit solids. Temperature must span every bound cell."""
    topo = mesh['cells/zoneTopology']
    names = topo['name'].asstr()[0].split(';')
    spans = {name: (int(lo), int(hi)) for name, lo, hi in zip(names, topo['minId'][:], topo['maxId'][:], strict=True)}
    bindings = spec['region_bindings']
    if len(spans) != len(names) or set(bindings.values()) != spans.keys():
        raise ValueError('regional_field_zone_mismatch')
    fluid = sorted(spans[zone] for role, zone in bindings.items() if spec['regions'][role]['kind'] == 'fluid')
    energy_enabled = bool(spec.get('physics', {}).get('energy', True))
    summaries = {}
    for role, zone in bindings.items():
        lo, hi = spans[zone]
        summaries[role] = dict(zone=zone, count=hi-lo+1, min_k=math.inf, max_k=-math.inf) if energy_enabled else dict(zone=zone, count=hi-lo+1)
    fields = []
    if energy_enabled:
        if 'SV_T' not in cells:
            raise ValueError('missing_regional_temperature_field:SV_T')
        for lo, hi, ds in cell_shards(cells['SV_T'], count):
            if ds.ndim != 1 or ds.dtype.kind != 'f':
                raise ValueError('invalid_temperature_layout')
            for role, summary in summaries.items():
                first, last = spans[summary['zone']]
                end = min(hi, last) + 1
                block = _field_block(ds)
                for start in range(max(lo, first), end, block):
                    values = ds[start-lo:min(start+block, end)-lo]
                    if not np.isfinite(values).all() or values.min() <= 0:
                        raise ValueError('invalid_regional_temperature:' + role)
                    summary['min_k'] = min(summary['min_k'], float(values.min()))
                    summary['max_k'] = max(summary['max_k'], float(values.max()))
        fields.append('SV_T')
    flow_fields = []
    if fluid:
        flow_fields.extend(['SV_P', 'SV_U', 'SV_V'])
        if dimension == 3:
            flow_fields.append('SV_W')
        model = spec['physics']['turbulence']
        if not external and model != 'laminar':
            flow_fields.extend(['SV_K', 'SV_O' if model == 'sst-k-omega' else 'SV_D'])
    fields.extend(flow_fields)
    for name in flow_fields:
        group = cells[name]
        if external and len(group) == 1 and not {'minId', 'maxId'}.intersection(next(iter(group.values())).attrs):
            parts = cell_shards(group, count)
        else:
            parts = [(_scalar(ds.attrs['minId']), _scalar(ds.attrs['maxId']), ds) for ds in group.values()]
            parts.sort(key=lambda part: part[0])
        previous = 0
        for lo, hi, ds in parts:
            if lo <= previous or hi > count or hi < lo or ds.shape != (hi-lo+1,) or ds.dtype.kind != 'f':
                raise ValueError('invalid_regional_shard:' + name)
            previous = hi
            block = _field_block(ds)
            for start in range(0, len(ds), block):
                if not np.isfinite(ds[start:start+block]).all():
                    raise ValueError('nonfinite_regional_field:' + name)
        for first, last in fluid:
            covered = sum(max(0, min(hi, last) - max(lo, first) + 1) for lo, hi, _ in parts)
            if covered != last-first+1:
                raise ValueError('missing_fluid_cells:' + name)
    return dict(dimension=dimension, cell_count=count, fields=fields, regions=summaries)


def validate_pair(case: Path, data: Path, spec: dict | None = None, *, inspect_regions: bool = False) -> dict:
    """For external files, inspect_regions checks cell fields and never substitutes for a frozen spec."""
    if inspect_regions and spec is not None:
        raise ValueError('regional_inspection_requires_unbound_pair')
    if not case.name.endswith('.cas.h5') or data != case.with_name(case.name[:-7] + '.dat.h5'):
        raise ValueError('Case and Data must share directory and stem')
    spec = spec or {}
    source, physics, material = (spec.get(key, {}) for key in ('source', 'physics', 'fluid'))
    if spec.get("schema_version") == 4:
        species = physics["species"]
        if species["enabled"]:
            mixtures = [m for m in spec["materials"].values() if m["kind"] == "mixture"]
            if len(mixtures) != 1:
                raise ValueError("ambiguous_restart_mixture")
            material = dict(name=mixtures[0]["properties"]["mixture"]["name"], species=species["components"])
        physics = dict(physics, energy=physics["thermal"]["enabled"])
    with h5py.File(case, 'r') as cas, h5py.File(data, 'r') as dat:
        if inspect_regions:
            from .cff_transfer import inspect_phase_fields, region_contract, require_self_contained
            require_self_contained(cas)
            require_self_contained(dat)
        if 'settings/Case File' not in dat:
            raise ValueError('missing_case_reference')
        ref = dat['settings/Case File']
        if not isinstance(ref, h5py.Dataset) or ref.shape != (1,) or not ref.asstr()[0].strip():
            raise ValueError('invalid_case_reference')
        if ref.asstr()[0] != case.name:
            raise ValueError('Data references a different Case')
        for key in ('Version', 'Solver', 'Origin'):
            if cas['settings/' + key][0] != dat['settings/' + key][0]:
                raise ValueError(f'Case/Data {key} mismatch')
        mesh = cas['meshes/1']
        count = _scalar(mesh.attrs['cellCount'])
        dimension = _scalar(mesh.attrs['dimension'])
        nodes = _scalar(mesh.attrs['nodeCount']) if 'nodeCount' in mesh.attrs else None
        if (dimension not in (2, 3) or count <= 0 or dimension != source.get('dimension', dimension)
                or (source.get('cell_count') is not None and source['cell_count'] != count)
                or any(ds.shape[1:] != (dimension,) for _, _, ds in cell_shards(mesh['nodes/coords'], nodes))):
            raise ValueError('Mesh dimension or cell count mismatch')
        starts, ends = (mesh['cells/zoneTopology/' + k][:] for k in ('minId', 'maxId'))
        cursor = 1
        for start, end in sorted(zip(starts, ends, strict=True)):
            if start != cursor or end < start:
                raise ValueError('Cell zone coverage mismatch')
            cursor = int(end) + 1
        if cursor != count + 1:
            raise ValueError('Missing cell zone')
        results = dat['results/1']
        phases = sorted(k for k in results if k.startswith('phase-'))
        if set(phases) != {f'phase-{i+1}' for i in range(len(phases))} or not phases:
            raise ValueError('invalid_phase_sequence')
        if not inspect_regions and len(phases) != 1:
            raise ValueError('multiphase_restart_requires_explicit_contract')
        cells = results['phase-1/cells']
        if spec.get('schema_version') == 4 and len(spec['topology']['regions']) > 1:
            regions = spec['topology']['regions']
            return _regional_fields(mesh, cells, dict(regions=regions, physics=physics,
                                    region_bindings={k: v['zone'] for k, v in regions.items()}), count, dimension)
        if inspect_regions:
            inferred, spans = region_contract(cas, mesh, cells, phases)
            result = _regional_fields(mesh, cells, inferred, count, dimension, external=True)
            result['region_counts'] = {kind: sum(r['kind'] == kind for r in inferred['regions'].values())
                                       for kind in ('fluid', 'solid')}
            if not result['fields']:
                raise ValueError('missing_core_fields')
            inspect_phase_fields(results, phases, spans, result)
            return result
        fields = ['SV_P', 'SV_U', 'SV_V']
        if dimension == 3:
            fields.append('SV_W')
        if physics.get('energy'):
            fields.append('SV_T')
        if physics.get('turbulence') == 'sst-k-omega':
            fields.extend(['SV_K', 'SV_O'])
        if physics.get('turbulence') == 'k-epsilon-realizable':
            fields.extend(['SV_K', 'SV_D'])
        species = material.get('species', [])
        if species:
            if species_order(cas, material['name']) != species:
                raise ValueError('Mixture species order mismatch')
            fields.append('SV_Y')
        elif spec and 'SV_Y' in cells:
            raise ValueError('Unexpected species field')
        for name in fields:
            for _, _, ds in cell_shards(cells[name], count):
                if ds.dtype.kind != 'f' or ds.shape[1:] != ((len(species),) if name == 'SV_Y' else ()):
                    raise ValueError(f'Invalid component layout: {ds.name}')
                block = _field_block(ds)
                for start in range(0, len(ds), block):
                    values = ds[start:start+block]
                    if not np.isfinite(values).all():
                        raise ValueError(f'Non-finite values: {ds.name}')
                    if name == 'SV_Y' and (values.min() < -1e-8 or values.max() > 1+1e-8
                                            or np.any(abs(values.sum(axis=1) - 1) > 1e-6)):
                        raise ValueError('Invalid species mass fractions')
        return {'dimension': dimension, 'cell_count': count, 'fields': fields, 'species': species,
                'balance_species': species[-1] if species else None}
