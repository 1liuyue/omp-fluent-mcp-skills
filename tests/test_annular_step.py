"""STEP route and forced generator regressions with an analytical fluid body."""
from copy import deepcopy
from hashlib import sha256
from importlib.util import find_spec
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from omp_platform.ir import compile_case_graph
from omp_platform.meshing.gmsh_volume import generate_volume
from omp_platform.meshing.routing import FLUENT, GMSH, _select
from omp_platform.tx import compile_transaction_plan
from tests.annular_readback import _wedge_volume, compare, measure, read_pair
from tests.test_step_routing import source_case


BALL = dict(center_m=[.060, -.0125, 0.], radius_m=.005, size_m=.00085)


def _spec(digest):
    doc = source_case(dict(rel_path='inputs/geometry/channel.step', sha256=digest))
    doc['mesh_intent']['recipe'].update(max_size_m=.0048, min_size_m=.00055, max_cells=200000)
    return compile_case_graph(doc)['spec']


def _cad(digest, shift=0.):
    # SI reference, deliberately unrelated to OCC entity numbering.
    R, r, length = .018, .007, .120
    area = math.pi*(R**2-r**2)

    def circle(x, y, radius, wall):
        return dict(center_m=[x, y, 0.], radius_m=radius, perimeter_m=math.tau*radius, wall_id=wall)

    def cap(index, x, direction):
        return dict(id=index, surface='Plane', planar=True, loops=2, area_m2=area,
                    centroid_m=[x, -shift*r**2/(R**2-r**2), 0.], outward_normal=[direction, 0., 0.],
                    bbox_m=[[x, -R, -R], [x, R, R]], probe_m=[x, -.0125, 0.],
                    perimeter_m=math.tau*(R+r), hydraulic_diameter_m=2*(R-r),
                    circular_rims=dict(outer=circle(x, 0., R, '1:4'), inner=circle(x, shift, r, '1:3')))

    def cylinder(index, y, radius):
        return dict(id=index, surface='Cylinder', planar=False, loops=1,
                    bbox_m=[[0., y-radius, -radius], [length, y+radius, radius]],
                    area_m2=math.tau*radius*length, centroid_m=[length/2, y, 0.])

    return dict(source_sha256=digest, length_unit='mm', volume_m3=area*length, total_thickness_m=.0005368,
                roles=dict(inflow=[cap('1:1', 0., -1.)], outflow=[cap('1:2', length, 1.)],
                           wall=[cylinder('1:3', shift, r), cylinder('1:4', 0., R)]))


def _job(source, cad, local):
    spec = _spec(sha256(source.read_bytes()).hexdigest())
    spec['mesh_intent'].update(backend='gmsh')
    spec['mesh_intent']['recipe'].update(method=GMSH, refinements=local)
    plan = compile_transaction_plan(spec, {'build_mesh': True}, registered_source=str(source))
    return plan.bind_mesh(cad, {}).ops[0].params


class AnnularRouting(unittest.TestCase):
    def test_preserve_method_and_require_both_rims(self):
        digest = 'c'*64
        spec, cad = _spec(digest), _cad(digest)
        self.assertEqual(_select(cad, spec, [], gmsh_installed=True)['recommended'], FLUENT)
        route = _select(cad, spec, [BALL], gmsh_installed=True)
        self.assertEqual(route['recommended'], GMSH)
        self.assertEqual(route['recipe']['refinements'], [BALL])
        self.assertFalse(route['mesh_qualified'])
        self.assertEqual(_select(cad, spec, [BALL], gmsh_installed=False)['status'], 'blocked')
        for change in [dict(wall_id='1:4'), dict(radius_m=.006), dict(center_m=[0., .011, 0.]),
                       dict(perimeter_m=0.)]:
            forged = deepcopy(cad)
            forged['roles']['inflow'][0]['circular_rims']['inner'].update(change)
            self.assertEqual(_select(forged, spec, [BALL], gmsh_installed=True)['status'], 'blocked')
        swapped = deepcopy(cad)
        roles = swapped['roles']
        roles['inflow'], roles['outflow'] = roles['outflow'], roles['inflow']
        for bad in [swapped, _cad(digest, .010), _cad(digest, .011-2*.0005368),
                    _cad('a'*64), dict(cad, length_unit='m')]:
            self.assertEqual(_select(bad, spec, [BALL], gmsh_installed=True)['status'], 'blocked')

    def test_ball_must_intersect_core(self):
        digest = 'f'*64
        spec, cad = _spec(digest), _cad(digest)
        for y, z, radius in [(0., 0., .005), (.017, .017, .002), (.0179, 0., .0002)]:
            ball = dict(BALL, center_m=[.06, y, z], radius_m=radius)
            result = _select(cad, spec, [ball], gmsh_installed=True)
            self.assertEqual(result['status'], 'blocked')
            self.assertIn('refinement_outside_annular_core', result['exclusions'][GMSH])


def _step(path, holes, length=122):
    # Keep the OCC writer in a separate process from the SI reader.
    subprocess.run([sys.executable, '-c', """
import gmsh, json, sys
gmsh.initialize(readConfigFiles=False, interruptible=False)
try:
    occ = gmsh.model.occ
    body = occ.addCylinder(0, 0, 0, 120, 0, 0, 18)
    cuts = [(3, occ.addCylinder(-1, y, 0, int(sys.argv[3]), 0, 0, r)) for y, r in json.loads(sys.argv[2])]
    if cuts:
        occ.cut([(3, body)], cuts)
    occ.synchronize()
    gmsh.write(sys.argv[1])
finally:
    gmsh.finalize()
""", str(path), json.dumps(holes), str(length)], check=True, stdout=subprocess.DEVNULL)


@unittest.skipUnless(find_spec('gmsh'), 'requires optional Gmsh OCC')
class AnnularVolume(unittest.TestCase):
    def test_closed_cylinder_with_and_without_local_refinement(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            source = path/'closed.step'
            _step(source, [])
            digest = sha256(source.read_bytes()).hexdigest()
            length, radius = .120, .018
            walls = [dict(surface='Cylinder', planar=False),
                     dict(surface='Plane', planar=True), dict(surface='Plane', planar=True)]
            cad = dict(roles={'wall': walls}, volume_m3=math.pi*radius**2*length)
            ball = dict(center_m=[length/2, 0., 0.], radius_m=radius*2/3, size_m=.004)
            for local in ([], [ball]):
                with self.subTest(refined=bool(local)):
                    recipe = dict(method=GMSH, remaining_wall='wall', selectors={}, layers=2,
                                  max_size_m=.014, min_size_m=.001, first_height_m=.00015,
                                  growth=1.2, tolerance=.02, max_cells=200000, refinements=local)
                    job = dict(recipe=recipe, source_path=str(source), sha256=digest, cad=cad,
                               kinds={'wall': 'wall'}, zones={'wall': 'walls'}, region='passage')
                    out = path/('fine.msh' if local else 'base.msh')
                    report = generate_volume(job, out)
                    self.assertEqual(report['cap_sizes_m'], [])
                    self.assertEqual(sha256(source.read_bytes()).hexdigest(), digest)
                    for xyz, cells, boundary in read_pair(out, sealed=True):
                        self.assertEqual(set(boundary.values()), {'walls'})
                        tets = xyz[[v for v in cells.values() if len(v) == 4]]
                        prisms = xyz[[v for v in cells.values() if len(v) == 6]]
                        self.assertEqual((len(tets), len(prisms)), (report['tets'], report['prisms']))
                        self.assertGreater(np.linalg.det(tets[:, 1:]-tets[:, :1]).min(), 0)
                        self.assertGreater(_wedge_volume(prisms).min(), 0)

    def test_forced_method_and_each_local_size(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            source = path/'channel.step'
            _step(source, [(0, 7)])
            digest = sha256(source.read_bytes()).hexdigest()
            cad, spec = _cad(digest), _spec(digest)
            cfg = spec['mesh_intent']['recipe']
            largest = dict(BALL, size_m=cfg['max_size_m'])
            below = dict(BALL, size_m=math.nextafter(cfg['min_size_m'], 0.))
            for name, method, balls in [
                ('wrong_method', FLUENT, []),
                ('equal_max', GMSH, [largest]),
                ('below_min', GMSH, [below]),
                ('invalid_second', GMSH, [BALL, largest]),
            ]:
                with self.subTest(name=name):
                    if balls:
                        with self.assertRaisesRegex(ValueError, 'local_size_outside_recipe'):
                            _select(cad, spec, balls, gmsh_installed=True)
                    job = _job(source, cad, [])
                    job['recipe'].update(method=method, refinements=balls)
                    out = path/f'{name}.msh'
                    with self.assertRaises(ValueError):
                        generate_volume(job, out)
                    self.assertFalse(out.exists())
                    self.assertFalse(out.with_suffix('.msh2').exists())

            minimum = dict(BALL, size_m=cfg['min_size_m'])
            route = _select(cad, spec, [minimum], gmsh_installed=True)
            self.assertEqual(route['recommended'], GMSH)
            self.assertEqual(route['recipe']['refinements'], [minimum])
            out = path/'minimum.msh'
            generate_volume(_job(source, cad, [minimum]), out)
            for mesh in read_pair(out):
                self.assertGreater(measure(mesh)['ball']['count'], 0)
            self.assertEqual(sha256(source.read_bytes()).hexdigest(), digest)

    def test_forced_gmsh_rechecks_actual_step_and_publishes_nothing_on_failure(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            for name, holes, length in [('multiple', [(-7, 4), (7, 4)], 122), ('blind', [(0, 7)], 110),
                                        ('displaced', [(2, 7)], 122), ('narrow', [(10, 7)], 122)]:
                source = path / (name + '.step')
                _step(source, holes, length)
                digest = sha256(source.read_bytes()).hexdigest()
                job = _job(source, _cad(digest, .010 if name == 'narrow' else 0.), [BALL])
                with self.subTest(name=name), self.assertRaises(ValueError):
                    generate_volume(job, path/'hybrid.msh')
                self.assertEqual(list(path.glob('*.msh*')), [])
                self.assertEqual(sha256(source.read_bytes()).hexdigest(), digest)

    def test_real_exports_and_local_effect(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            source = path/'channel.step'
            _step(source, [(0, 7)])
            digest = sha256(source.read_bytes()).hexdigest()
            cad = _cad(digest)
            for bad in [_job(source, cad, [dict(BALL, center_m=[.06, 0., 0.])]),
                        _job(source, dict(cad, length_unit='m'), [BALL]),
                        dict(_job(source, cad, []), sha256='0'*64)]:
                with self.assertRaises(ValueError):
                    generate_volume(bad, path/'bad.msh')
                self.assertEqual(list(path.glob('*.msh*')), [])
            reports = []
            for local in ([], [BALL]):
                job = _job(source, cad, local)
                job['recipe']['rim_segments'] = 32
                out = path/f'volume{len(local)}.msh'
                generate_volume(job, out)
                reports.append([measure(mesh, segments=32) for mesh in read_pair(out)])
                self.assertEqual(sha256(source.read_bytes()).hexdigest(), digest)
            for base, refined in zip(*reports, strict=True):
                compare(base, refined)
