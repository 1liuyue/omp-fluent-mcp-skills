"""Verified CFF diagnostics. Section interpolation is piecewise constant, not a solver flux."""
from itertools import pairwise
import re

import h5py
import numpy as np
from pydantic import Field

from .cff_pair import read_cell_field
from .cff_reader import read_cff_face_field_merged
from .connectivity import face_topology
from .study_metrics import _areas, summarize
from .solve_evidence import verified_solution
from ..store import RunStore
from ..studies.study import checked, digest, validate_binding
from ..tx.spec_fields import _Strict


class Survey(_Strict):
    point: str
    compare: list[str] = Field(default_factory=list,max_length=8)
    outlet: str = Field(min_length=1)
    species: str | None = None
    normal: list[float] = Field(min_length=2,max_length=3)
    upstream_m: list[float] = Field(min_length=3,max_length=32)
    reverse_limit: float = Field(ge=0,lt=1)
    profile_tol: float = Field(gt=0,lt=1)
    flux_tol: float = Field(gt=0,lt=1)
    jump_limit: float = Field(gt=0,le=1)
    bins: int = Field(default=4,ge=2,le=16)


def split_flux(outward, area):
    if (outward.ndim!=1 or outward.shape!=area.shape or not np.isfinite(outward).all()
            or not np.isfinite(area).all() or np.any(area<=0) or not len(area)):
        raise ValueError('invalid port coverage')
    reverse = outward<0
    forward = float(outward[~reverse].sum())
    back = float((-outward[reverse]).sum())
    return dict(outgoing_kg_s=forward,incoming_kg_s=back,net_outward_kg_s=forward-back,
                reverse_faces=int(reverse.sum()),faces=len(area),reverse_area_fraction=float(area[reverse].sum()/area.sum()),
                reverse_to_forward=back/forward if forward else None)


def _cut(xyz, vertices, ends, face, owner, other, count, normal, origin):
    # Half-open edge crossings: count a plane coincident with a mesh layer only once.
    distance = (xyz-origin)@normal
    left, right = distance[vertices],distance[ends]
    cross = (left<0)!=(right<0)
    index = face[cross]
    a,b = xyz[vertices[cross]],xyz[ends[cross]]
    hit = a-origin + (b-a)*(left[cross]/(left[cross]-right[cross]))[:,None]
    if xyz.shape[1]==2:
        # Two oppositely directed edges per CFF segment. Use the first directed edge.
        keep = np.arange(0,len(index),2)
        weight = (hit[keep]@np.array([-normal[1],normal[0]]))*np.sign(left[cross][keep]-right[cross][keep])
        index = index[keep]
    else:
        counts = np.bincount(index)
        if np.any(counts%2):
            raise ValueError('unpaired face intersections')
        signs = np.sign(left[cross]-right[cross])
        multiple = np.flatnonzero(counts>2)
        if multiple.size:
            # Warped polyhedral faces can have more than two crossings. Intersect
            # oriented triangles about the ring mean, cancelling shared spokes.
            keep = counts[index]==2
            index, hit, signs = index[keep], hit[keep], signs[keep]
            edges = np.isin(face,multiple)
            rings = face[edges]
            _, starts, repeats = np.unique(rings,return_index=True,return_counts=True)
            first = xyz[vertices[edges]]
            centers = np.add.reduceat(first,starts)/repeats[:,None]
            triangles = np.stack((first,xyz[ends[edges]],np.repeat(centers,repeats,axis=0)),axis=1)-origin
            following = np.roll(triangles,-1,axis=1)
            d,e = triangles@normal,following@normal
            active = (d<0)!=(e<0)
            u,v = d[active],e[active]
            hits = triangles[active]+(following[active]-triangles[active])*(u/(u-v))[:,None]
            index = np.concatenate((index,np.repeat(rings,active.sum(axis=1))))
            hit = np.concatenate((hit,hits))
            signs = np.concatenate((signs,np.sign(u-v)))
        weight = (np.cross(hit[::2],hit[1::2])@normal)*signs[::2]/2
        index = index[::2]
    inner = other[index]>=0
    area = np.bincount(owner[index],weights=weight,minlength=count)-np.bincount(other[index[inner]],weights=weight[inner],minlength=count)
    if not np.isfinite(area).all() or not np.any(area):
        raise ValueError('station misses fluid')
    if area.sum()<0:
        area = -area
    if np.min(area)<-1e-10*area.sum():
        raise ValueError('inconsistent section orientation')
    return np.maximum(area,0.)


def _transport(cas, cells, species, spec, centers, velocity, density, a, b, limit):
    field = read_cell_field(cells['SV_Y'],spec['physics']['species']['components'].index(species))
    dx = centers[b]-centers[a]
    h = np.linalg.norm(dx,axis=1)
    if not len(h) or np.any(h<=0) or not np.isfinite(h).all() or not np.isfinite(field).all():
        raise ValueError('invalid transport stencil')
    jump = abs(field[a]-field[b])
    slope = jump/h
    peak = int(np.argmax(slope))
    score = dict(adjacent_pairs=len(h), jump_p95=float(np.quantile(jump,.95)),max_jump=float(jump.max()),
                 over_limit_fraction=float(np.mean(jump>limit)),gradient_p95_per_m=float(np.quantile(slope,.95)),
                 peak_per_m=float(slope[peak]),peak_midpoint_m=((centers[a[peak]]+centers[b[peak]])/2).tolist())
    turbulent = spec['physics']['turbulence'] != 'laminar'
    diffusion = dict(status='UNKNOWN',basis='first-order upwind equivalent |u_parallel| h / 2 divided by effective diffusivity; not actual scheme error')
    fluids = {region['material'] for region in spec['topology']['regions'].values() if region['kind'] == 'fluid'}
    if len(fluids) != 1:
        return field, score, dict(diffusion, reason='ambiguous_transport_material')
    law = spec['materials'][fluids.pop()]['properties'].get('diffusivity_m2_s', {})
    effective = law.get('value')
    if (law.get('kind') != 'constant' or type(effective) not in (int, float)
            or not 0 < effective < np.inf):
        return field, score, dict(diffusion, reason='missing_constant_diffusivity')
    if turbulent:
        settings = cas['settings/Rampant Variables'].asstr()[0]
        matches = re.findall(r'\(species/sct\s+([^()\s]+)\)',settings)
        if len(matches)!=1 or 'SV_MU_T' not in cells or '(udf/viscous/schmidt-fcn "none")' not in settings:
            return field,score,dict(diffusion,reason='missing_constant_sct_or_eddy_viscosity')
        sct = float(matches[0])
        mut = read_cell_field(cells['SV_MU_T'])
        if not 0<sct<np.inf or not np.isfinite(mut).all() or np.any(mut<0):
            raise ValueError('invalid eddy diffusivity')
        diffusion['schmidt'] = sct
        eddy = mut/(density*sct)
        effective = effective+(eddy[a]+eddy[b])/2
    pe = abs(np.einsum('ij,ij->i',(velocity[a]+velocity[b])/2,dx))/effective
    if not np.isfinite(pe).all():
        raise ValueError('nonfinite mesh Peclet')
    active = jump>limit
    diffusion.update(status='indicator',peclet_p95=float(np.quantile(pe,.95)),
                     upwind_ratio_p95=float(np.quantile(pe/2,.95)),
                     high_jump_and_pe_gt_two=int(np.count_nonzero(active & (pe>2))))
    return field,score,diffusion


def _band_fractions(polygons, axis, bounds):
    """Clip each constant face integral to fixed physical strips, including crossing faces."""
    fractions = np.zeros((len(bounds)-1,len(polygons)))
    for i,polygon in enumerate(polygons):
        x = polygon@axis
        if len(axis)==2:
            low,high = x.min(),x.max()
            if high==low:
                raise ValueError('degenerate outlet segment')
            fractions[:,i] = np.diff(np.clip(bounds,low,high))/(high-low)
            continue
        # Cumulative oriented projected area to the left of each strip boundary.
        area = _areas([polygon])[0]
        cumulative = [0.]
        for edge in bounds[1:-1]:
            if edge<=x.min():
                cumulative.append(0.)
            elif edge>=x.max():
                cumulative.append(1.)
            else:
                clipped = []
                for j,v in enumerate(polygon):
                    if (x[j-1]<edge)!=(x[j]<edge):
                        clipped.append(v+(polygon[j-1]-v)*((edge-x[j])/(x[j-1]-x[j])))
                    if x[j]<edge:
                        clipped.append(v)
                cumulative.append(_areas([np.asarray(clipped)])[0]/area)
        fractions[:,i] = np.diff([*cumulative,1.])
    if np.any(fractions < -1e-8) or not np.allclose(fractions.sum(0),1.):
        raise ValueError('invalid strip area partition')
    return fractions


def _one(store, cfg, objectives):
    spec = checked(store)
    receipt, source = verified_solution(store,verify_fields=True)
    root = store.run_dir/'solve/final'
    normal = np.asarray(cfg.normal)
    if (len(normal)!=spec['source']['dimension'] or not np.isclose(np.linalg.norm(normal),1.)
            or spec['expanded_boundaries'][cfg.outlet]['kind']!='pressure-outlet'
            or not all(x>y>0 for x,y in pairwise(cfg.upstream_m))):
        raise ValueError('expected an outlet, outward unit normal and descending positive upstream distances')
    normal = normal/np.linalg.norm(normal)
    with h5py.File(root/'final.cas.h5') as cas,h5py.File(root/'final.dat.h5') as dat:
        xyz, faces, zones, owner, other = face_topology(cas['meshes/1'])
        count = receipt['pair']['cell_count']
        sizes = np.fromiter(map(len,faces),int)
        vertices = np.concatenate(faces)
        start = np.cumsum(sizes)-sizes
        face = np.repeat(np.arange(len(sizes)),sizes)
        ends = np.roll(vertices,-1)
        ends[start+sizes-1] = vertices[start]
        fc = np.add.reduceat(xyz[vertices],start)/sizes[:,None]
        inner = other>=0
        a,b = owner[inner],other[inner]
        centers = np.zeros((count,len(normal)))
        np.add.at(centers,owner,fc)
        np.add.at(centers,b,fc[inner])
        hits = np.bincount(owner,minlength=count)+np.bincount(b,minlength=count)
        if np.any(hits==0):
            raise ValueError('cell without faces')
        centers /= hits[:,None]
        cells = dat['results/1/phase-1/cells']
        velocity = np.column_stack([read_cell_field(cells['SV_'+axis]) for axis in 'UVW'[:len(normal)]])
        density = read_cell_field(cells['SV_DENSITY'])
        pressure = read_cell_field(cells['SV_P'])
        if any(len(x)!=count or not np.isfinite(x).all() for x in (velocity,density,pressure)) or np.any(density<=0):
            raise ValueError('invalid velocity/density/pressure coverage')
        scalar = None
        gradient = diffusion = {'status':'not_applicable'}
        if cfg.species:
            scalar,gradient,diffusion = _transport(cas,cells,cfg.species,spec,centers,velocity,density,a,b,cfg.jump_limit)
    def boundary(key):
        record = read_cff_face_field_merged(root/'final.dat.h5',key)
        if not record['has_explicit_ids']:
            raise ValueError('face IDs required')
        return record['values']
    flux = boundary('SV_FLUX')
    ports = {}
    for role,bc in spec['expanded_boundaries'].items():
        if not bc['kind'].endswith('outlet'):
            continue
        span,interior = zones[bc['zone']]
        if interior:
            raise ValueError('invalid outlet zone')
        areas = _areas([xyz[f] for f in faces[span]])
        ports[role] = split_flux(flux[span],areas)
        if role==cfg.outlet:
            out, weights = span,areas
    outlet_nodes = xyz[np.concatenate(faces[out])]
    center = (outlet_nodes.min(0)+outlet_nodes.max(0))/2
    center += normal*((outlet_nodes[0]-center)@normal)
    diameter = np.sqrt(weights.sum()) if len(normal)==3 else weights.sum()
    if np.max(abs((outlet_nodes-center)@normal))>diameter*1e-5 or np.any((center-centers[owner[out]])@normal<=0):
        raise ValueError('planar outlet with matching outward normal required')
    port = ports[cfg.outlet]
    if port['net_outward_kg_s']<=0:
        raise ValueError('no net outflow')
    # Additive face terms sum to the measured integral; binning is not an adjoint attribution.
    axis = np.eye(len(normal))[np.argmin(abs(normal))]
    axis -= normal*(axis@normal)
    axis /= np.linalg.norm(axis)
    coordinate = (outlet_nodes-center)@axis
    bounds = np.linspace(coordinate.min(),coordinate.max(),cfg.bins+1)
    fractions = _band_fractions([xyz[f]-center for f in faces[out]],axis,bounds)
    local = {}
    fields = {}
    for name,obj in objectives.items():
        if cfg.outlet not in (obj['role'],obj.get('reference')):
            continue
        w = weights if obj['weighting']=='area' else abs(flux[out])
        if obj['metric']=='mass_flow':
            terms = -flux[out]
        else:
            key = {'pressure_drop':'SV_P','uniformity':'SV_Y','temperature':'SV_T'}[obj['metric']]
            if key not in fields:
                fields[key] = boundary(key)[out]
            v = fields[key]
            if key=='SV_Y':
                v = v[:,spec['physics']['species']['components'].index(obj['species'])]
                mean = summarize(v,w)
                if mean<=1e-15:
                    raise ValueError('undefined uniformity')
                v = 1-abs(v-mean)/(2*mean)
            terms = (-1 if obj.get('reference')==cfg.outlet else 1)*w*v/w.sum()
        if len(terms)!=len(weights) or not np.isfinite(terms).all():
            raise ValueError('missing outlet objective coverage')
        local[name] = (fractions@terms).tolist()
    stations = []
    profiles = []
    axial = velocity@normal
    for distance in cfg.upstream_m:
        area = _cut(xyz,vertices,ends,face,owner,other,count,normal,center-distance*normal)
        ids = area>0
        area = area[ids]
        speed = axial[ids]
        flow = area*speed*density[ids]
        forward = np.maximum(flow,0.)
        if flow.sum()<=0:
            raise ValueError('nonpositive section throughflow')
        mean = summarize(speed,area)
        part = dict(upstream_m=distance,area_m2=float(area.sum()),forward_kg_s=float(forward.sum()),
                    reverse_kg_s=float((-flow[flow<0]).sum()),mean_axial_m_s=mean,pressure_pa=summarize(pressure[ids],area),
                    net_discrepancy=abs(float(flow.sum())/port['net_outward_kg_s']-1))
        transverse = (centers[ids]-center)@axis
        bands = np.searchsorted(bounds[1:-1],transverse,side='right')
        coverage = np.bincount(bands,weights=area,minlength=cfg.bins)
        if np.any(coverage<=0) or mean<=0:
            raise ValueError('incomplete transverse profile')
        profiles.append(np.bincount(bands,weights=area*speed)/coverage/mean)
        if scalar is not None:
            values = scalar[ids]
            part['species_mean'] = summarize(values,forward)
            part['uniformity'] = summarize(values,forward,mixing=True) if part['species_mean']>1e-15 else None
        stations.append(part)
    changes = [float(np.max(abs(x-y))) for x,y in pairwise(profiles)]
    slopes = [(x['pressure_pa']-y['pressure_pa'])/(x['upstream_m']-y['upstream_m']) for x,y in pairwise(stations)]
    drift = abs(slopes[-1]-slopes[-2])/max(map(abs,slopes[-2:])) if any(slopes[-2:]) else None
    flags = []
    if port['reverse_to_forward']>cfg.reverse_limit:
        flags.append('backflow')
    if max(abs(s['area_m2']/weights.sum()-1) for s in stations[-3:])>cfg.profile_tol:
        flags.append('section_area_change')
    if max(s['net_discrepancy'] for s in stations[-3:])>cfg.flux_tol:
        flags.append('cut_flux_inconsistent')
    if max(changes[-2:])>cfg.profile_tol or drift is None or drift>cfg.profile_tol:
        flags.append('hydrodynamic_development_not_established')
    if scalar is not None:
        values = [s['uniformity'] for s in stations[-3:]]
        if None in values or max(values)-min(values)>cfg.profile_tol:
            flags.append('scalar_still_developing')
    return dict(run_id=store.run_dir.name,source=source,case_sha256=receipt['cas_sha256'],data_sha256=receipt['dat_sha256'],
                stops=[s['stop'] for s in receipt['stages']],
                ports=ports,stations=stations,gradient=gradient,numerical_diffusion=diffusion,
                discretization=receipt['methods']['discretization'],profile_change=changes,pressure_gradients_pa_m=slopes,
                gradient_relative_drift=drift,flags=flags,outlet_check='review_extension' if flags else 'no_flag_in_sampled_window',
                local=dict(axis=axis.tolist(),origin_m=center.tolist(),edges_m=bounds.tolist(),terms=local,
                           area_m2=(fractions@weights).tolist()))


def diagnose(control, definition, options):
    cfg = Survey.model_validate(options)
    names = [cfg.point,*cfg.compare]
    if len(set(names))!=len(names):
        raise ValueError('duplicate survey point')
    rows, comparisons = {}, []
    baseline = None
    for name in names:
        point = definition['points'][name]
        store = RunStore(control.run_dir.parent/point['run_id'])
        spec = checked(store)
        _,verified = validate_binding(store,spec['study_point'])
        if (verified!=definition or (store.get_kv('solve_job') or {}).get('state')!='completed'
                or (store.get_recovery_state() or {}).get('halted')):
            raise ValueError('completed bound study point required')
        row = _one(store,cfg,point['objectives'])
        if len(names)>1 and any(stop!='converged' for stop in row['stops']):
            raise ValueError('comparison requires converged points')
        key = digest([spec['source'],spec['topology'], spec['materials'], spec['expanded_boundaries'],
                      spec['physics'], spec['sources'], spec['execution'],row['discretization']])
        if baseline and key!=baseline:
            raise ValueError('different operating point or numerical method')
        baseline = key
        rows[name] = row
    for first,second in pairwise(names):
        x,y = rows[first]['local'],rows[second]['local']
        if not all(np.allclose(x[k],y[k],rtol=1e-6,atol=1e-10) for k in ('axis','origin_m','edges_m')):
            raise ValueError('different outlet coordinates')
        differences = {key:(np.array(y['terms'][key])-values).tolist() for key,values in x['terms'].items()}
        comparisons.append(dict(first=first,second=second,outlet_delta_by_strip=differences,
                                outlet_delta={k:sum(v) for k,v in differences.items()}))
    return dict(status='ok',physical_qualified=False,plan=options,plan_sha256=digest(options),points=rows,comparisons=comparisons,
                basis='outward CFF flux; unit planar depth; cell-constant cuts, forward mass weighting; neighbor slopes between face-shell averages; signed outlet contributions only; no causal attribution or outlet independence claim')
