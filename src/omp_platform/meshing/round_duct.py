"""Axially swept round duct with graded rings and independently named pressure sections."""
from collections import defaultdict
import math

import numpy as np
from scipy.optimize import brentq

from .gmsh_volume import write_fluent


def sweep_pipe(path, *, diameter_m, length_m, first_height_m, rings, sectors, step_m, taps_m, max_cells):
    """Return the discretization actually exported, with inlet at x=0 and inward face winding."""
    if any(type(n) is not int or n <= 0 for n in (sectors, rings, max_cells)) or sectors < 12 or rings < 4:
        raise ValueError('invalid_counts')
    cuts = [0., *taps_m, length_m]
    if (not all(math.isfinite(v) and v > 0 for v in [diameter_m, first_height_m, step_m, *cuts[1:]])
            or any(a >= b for a, b in zip(cuts, cuts[1:]))):
        raise ValueError('expected_positive_dimensions_and_ordered_interior_sections')
    steps = [math.ceil((b-a)/step_m) for a, b in zip(cuts, cuts[1:])]
    count = sum(steps)*sectors*(rings+1)
    if count > max_cells:
        raise ValueError('cell_budget_exceeded')
    radius = diameter_m/2
    # Size the central wedge fan to avoid the polar singularity of degenerate hexahedra.
    depth = .8*radius

    def mismatch(g):
        return first_height_m * sum(g**j for j in range(rings)) - depth

    if mismatch(1.) > 0 or mismatch(1.5) < 0:
        raise ValueError('ring_growth_out_of_bounds')
    growth = brentq(mismatch, 1., 1.5)
    radii = (radius - np.r_[0., np.cumsum(first_height_m * growth**np.arange(rings))])[::-1]
    angles = np.arange(sectors)*math.tau/sectors
    yz = np.outer(radii, np.exp(1j*angles)).ravel()
    yz = np.r_[0j, yz]
    xs = np.r_[0., np.concatenate([np.linspace(a, b, n+1)[1:] for a, b, n in zip(cuts, cuts[1:], steps)])]
    xyz = np.array([(x, z.real, z.imag) for x in xs for z in yz])
    taps = {i: f'tap{j}' for j, i in enumerate(np.cumsum(steps)[:-1])}
    conditions = dict(interior='interior', feed='velocity-inlet', discharge='pressure-outlet', walls='wall')
    conditions.update(dict.fromkeys(taps.values(), 'interior'))
    groups = defaultdict(list)
    types = []
    width = len(yz)
    for i in range(len(xs)-1):
        for j in range(rings+1):
            for k in range(sectors):
                center = i*width+1
                a = center+1+j*sectors+k
                c = center+1+j*sectors+(k+1)%sectors
                face = (a-sectors, a, c, c-sectors) if j else (center, a, c)
                types.append(4 if j else 6)
                owner = len(types)
                if i == 0:
                    groups['feed'].append((face, owner, 0))
                else:
                    groups[taps.get(i, 'interior')].append((face, owner, owner-width+1))
                if i == len(xs)-2:
                    groups['discharge'].append((tuple(v+width for v in reversed(face)), owner, 0))
                # Outer edge a -> c and circumferential edge c -> inner(c).
                other = owner+sectors if j < rings else 0
                groups['interior' if other else 'walls'].append(((a, a+width, c+width, c), owner, other))
                inner = c-sectors if j else center
                neighbor = owner+1 if k+1 < sectors else owner+1-sectors
                groups['interior'].append(((c, c+width, inner+width, inner), owner, neighbor))
    write_fluent(path, [('passage', 'fluid', xyz, types)], groups, conditions)
    return dict(diameter_m=diameter_m, length_m=length_m, first_height_m=first_height_m,
                rings=rings, growth=growth, sectors=sectors, cell_count=count, axial_steps=sum(steps),
                area_m2=.5*sectors*radius**2*math.sin(math.tau/sectors),
                taps_m={name: float(xs[i]) for i, name in taps.items()},
                hexahedra=sum(steps)*sectors*rings, core_prisms=sum(steps)*sectors)
