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
    # SP0 can report its polyhedral centroid correction between progress dots.
    # Accept only this exact informational line, not arbitrary diagnostics.
    checks = list(re.finditer(
        r'^\s*Checking mesh\.*\s*'
        r'(?:Info: Used modified centroid in (\d+) cell\(s\) to prevent left-handed faces\.*\s*)?'
        r'Done\.\s*$', text, re.I | re.M))
    if len(checks) != 1 or text.lower().count('checking mesh') != 1:
        raise ValueError('incomplete_native_mesh_check')
    measures = {}
    if checks[0][1] is not None:
        measures['modified_centroid_cells'] = int(checks[0][1])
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


def measured_mesh_quality(case_path, *, profile='internal-steady-rans', max_cells=None):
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
        inner = other>=0
        graph = coo_matrix((np.ones(inner.sum(),bool),(owner[inner],other[inner])),shape=(n,n))
        components = connected_components(graph,directed=False,return_labels=False)
        if components != 1:
            raise ValueError(f'disconnected_fluid_regions:{components}')
        sizes = np.fromiter(map(len,faces),dtype=np.int64,count=len(faces))
        vertices = np.concatenate(faces)
        del faces
        start = np.cumsum(sizes)-sizes
        face = np.repeat(np.arange(len(sizes)),sizes)
        nxt = np.arange(1,len(vertices)+1)
        nxt[start+sizes-1] = start
        a = points[vertices]
        ref = np.add.reduceat(a,start)/sizes[:,None]
        # CFF loops face into c0. Sum oriented triangles about the local face origin.
        tri = np.cross(a[nxt]-ref[face],a-ref[face])*.5
        area_vec = np.add.reduceat(tri,start)
        area = _length(area_vec)
        if np.any(area <= 0):
            raise ValueError('zero_area_face')
        weight = _dot(tri,area_vec[face])/area[face]**2
        fc = np.add.reduceat((a+a[nxt])*weight[:,None],start)/3 + ref/3
        # Normalized offset of the face centroid from the intersection with the dual edge.
        side = np.concatenate((owner,other[inner]))
        fi = np.concatenate((np.arange(len(owner)),np.flatnonzero(inner)))
        normal = np.concatenate((area_vec,-area_vec[inner]))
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
        alignment[:len(owner)][inner] = np.minimum(alignment[:len(owner)][inner],dual)
        alignment[len(owner):] = np.minimum(alignment[len(owner):],dual)
        oq = np.ones(n)
        np.minimum.at(oq,side,alignment)
        offset = radial[:len(owner)].copy()
        offset[inner] -= d*(_dot(offset[inner],area_vec[inner])/_dot(d,area_vec[inner]))[:,None]
        offset[~inner] -= area_vec[~inner]*(_dot(offset[~inner],area_vec[~inner])/area[~inner]**2)[:,None]
        radius = np.maximum.reduceat(_length(a-fc[face]),start)
        face_skew = _length(offset)/radius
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
        zones = {}
        for name,(span,is_interior) in spans.items():
            if is_interior:
                continue
            total = area[span].sum()
            distances = 2*np.abs(_dot(radial[span],area_vec[span]))/area[span]
            zones[name] = dict(id=ids[name],area_m2=float(total),centroid_m=np.average(fc[span],0,area[span]).tolist(),
                               mean_normal=(area_vec[span].sum(0)/total).tolist(),faces=span.stop-span.start,
                               adjacent_depth_median_m=float(np.median(distances)))
        return dict(metrics=metrics,cell_types=sorted(types),cell_count=n,volume_m3=float(vol.sum()),components=components,
                    bbox_m=[points.min(0).tolist(),points.max(0).tolist()], non_positive_cell_count=int((vol<=0).sum()),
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
