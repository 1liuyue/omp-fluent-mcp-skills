"""Independent 3D CFF checks, in SI. Metrics use explicit face loops, not Fluent GUI labels."""
import re

import h5py
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .h5_audit import _is_finite, evaluate_mesh_quality
from ..post.cff_pair import _scalar
from ..post.connectivity import face_topology


def native_mesh_check(path):
    """Require one complete Fluent check, positive measures and no native diagnostics."""
    text = path.read_bytes().decode('ascii', errors='replace')
    if re.search(r'\b(?:errors?|warnings?|fail(?:ed|ure)?|negative|invalid|degenerate|nan|inf)\b', text, re.I):
        raise ValueError('mesh_topology_corrupt')
    # SP0 can report its polyhedral centroid correction and/or periodic zone translation/rotation
    # summary lines between 'Checking mesh...' and 'Done.'. Accept only these exact informational lines.
    checks = list(re.finditer(
        r'^\s*Checking mesh\.*\s*'
        r'(?:Info: Used modified centroid in (\d+) cell\(s\) to prevent left-handed faces\.*\s*)?'
        r'(?P<periodic>(?:\s*Periodic zone \d+:\s*'
        r'(?:[xyz]-translation|angle|axis|origin)[^\n]*\n'
        r'(?:\s+(?:[xyz]-translation|angle|axis|origin)[^\n]*\n)*)*)'
        r'Done\.\s*$', text, re.I | re.M))
    if len(checks) != 1 or text.lower().count('checking mesh') != 1:
        raise ValueError('incomplete_native_mesh_check')
    measures = {}
    if checks[0][1] is not None:
        measures['modified_centroid_cells'] = int(checks[0][1])
    if checks[0].group('periodic'):
        periodic_ids = [int(m) for m in re.findall(r'Periodic zone (\d+):', checks[0].group('periodic'), re.I)]
        if periodic_ids:
            measures['periodic_zones'] = periodic_ids
    for label, key in (('volume', 'minimum_volume'), ('face area', 'minimum_face_area')):
        values = re.findall(rf'^\s*minimum {label}\s*\([^)]+\):\s*(\S+)', text[:checks[0].start()], re.I | re.M)
        if len(values) != 1:
            raise ValueError('missing_native_check:' + key)
        value = float(values[0])
        if not _is_finite(value) or value <= 0:
            raise ValueError('mesh_topology_corrupt')
        measures[key] = value
    return measures


def _length(v):
    return np.linalg.norm(v, axis=1)


def _dot(a, b):
    return np.einsum('ij,ij->i', a, b)


def _cos(a, b):
    return np.clip(_dot(a, b)/(_length(a)*_length(b)), -1., 1.)


class CellBudgetExceeded(ValueError):
    def __init__(self, measured, limit):
        super().__init__('cell_budget_exceeded')
        self.measured = int(measured)
        self.limit = limit


def measured_mesh_quality(
    case_path,
    *,
    profile='internal-steady-rans',
    max_cells=None,
    expected_components: int | None = 1,
    expected_cell_zones: int | None = None,
    allow_nonconformal_blocks: bool = False,
):
    """Face-based orthogonality, projected face skew, aspect and signed pyramid volumes."""
    with h5py.File(case_path, 'r') as handle, np.errstate(invalid='raise', divide='raise'):
        mesh = handle['meshes/1']
        n = _scalar(mesh.attrs['cellCount'])
        if max_cells is not None and n > max_cells:
            raise CellBudgetExceeded(n, max_cells)
        if _scalar(mesh.attrs['dimension']) != 3:
            raise ValueError('expected a 3D volume mesh')
        points,faces,spans,owner,other = face_topology(mesh)
        types = set(map(int,mesh['cells/zoneTopology/cellType'][:]))
        if 0 in types:
            types.remove(0)
            for group in mesh['cells/ctype'].values():
                if 'cell-types' in group:
                    types.update(map(int,np.unique(group['cell-types'][:])))
        if not types or types - {2,4,5,6,7}:
            raise ValueError('unverified_cell_topology')
        topo = mesh['faces/zoneTopology']
        ids = dict(zip(topo['name'].asstr()[0].split(';'),map(int,topo['id'][:]),strict=True))
        if len(set(ids.values()))!=len(ids):
            raise ValueError('duplicate_face_zone_id')
        active = owner >= 0
        inner = other>=0
        graph = coo_matrix((np.ones(inner.sum(),bool),(owner[inner],other[inner])),shape=(n,n))
        components = connected_components(graph,directed=False,return_labels=False)
        if expected_components is not None:
            if components != expected_components:
                raise ValueError(f'disconnected_fluid_regions:{components}')
        else:
            cell_topo = mesh['cells/zoneTopology']
            cell_zone_spans = list(zip(map(int, cell_topo['minId'][:]), map(int, cell_topo['maxId'][:]), strict=True))
            zone_count = len(cell_zone_spans)
            if expected_cell_zones is not None and zone_count < expected_cell_zones:
                raise ValueError(f'missing_cell_zones:{zone_count}:{expected_cell_zones}')
            if components < 1 or (not allow_nonconformal_blocks and components > zone_count):
                raise ValueError(f'disconnected_region_fragments:{components}:{zone_count}')
            # Verify each cell zone is internally connected unless Fluent grouped non-conformal multi-body blocks.
            if not allow_nonconformal_blocks:
                u_in, v_in = owner[inner], other[inner]
                for lo, hi in cell_zone_spans:
                    start_idx, stop_idx = lo - 1, hi
                    zone_n = stop_idx - start_idx
                    if zone_n <= 0:
                        raise ValueError('empty_cell_zone')
                    in_zone = (u_in >= start_idx) & (u_in < stop_idx) & (v_in >= start_idx) & (v_in < stop_idx)
                    sub = coo_matrix(
                        (np.ones(int(in_zone.sum()), bool), (u_in[in_zone] - start_idx, v_in[in_zone] - start_idx)),
                        shape=(zone_n, zone_n),
                    )
                    if connected_components(sub, directed=False, return_labels=False) != 1:
                        raise ValueError(f'disconnected_cells_in_zone:{lo}-{hi}')
        active_idx = np.flatnonzero(active)
        active_count = len(active_idx)
        active_faces = [faces[i] for i in active_idx]
        del faces
        a_sizes = np.fromiter(map(len, active_faces), dtype=np.int64, count=active_count)
        vertices = np.concatenate(active_faces)
        del active_faces
        start = np.cumsum(a_sizes) - a_sizes
        face = np.repeat(np.arange(active_count), a_sizes)
        nxt = np.arange(1, len(vertices) + 1)
        nxt[start + a_sizes - 1] = start
        a = points[vertices]
        ref = np.add.reduceat(a, start) / a_sizes[:, None]
        # CFF loops face into c0. Sum oriented triangles about the local face origin.
        tri = np.cross(a[nxt] - ref[face], a - ref[face]) * .5
        a_area_vec = np.add.reduceat(tri, start)
        a_area = _length(a_area_vec)
        if np.any(a_area <= 0):
            raise ValueError('zero_area_face')
        weight = _dot(tri, a_area_vec[face]) / a_area[face] ** 2
        a_fc = np.add.reduceat((a + a[nxt]) * weight[:, None], start) / 3 + ref / 3
        a_radius = np.maximum.reduceat(_length(a - a_fc[face]), start)
        area_vec = np.zeros((len(owner), 3))
        area = np.zeros(len(owner))
        fc = np.zeros((len(owner), 3))
        radius = np.zeros(len(owner))
        area_vec[active_idx] = a_area_vec
        area[active_idx] = a_area
        fc[active_idx] = a_fc
        radius[active_idx] = a_radius
        # Normalized offset of the face centroid from the intersection with the dual edge.
        inner_in_active = inner[active]
        side = np.concatenate((owner[active],other[inner]))
        fi = np.concatenate((active_idx,np.flatnonzero(inner)))
        normal = np.concatenate((area_vec[active],-area_vec[inner]))
        closure = np.zeros((n,3))
        np.add.at(closure,side,normal)
        if np.any(_length(closure)>1.e-7*np.bincount(side,weights=area[fi],minlength=n)):
            raise ValueError('open_or_inconsistent_cell_shell')
        center = np.zeros((n,3))
        np.add.at(center,side,fc[fi])
        center /= np.bincount(side)[:,None]
        radial = fc[fi]-center[side]
        vol = np.bincount(side,weights=_dot(radial,normal)/3,minlength=n)
        if not np.isfinite(vol).all():
            raise ValueError('non_finite_cell_volume')
        if np.any(vol<=0):
            idx=int(vol.argmin())
            metrics={'min_cell_volume':float(vol[idx])}
            return dict(metrics=metrics,cell_types=sorted(types),cell_count=n,components=components,
                        non_positive_cell_count=int((vol<=0).sum()),volume_m3=float(vol.sum()),zones={},
                        worst=dict(min_cell_volume=dict(cell_id=idx+1,center_m=center[idx].tolist())),
                        evidence_source='offline_cff', quality_gate=evaluate_mesh_quality(metrics,profile=profile))
        alignment = _cos(normal,radial)
        d = center[other[inner]]-center[owner[inner]]
        dual = _cos(area_vec[inner],d)
        alignment[:active_count][inner_in_active] = np.minimum(alignment[:active_count][inner_in_active],dual)
        alignment[active_count:] = np.minimum(alignment[active_count:],dual)
        oq = np.ones(n)
        np.minimum.at(oq,side,alignment)
        offset = radial[:active_count].copy()
        offset[inner_in_active] -= d*(_dot(offset[inner_in_active],area_vec[inner])/_dot(d,area_vec[inner]))[:,None]
        bndry_vec = area_vec[active][~inner_in_active]
        bndry_area = area[active][~inner_in_active]
        offset[~inner_in_active] -= bndry_vec*(_dot(offset[~inner_in_active],bndry_vec)/bndry_area**2)[:,None]
        face_skew = np.zeros(len(owner))
        face_skew[active] = _length(offset)/radius[active]
        cell_skew = np.zeros(n)
        np.maximum.at(cell_skew,side,face_skew[fi])
        nearest = np.full(n,np.inf)
        farthest = np.zeros(n)
        np.minimum.at(nearest,side,np.abs(_dot(radial,normal))/area[fi])
        np.maximum.at(farthest,side,_length(radial))
        aspect = farthest/nearest
        metrics = {}
        worst = {}
        for key,values in [('min_cell_volume',vol),('min_face_alignment',oq),
                           ('max_dual_offset_ratio',cell_skew),('max_radial_aspect',aspect)]:
            if not np.isfinite(values).all():
                raise ValueError('nonfinite_metric:'+key)
            idx = int(values.argmin() if key.startswith('min') else values.argmax())
            metrics[key] = float(values[idx])
            worst[key] = dict(cell_id=idx+1,center_m=center[idx].tolist())
        radial_by_face = np.zeros((len(owner),3))
        radial_by_face[active] = radial[:active_count]
        zones = {}
        for name,(span,is_interior) in spans.items():
            if is_interior or not np.all(active[span]):
                continue
            total = area[span].sum()
            distances = 2*np.abs(_dot(radial_by_face[span],area_vec[span]))/area[span]
            zones[name] = dict(id=ids[name],area_m2=float(total),centroid_m=np.average(fc[span],0,area[span]).tolist(),
                               mean_normal=(area_vec[span].sum(0)/total).tolist(),faces=span.stop-span.start,
                               adjacent_depth_median_m=float(np.median(distances)))
        active_verts = np.unique(vertices)
        active_pts = points[active_verts]
        return dict(metrics=metrics,cell_types=sorted(types),cell_count=n,volume_m3=float(vol.sum()),components=components,
                    bbox_m=[active_pts.min(0).tolist(),active_pts.max(0).tolist()], non_positive_cell_count=int((vol<=0).sum()),
                    evidence_source='offline_cff', quality_gate=evaluate_mesh_quality(metrics,profile=profile),
                    zones=zones,worst=worst,
                    definitions='CFF: signed volume, face/cell cosine, dual offset / face radius, radial aspect')


def native_gate(metrics, profile, *, polyhedra):
    """Polyhedra lack a regular reference shape. Gate their orthoskew, not a zero angle field."""
    values = dict(metrics)
    if polyhedra:
        oq = values.get('min_orthogonal_quality')
        angle = values.get('max_skewness')
        if not _is_finite(oq) or not _is_finite(angle) or not 0<=angle<=1 or not 0<=oq<=1:
            raise ValueError('invalid_poly_quality')
        values['max_skewness'] = max(1-oq,angle)
    gate = evaluate_mesh_quality(values,profile=profile)
    gate['skewness_basis'] = 'max(orthoskew, nonpoly equiangle)' if polyhedra else 'equiangle'
    for check in gate['checks']:
        check['source'] = 'offline_cff' if check['metric'] == 'min_cell_volume' else 'fluent_native'
    return gate
