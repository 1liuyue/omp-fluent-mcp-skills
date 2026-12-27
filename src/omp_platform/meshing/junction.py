"""Generate one hybrid prism/tetrahedral flow region from verified round STEP openings."""
import math

from ..geometry.pipe_ports import _recognize
from ..geometry.occ_worker import run_occ
from ..store import sha256_file
from .gmsh_volume import generate_volume


def mesh_junction(path, part, request, *, outlet_count, tolerance_m, first_height_m,
                  layers, size_ratio, growth, max_cells, rim_segments=None):
    return run_occ(part, request, dict(outlet_count=outlet_count, tolerance_m=tolerance_m,
                   first_height_m=first_height_m, layers=layers, size_ratio=size_ratio, growth=growth,
                   max_cells=max_cells, rim_segments=rim_segments), output=path)


def _mesh_junction(path, part, request, *, outlet_count, tolerance_m, first_height_m,
                   layers, size_ratio, growth, max_cells, rim_segments=None):
    if (type(layers) is not int or not 1 <= layers <= 100 or type(max_cells) is not int or max_cells < 1
            or not math.isfinite(first_height_m) or first_height_m <= 0
            or not 1 < growth <= 2 or not .01 < size_ratio <= .5):
        raise ValueError('invalid_prism_controls')
    if rim_segments is not None and (type(rim_segments) is not int or not 24 <= rim_segments <= 4096):
        raise ValueError('invalid_rim_segments')
    audit = _recognize(part, request, outlet_count=outlet_count, tolerance_m=tolerance_m)
    ports = audit['ports']
    d = min(v['diameter_m'] for v in ports.values())
    # Radial clearance alone misses collisions across a narrow ligament on a plenum.
    clearance = d
    for i, a in enumerate(ports.values()):
        for other in list(ports.values())[i+1:]:
            if math.dist(a['outward_normal'], other['outward_normal']) > 1.e-6:
                continue
            delta = [x-y for x, y in zip(a['centroid_m'], other['centroid_m'], strict=True)]
            if abs(sum(x*n for x, n in zip(delta, a['outward_normal'], strict=True))) <= tolerance_m:
                gap = math.hypot(*delta) - (a['diameter_m'] + other['diameter_m'])/2
                clearance = min(clearance, gap)
    thickness = first_height_m*(growth**layers-1)/(growth-1)
    if 2*thickness >= clearance or thickness > .05*d:
        raise ValueError('prism_stack_exceeds_port_clearance')
    cfg = dict(remaining_wall='wall', normal_offsets=True, min_size_m=d*size_ratio/4, max_size_m=d*size_ratio,
               tolerance=.04, refinements=[], first_height_m=first_height_m, layers=layers,
               growth=growth, max_cells=max_cells)
    if rim_segments is not None:
        if any(math.pi*p['diameter_m']/rim_segments > cfg['max_size_m'] for p in ports.values()):
            raise ValueError('rim_exceeds_max_size')
        cfg['rim_segments'] = rim_segments
    kinds = {k: v['kind'] for k, v in ports.items()} | dict(wall='wall')
    params = dict(source_path=str(part), recipe=cfg, kinds=kinds, region='passage',
                  zones={k: k if k != 'wall' else 'walls' for k in kinds},
                  cad=dict(roles={k: [v] for k, v in ports.items()}))
    result = generate_volume(params, path)
    count = sum(result[key] for key in ('tets','prisms','pyramids'))
    if count > max_cells:
        raise ValueError('cell_budget_exceeded')
    if sha256_file(part) != audit['step_sha256']:
        raise ValueError('step_changed_during_meshing')
    return dict(result, cell_count=count, first_height_m=first_height_m, config=cfg, geometry=audit)
