"""Read a single CFF endpoint in its own cell order. Counts are descriptive, not onset times."""
from __future__ import annotations

import h5py
import numpy as np

from ..store import sha256_file
from ..tx.vof_static import static_column
from .cff_pair import validate_pair_header
from .cff_reader import read_cff_face_field_merged
from .connectivity import zone_ranges
from .regional_mesh import region_cells
from .vof import cell_geometry, patch_inventory, referenced_geometry
from .vof_guard import _mixture_field
from .vof_overlap import _bound_groups
from .vof_readback import _phase_field
from .vof_wall_geometry import components, wall_geometry


def wall_layers(region, adjacent, owners, others):
    """One-based face graph distance, capped at 4, never crossing a different region."""
    n = len(region)
    if (region.dtype.kind != 'b' or adjacent.size == 0 or adjacent.dtype.kind not in 'iu'
            or adjacent.min() < 0 or adjacent.max() >= n or not region[adjacent].all()
            or owners.shape != others.shape or min(len(owners), n) < 1
            or owners.min() < 0 or others.min() < -1 or max(owners.max(), others.max()) >= n):
        raise ValueError('invalid_wall_graph')
    levels = np.where(region, 4, 0)
    levels[adjacent] = 1
    active = (others >= 0) & region[owners] & region[others]
    a, b = owners[active], others[active]
    for level in (1, 2):
        outward = (levels[a] == level) & (levels[b] == 4)
        inward = (levels[b] == level) & (levels[a] == 4)
        levels[b[outward]] = level + 1
        levels[a[inward]] = level + 1
    return levels


def _rate(mask, fast, volumes):
    n = int(mask.sum())
    hits = int((mask & fast).sum())
    return dict(cells=n, fast=hits, fraction=hits / n if n else None,
                fast_volume_fraction=float(volumes[mask & fast].sum()/volumes[mask].sum()) if n else None)


def _bins(mask, fast, volumes, layers):
    return {name: _rate(mask & (layers == i), fast, volumes)
            for i, name in enumerate(('first', 'second', 'third', 'remaining'), start=1)}


def _stats(values, mask):
    selected = values[mask]
    if not selected.size:
        return None
    if not np.isfinite(selected).all():
        raise ValueError('invalid_wall_statistic')
    return dict(zip(('min', 'median', 'p95', 'max'), np.quantile(selected, [0., .5, .95, 1.]).tolist(), strict=True))


def _jumps(owners, others, values):
    active = others >= 0
    a, b = owners[active], others[active]
    jump = np.abs(values[a]-values[b])
    maximum = np.full(len(values), -np.inf)
    np.maximum.at(maximum, a, jump)
    np.maximum.at(maximum, b, jump)
    if not np.isfinite(maximum).all():
        raise ValueError('missing_or_invalid_interior_neighbor')
    return maximum


def _flux(data, group, owners, others, span, count):
    face = read_cff_face_field_merged(data, phase_group=group)['values']
    if face.shape != owners.shape or not np.isfinite(face).all():
        raise ValueError('incomplete_wall_flux')
    interior = others >= 0
    net = np.bincount(owners, weights=face, minlength=count)
    net -= np.bincount(others[interior], weights=face[interior], minlength=count)
    return net, float(np.abs(face[span]).sum())


def compare_depth(layers, depth, initial, final, volumes, speed, threshold, edges):
    """Use fixed depth bins and standardize off-wall rates to the wall depth distribution."""
    if (not np.isfinite(threshold) or threshold <= 0 or len(edges) < 2 or
            not np.isfinite(edges).all() or edges[0] < 0 or not (np.diff(edges) > 0).all()
            or any(v.shape != layers.shape or not np.isfinite(v).all()
                   for v in (depth, initial, final, volumes, speed))
            or np.any(volumes <= 0.) or np.any(speed < 0.) or not np.isin(initial, [0., 1.]).all()
            or not np.isin(layers, [0, 1, 2, 3, 4]).all() or final.min() < 0. or final.max() > 1.):
        raise ValueError('invalid_depth_comparison')
    fast = speed > threshold
    masks = dict(all=np.ones(len(layers), dtype=bool), pure_secondary=final == 0.,
                 trace_primary=(final > 0.) & (final <= .01), other_mixed=(final > .01) & (final < 1.),
                 pure_primary=final == 1.)
    rows = []
    band = (initial == 1.) & (depth >= edges[0]) & (depth < edges[-1]) & (layers > 0)
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        sample = band & (depth >= lo) & (depth < hi)
        rows.append(dict(depth_m=[lo, hi], layers=_bins(sample, fast, volumes, layers),
                         off_wall=_rate(sample & (layers > 1), fast, volumes)))
    wall = _rate(band & (layers == 1), fast, volumes)
    controls = _rate(band & (layers > 1), fast, volumes)
    comparable = all(not x['layers']['first']['cells'] or x['off_wall']['cells'] for x in rows)
    matched = None
    if wall['cells'] and comparable:
        matched = sum(x['layers']['first']['cells'] * x['off_wall']['fraction']
                      for x in rows if x['layers']['first']['cells']) / wall['cells']
    return dict(wall=wall, off_wall=controls, depth_bins=rows, standardized_off_wall_fraction=matched,
                standardized_rate_ratio=wall['fraction']/matched if matched else None,
                by_endpoint_primary={k: _bins(band & v, fast, volumes, layers) for k, v in masks.items()})


def layer_snapshot(layers, speed, pressure, fraction, limit, *, density=None, pressure_jump=None):
    """Use the actual guard comparison (>=). Never infer which layer first crossed within a step."""
    if (not np.isfinite(limit) or limit <= 0. or not np.isin(layers, [0, 1, 2, 3, 4]).all()
            or any(x.shape != layers.shape or not np.isfinite(x).all() for x in (speed, pressure, fraction))
            or speed.min() < 0 or fraction.min() < 0 or fraction.max() > 1):
        raise ValueError('invalid_wall_step')
    local = {}
    if density is not None or pressure_jump is not None:
        if (any(v is None or v.shape != layers.shape or not np.isfinite(v).all()
                for v in (density, pressure_jump)) or density.min() <= 0 or pressure_jump.min() < 0):
            raise ValueError('invalid_wall_peak_fields')
        local = dict(density_kg_m3=density, neighbor_pressure_jump_pa=pressure_jump)
    out = {}
    for i, name in enumerate(('first', 'second', 'third', 'remaining'), start=1):
        ids = np.flatnonzero(layers == i)
        if not ids.size:
            out[name] = dict(cells=0, at_or_above_limit=0, peak=None)
            continue
        k = int(ids[speed[ids].argmax()])
        out[name] = dict(cells=len(ids), at_or_above_limit=int(np.count_nonzero(speed[ids] >= limit)),
                         peak=dict(cff_cell_id=k+1, speed_m_s=float(speed[k]), pressure_pa=float(pressure[k]),
                                   primary_fraction=float(fraction[k]),
                                   **{key: float(x[k]) for key, x in local.items()}))
    return out


class WallMonitor:
    """Build wall membership once from the paired Case, then validate each Data header before using it."""

    def __init__(self, case, spec, primary_group):
        self.case, self.spec, self.primary_group = case, spec, primary_group
        self.layers = None
        self.limit = spec['vof']['instability_guard']['max_speed_m_s']

    def __call__(self, dat, speed, pressure, phases):
        from .cff_pair import _scalar
        from .connectivity import _adjacency

        try:
            with h5py.File(self.case, 'r') as cas:
                mesh, n, _ = validate_pair_header(self.case, cas, dat, self.spec['source'])
                if self.layers is None:
                    total = _scalar(mesh.attrs['faceCount'])
                    zones = zone_ranges(mesh)
                    mask = np.zeros(total, dtype=bool)
                    for span, interior in zones.values():
                        mask[span] = interior
                    owners = _adjacency(mesh['faces/c0'], total, n, True)
                    others = _adjacency(mesh['faces/c1'], total, n, mask)
                    regions, _ = region_cells(mesh, self.spec, n, owners, others)
                    layers = {}
                    for role, bc in self.spec['boundaries'].items():
                        if bc['kind'] != 'wall':
                            continue
                        name = self.spec['bindings'][role]['zone']
                        span, interior = zones[name]
                        if interior:
                            continue
                        region = np.zeros(n, dtype=bool)
                        region[regions[bc['region']]] = True
                        layers[name] = wall_layers(region, owners[span], owners, others).astype(np.uint8)
                    if not layers:
                        raise ValueError('missing_external_wall')
                    self.layers = layers
                    self.owners, self.others = owners, others
            density = _mixture_field(dat, n, 'SV_DENSITY')
            jump = _jumps(self.owners, self.others, pressure)
            return dict(status='ok', limit_m_s=self.limit, primary_group=self.primary_group,
                        zones={wall: layer_snapshot(level, speed, pressure, phases[self.primary_group], self.limit,
                                                    density=density, pressure_jump=jump)
                               for wall, level in self.layers.items()})
        except (ValueError, KeyError, OSError, IndexError, TypeError) as exc:
            # Supplemental diagnostics never stand in for mandatory per-step safety evidence.
            return dict(status='unavailable', reason=type(exc).__name__)


def wall_diagnostic(case, data, spec, reference, pair, wall, threshold, edges):
    """Replay a hash-bound native pair. The wall argument is a frozen boundary role."""
    paths = dict(case=case, data=data)
    hashes = pair['hashes']
    groups = _bound_groups(spec, pair)
    if any(sha256_file(p) != hashes[k] for k, p in paths.items()):
        raise ValueError('wall_pair_changed')
    boundary = spec['boundaries'][wall]
    if boundary['kind'] != 'wall':
        raise ValueError('expected_wall')
    name = spec['bindings'][wall]['zone']
    config = spec['vof']
    column = static_column(config, spec['physics']['gravity_m_s2'],
                           {k: m['density_kg_m3'] for k, m in spec['materials'].items()})
    with h5py.File(case, 'r') as cas, h5py.File(data, 'r') as dat:
        mesh, n, _ = validate_pair_header(case, cas, dat, spec['source'])
        if (reference['source_sha256'] != spec['source']['sha256'] or n != reference['cells']
                or referenced_geometry(mesh) != reference['referenced_geometry']):
            raise ValueError('wall_mesh_mismatch')
        centers, volumes, owners, others = cell_geometry(mesh)
        regions, _ = region_cells(mesh, spec, n, owners, others)
        region = np.zeros(n, dtype=bool)
        region[regions[boundary['region']]] = True
        span, interior = zone_ranges(mesh)[name]
        if interior or np.any(others[span] >= 0):
            raise ValueError('external_wall_required')
        ids, normals, areas, geometry = wall_geometry(mesh, owners, others, span, centers, volumes)
        layers = wall_layers(region, ids, owners, others)
        _, initial = patch_inventory(centers, volumes, config['patch'])
        if int(initial.sum()) != reference['selected_cells'] or not np.isclose(
                np.dot(initial, volumes), reference['phase_volume_m3'][config['primary']], rtol=1.e-6, atol=0.):
            raise ValueError('initial_fill_mismatch')
        primary, second = [_phase_field(dat, group, n) for group in groups.values()]
        if np.max(np.abs(primary + second - 1.)) > 1.e-7:
            raise ValueError('wall_phase_closure')
        def field(key):
            return _mixture_field(dat, n, key)
        velocity = np.column_stack([field('SV_U'), field('SV_V'), field('SV_W')])
        speed = np.hypot(np.hypot(velocity[:, 0], velocity[:, 1]), velocity[:, 2])
        p, density, distance = field('SV_P'), field('SV_DENSITY'), field('SV_WALL_DIST')
        mu, turbulent = field('SV_MU_LAM'), field('SV_MU_T')
        if min(mu.min(), density.min()) <= 0. or min(turbulent.min(), distance.min()) < 0.:
            raise ValueError('invalid_wall_fields')
    depth = column['level_m'] - centers[:, column['axis']]
    comparison = compare_depth(layers, depth, initial, primary, volumes, speed, threshold, edges)
    normal = np.einsum('ij,ij->i', velocity, normals)
    parallel = velocity - normals*normal[:, None]
    tangential = np.hypot(np.hypot(parallel[:, 0], parallel[:, 1]), parallel[:, 2])
    fields = dict(volume_m3=volumes, wall_distance_m=distance, primary_fraction=primary, density_kg_m3=density,
                  pressure_pa=p, speed_m_s=speed, turbulent_viscosity_ratio=turbulent/mu,
                  neighbor_pressure_jump_pa=_jumps(owners, others, p),
                  neighbor_fraction_jump=_jumps(owners, others, primary))
    leakage = {}
    for phase, group in dict(groups, mixture='phase-1').items():
        net, leakage[phase] = _flux(data, group, owners, others, span, n)
        fields['abs_net_outflow_kg_s:' + phase] = np.abs(net)
    thickness = np.full(n, np.nan)
    thickness[ids] = volumes[ids] / areas[ids]
    transverse = np.delete(parallel, column['axis'], axis=1)
    fields.update(**geometry, wall_normal_speed_abs_m_s=np.abs(normal), wall_tangential_speed_m_s=tangential,
                  wall_tangential_axis_velocity_m_s=parallel[:, column['axis']],
                  wall_tangential_axis_abs_m_s=np.abs(parallel[:, column['axis']]),
                  wall_tangential_transverse_speed_m_s=np.hypot(transverse[:, 0], transverse[:, 1]),
                  volume_over_wall_area_m=thickness)
    on_wall = layers == 1
    band = on_wall & (initial == 1.) & (depth >= edges[0]) & (depth < edges[-1])
    fast = speed > threshold
    peak = int(ids[speed[ids].argmax()])
    change = volumes * (primary-initial)
    evidence = dict(scope='single_saved_endpoint', qualified=False, live_solve=False, hashes=hashes,
                    counters=pair['counters'], wall_zone=name, region=boundary['region'], phase_groups=groups,
                    depth_interval='lower_inclusive_upper_exclusive', threshold_m_s=threshold,
                    fast_components=dict(wall=components(on_wall & fast, owners, others),
                                         first_two=components(((layers == 1) | (layers == 2)) & fast, owners, others),
                                         region=components(region & fast, owners, others)),
                    all_region=_rate(region, fast, volumes), wall=_rate(on_wall, fast, volumes),
                    off_wall=_rate(layers > 1, fast, volumes), wall_sum_abs_flux_kg_s=leakage,
                    wall_peak=dict(cff_cell_id=peak+1, xyz_m=centers[peak].tolist(),
                                   **{k: float(v[peak]) for k, v in fields.items()}),
                    initial_primary_depth_comparison=comparison, wall_band={}, inventory={})
    for label, mask in dict(fast=band & fast, control=band & ~fast).items():
        evidence['wall_band'][label] = dict(cells=int(mask.sum()), metrics={k: _stats(v, mask) for k, v in fields.items()})
    for label, mask in dict(all_cells=np.ones(n, dtype=bool), fast_wall=on_wall & fast,
                            fast_region=region & fast, wall=on_wall, off_wall=layers > 1).items():
        evidence['inventory'][label] = dict(primary_gain_m3=float(change[mask & (change > 0)].sum()),
                                             primary_loss_m3=float(-change[mask & (change < 0)].sum()),
                                             net_m3=float(change[mask].sum()))
    if any(sha256_file(p) != hashes[k] for k, p in paths.items()):
        raise ValueError('wall_pair_changed')
    return evidence
