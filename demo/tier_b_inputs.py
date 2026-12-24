"""Reproducible public regression inputs; no Fluent calls or previous-run dependencies."""
from __future__ import annotations

import json
from collections import defaultdict
from itertools import product
from pathlib import Path

from omp_platform.project import init_project, register_input_file


def _block(axes, active, classify, interior, node_offset, cell_offset):
    dim = len(axes)
    cells = {pos: i for i, pos in enumerate(active, cell_offset + 1)}
    nodes, faces = {}, defaultdict(list)
    # Fluent face winding: normal directed into c0 in 3D, c0 to the left in 2D.
    for pos, c0 in cells.items():
        for axis, sign in product(range(dim), (-1, 1)):
            adjacent = list(pos)
            adjacent[axis] += sign
            c1 = cells.get(tuple(adjacent), 0)
            if c1 and c1 < c0:
                continue
            name = interior if c1 else classify(pos, axis, sign)
            corners = [(0,), (1,)] if dim == 2 else [(0, 0), (1, 0), (1, 1), (0, 1)]
            if (dim == 3 and sign > 0) or (dim == 2 and (axis == 0) == (sign < 0)):
                corners.reverse()
            ids = []
            for offset in corners:
                node = list(pos)
                node[axis] += int(sign > 0)
                for i, bit in enumerate(offset, 1):
                    node[(axis + i) % dim] += bit
                ids.append(nodes.setdefault(tuple(node), node_offset + len(nodes) + 1))
            faces[name].append((*ids, c0, c1))
    return nodes, faces, len(cells)


def write_blocks(path: Path, blocks, zones):
    """Independent Cartesian blocks. Coincident wall coordinates do not imply shared nodes."""
    dim = len(blocks[0][2])
    points, faces, regions, kinds = [], {}, [], {}
    count = 0
    for name, kind, axes, active, classify in blocks:
        if len(axes) != dim or kind not in ('fluid', 'solid'):
            raise ValueError('Invalid Cartesian block')
        interior = 'interior' if len(blocks) == 1 else 'inside-' + name
        nodes, rows, size = _block(axes, active, classify, interior, len(points), count)
        if not size or rows.keys() & faces.keys() or interior in zones:
            raise ValueError('Empty block or shared face label')
        points.extend(tuple(axis[i] for axis, i in zip(axes, node, strict=True)) for node in nodes)
        regions.append((name, kind, count + 1, count + size))
        count += size
        if interior in rows:
            kinds[interior] = 'interior'
        faces.update(rows)
    kinds.update(zones)
    if kinds.keys() != faces.keys() or len(kinds) + len(regions) != len(set(kinds).union(r[0] for r in regions)):
        raise ValueError('Missing, duplicate or undeclared mesh zone')
    codes = {'interior': 2, 'velocity-inlet': 10, 'pressure-outlet': 5, 'wall': 3}
    with path.open('w', encoding='ascii', newline='\n') as out:
        print(f'(2 {dim})\n(10 (0 1 {len(points):x} 0 {dim}))\n(12 (0 1 {count:x} 0 0))', file=out)
        print(f'(13 (0 1 {sum(map(len, faces.values())):x} 0 0))\n(10 (1 1 {len(points):x} 1 {dim}) (', file=out)
        for point in points:
            print(*(f'{v:.12g}' for v in point), file=out)
        print('))', file=out)
        labels = []
        for zid, (name, kind, first, last) in enumerate(regions, 16):
            code = 1 if kind == 'fluid' else 17
            print(f'(12 ({zid:x} {first:x} {last:x} {code:x} {dim + 1}))', file=out)
            labels.append(f'(45 ({zid} {kind} {name})())')
        start = 1
        for zid, (name, kind) in enumerate(kinds.items(), 16 + len(regions)):
            end = start + len(faces[name]) - 1
            if end < start:
                raise ValueError(f'Empty mesh zone {name}')
            print(f'(13 ({zid:x} {start:x} {end:x} {codes[kind]:x} {2 if dim == 2 else 4}) (', file=out)
            for face in faces[name]:
                print(*(format(v, 'x') for v in face), file=out)
            print('))', file=out)
            labels.append(f'(45 ({zid} {kind} {name})())')
            start = end + 1
        print(*labels, sep='\n', file=out)
    return count


def _quantity(value, unit):
    return {'value': value, 'unit': unit, 'origin': 'public regression definition', 'confirmed': True}


def _planar_grid(path, axes, classify, zones):
    """Stream a rectangular planar grid without storing face tuples or cell dictionaries."""
    x, y = axes
    nx, ny = len(x)-1, len(y)-1
    nn = len(x)*len(y)
    ni = (nx-1)*ny + nx*(ny-1)
    with path.open('w', encoding='ascii', newline='\n') as f:
        f.write(f'(2 2)\n(10 (0 1 {nn:x} 0 2))\n(12 (0 1 {nx*ny:x} 0 0))\n')
        f.write(f'(13 (0 1 {ni+2*(nx+ny):x} 0 0))\n(10 (1 1 {nn:x} 1 2) (\n')
        for a in x:
            f.writelines(f'{a:.12g} {b:.12g}\n' for b in y)
        f.write(f'))\n(12 (10 1 {nx*ny:x} 1 3))\n(13 (11 1 {ni:x} 2 2) (\n')
        edges = defaultdict(list)
        for i in range(nx):
            for j in range(ny):
                node, cell = i*(ny+1)+j+1, i*ny+j+1
                top = node+ny+2
                if i+1 < nx:
                    f.write(f'{top-1:x} {top:x} {cell:x} {cell+ny:x}\n')
                else:
                    edges[classify((i,j),0,1)].append((top-1,top,cell))
                if j+1 < ny:
                    f.write(f'{top:x} {node+1:x} {cell:x} {cell+1:x}\n')
                else:
                    edges[classify((i,j),1,1)].append((top,node+1,cell))
                if not i:
                    edges[classify((i,j),0,-1)].append((node+1,node,cell))
                if not j:
                    edges[classify((i,j),1,-1)].append((node,top-1,cell))
        f.write('))\n')
        start = ni+1
        labels = ['(45 (16 fluid fluid)())','(45 (17 interior interior)())']
        for zid, (name, kind) in enumerate(zones.items(),18):
            code = {'velocity-inlet':10, 'pressure-outlet':5, 'wall':3}[kind]
            end = start+len(edges[name])-1
            f.write(f'(13 ({zid:x} {start:x} {end:x} {code:x} 2) (\n')
            f.writelines(f'{a:x} {b:x} {c:x} 0\n' for a,b,c in edges[name])
            f.write('))\n')
            labels.append(f'(45 ({zid} {kind} {name})())')
            start = end+1
        print(*labels, sep='\n', file=f)
    return nx*ny


def prepare_project(root: Path, definition: Path, *, variant: bool = False, resolution=None) -> Path:
    scenario = json.loads((definition / 'scenario.json').read_text(encoding='utf-8'))
    channel = scenario['model']['viscous'] == 'laminar'
    project = Path(init_project(root, definition.name)['project_dir'])
    path = project / 'work' / 'geometry' / 'grid.msh'
    register_input_file(project, definition / 'prompt.md', category='prompts')
    for file in (definition / 'scenario.json', *sorted((definition / 'expected').glob('*.json'))):
        register_input_file(project, file, category='reference')
    tol = json.loads((definition / 'expected' / 'tolerances.json').read_text())
    limits = {k: v for k, v in tol.items() if k.endswith('_rel_tol')}
    conditions = {'outlet': {'kind': 'pressure-outlet', 'gauge_pressure': _quantity(0, 'Pa')}}
    if channel:
        length = scenario['geometry']['H_m']
        nx, ny = resolution or ((120, 48) if variant else (100, 40))
        axes = [[scenario['geometry']['L_m'] * i / nx for i in range(nx + 1)],
                [length * (j / ny - .5) for j in range(ny + 1)]]
        active = product(range(nx), range(ny))
        def classify(pos, axis, sign):
            if axis == 0:
                return 'inlet' if sign < 0 else 'outlet'
            return 'bottom_wall' if sign < 0 else 'top_wall'
        conditions['inlet'] = {'kind': 'velocity-inlet', 'velocity_m_s': scenario['boundary_conditions']['inlet_mean_velocity_m_s']}
        conditions.update({name: {'kind': 'wall'} for name in ('bottom_wall', 'top_wall')})
        material = {'name': 'air', **scenario['fluid']}
    else:
        length = .08
        axes = [[.02*i for i in range(31)], [-.2 + .02*j for j in range(8)] + [-.04 + .01*j for j in range(9)],
                [-.04 + .01*k for k in range(9)]]
        active = ((i, j, k) for i, j, k in product(range(30), range(16), range(8)) if j >= 8 or 8 <= i < 12)
        def classify(pos, axis, sign):
            i, j, k = pos
            if axis == 0 and i == 0 and sign < 0:
                return ('main1' if k < 4 else 'main2') if variant else 'cold_inlet'
            if axis == 1 and j == 0 and sign < 0:
                return 'hot_inlet'
            return 'outlet' if axis == 0 and i == 29 and sign > 0 else 'walls'
        material = {'name': 'mixture-template', 'species': ['h2o', 'o2', 'n2'],
                    'density_law': 'volume-weighted-mixing-law', 'viscosity_pa_s': 1.72e-5,
                    'diffusivity_m2_s': 2.88e-5}
        for name, inlet in scenario['inlets'].items():
            conditions[name] = {'kind': 'velocity-inlet', 'velocity_m_s': inlet['velocity_m_s']}
        for name, bc in conditions.items():
            fraction = scenario['inlets'][name]['species_0_mass_fraction'] if name in scenario['inlets'] else 0.
            bc.update(turbulence_intensity=.05, viscosity_ratio=10.,
                      mass_fractions={'h2o': fraction, 'o2': 0., 'n2': 1. - fraction})
        conditions['walls'] = {'kind': 'wall'}
        if variant:
            main = conditions.pop('cold_inlet')
            conditions.update(main1=dict(main), main2=dict(main))
    for role, bc in conditions.items():
        bc['zone'] = role + 'v1' if variant and channel else role
    zones = {bc['zone']: bc['kind'] for bc in conditions.values()}
    def zone(*args):
        return conditions[classify(*args)]['zone']
    count = (_planar_grid(path, axes, zone, zones) if channel and resolution else
             write_blocks(path, [('fluid', 'fluid', axes, active, zone)], zones))
    entry = register_input_file(project, path)
    source = {'kind': 'mesh', 'dimension': len(axes), 'coord_unit': 'm', 'rel_path': entry['rel_path'],
              'sha256': entry['sha256'], 'cell_count': count}
    if channel:
        source['planar_depth'] = _quantity(1, 'm')
    spec = {'schema_version': 2, 'source': source, 'characteristic_length': _quantity(length, 'm'),
            'physics': {'time_mode': 'steady', 'solver': 'pressure-based', 'energy': False,
                        'turbulence': scenario['model']['viscous'], 'operating_pressure_pa': 101325.},
            'materials': {'working': material}, 'regions': {'fluid': 'working'}, 'boundaries': conditions,
            'solution': {'initialization': 'standard' if channel else 'hybrid',
                         'stages': [{'iterations': 400 if channel else 250}]},
            'acceptance': limits, 'resources': {'max_cores': 1, 'max_ram_gb': 4.},
            'origin': 'Public software regression, Fluent 24.2.0 solver defaults except specified settings', 'confirmed': True}
    (project / 'project.json').write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
    return project
