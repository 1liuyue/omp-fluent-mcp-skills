"""Metamorphic controls for held-out CAD stacks. Never read actual blind samples."""
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from omp_platform.meshing.thermal_stack import StackRequest, stack_bindings
from omp_platform.tx.simulation_spec import normalize_project
from scripts.prepare_thermal_stack import specification


def sample(direction=(1., 0., 0.), n=2):
    q = StackRequest(direction=list(direction), hot_k=330., cold_k=270.,
                     materials=[dict(conductivity_w_m_k=float(i+1)) for i in range(n)])
    axis = q.direction
    p = min(range(3), key=lambda i: abs(axis[i]))
    def cross(a, b):
        return [a[i-2]*b[i-1] - a[i-1]*b[i-2] for i in range(3)]
    v = cross(axis, [float(i == p) for i in range(3)])
    v = [x/math.hypot(*v) for x in v]
    w = cross(axis, v)
    def point(t):
        return [a*t+.42*(j-1) for j, a in enumerate(axis)]
    ids = [41-3*i for i in range(n)]
    bodies = {str(t): dict(centroid_m=point(i+.5), volume_m3=1.) for i, t in enumerate(ids)}
    faces = {}
    def face(owners, normal, t):
        key = str(30+len(faces))
        faces[key] = dict(id=key, owners=owners, planar=True, area_m2=1., centroid_m=point(t),
                          plane_normal=normal, outward_normal=normal if len(owners) == 1 else None)
    face([ids[0]], [-x for x in axis], 0.)
    face([ids[-1]], axis, n)
    for i, t in enumerate(ids):
        if i:
            face([t, ids[i-1]], axis, i)
        for side in (v, w):
            for sign in (-1., 1.):
                face([t], [sign*x for x in side], i+.5)
    return dict(status='ok', sha256='1'*64, coord_unit='m', bodies=bodies,
                faces=dict(reversed(faces.items()))), q


def contract():
    geom, request = sample()
    spec, recipe = specification(dict(kind='step', dimension=3, coord_unit='mm', sha256='1'*64,
                                      rel_path='inputs/geometry/body.step'),
                                 request, stack_bindings(geom, request), divisions=4, max_cells=25000,
                                 iterations=350, resources=dict(max_cores=1, max_ram_gb=3.,
                                                                max_wall_seconds=900, min_free_disk_gb=1.))
    return normalize_project(spec)[0], recipe


class OrientedGeometry(unittest.TestCase):
    def test_reorder_rotation_translation_equal_volumes(self):
        for axis in ((1., 0., 0.), (0., -1., 0.), (1., -4., 7.), (0., 0., -1.)):
            for n in (2, 3, 6):
                with self.subTest(axis=axis, n=n):
                    geom, req = sample(axis, n)
                    geom['bodies'] = dict(reversed(geom['bodies'].items()))
                    recipe = stack_bindings(geom, req)
                    for length in recipe['lengths_m']:
                        self.assertAlmostEqual(length, 1.)
                    self.assertEqual(recipe['volumes']['layer0']['centroid_m'], geom['bodies']['41']['centroid_m'])
                    self.assertEqual(recipe['selectors']['cold'][0]['normal'], req.direction)
                    self.assertEqual(len(recipe['remaining_walls']), n)

    def test_reverse_process_semantics_swaps_ends(self):
        geom, req = sample()
        req.direction = [-1., 0., 0.]
        result = stack_bindings(geom, req)
        self.assertEqual(result['volumes']['layer0']['centroid_m'], geom['bodies']['38']['centroid_m'])
        self.assertEqual(result['selectors']['hot'][0]['normal'], [1., 0., 0.])

    def test_no_guessing_on_unknown_units_or_malformed_geometry(self):
        for edit in [lambda g: g.update(coord_unit='unknown'),
                     lambda g: g.update(status='blocked'),
                     lambda g: g['faces']['30'].update(outward_normal=[0., 0., 0.]),
                     lambda g: g['faces']['31'].update(area_m2=float('inf')),
                     lambda g: g['faces']['31'].update(planar=False),
                     lambda g: g['faces']['31'].update(area_m2=1.001),
                     lambda g: g['faces']['31'].update(owners=[700]),
                     lambda g: g['bodies']['38'].update(volume_m3=2.),
                     lambda g: g['bodies']['38'].update(centroid_m=[0., 0., float('nan')]),
                     lambda g: g['faces'].pop('30')]:
            g, req = sample()
            edit(g)
            with self.assertRaises(ValueError):
                stack_bindings(g, req)

    def test_duplicate_face_non_series_contact_and_oblique_axis(self):
        geom, req = sample(n=3)
        geom['faces']['400'] = dict(geom['faces']['30'], id='400')
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            stack_bindings(geom, req)
        del geom['faces']['400']
        joint = next(f for f in geom['faces'].values() if len(f['owners']) == 2)
        joint['owners'] = [41, 35]
        with self.assertRaisesRegex(ValueError, 'non_series'):
            stack_bindings(geom, req)
        geom, req = sample()
        req.direction = [math.sqrt(.5), math.sqrt(.5), 0.]
        with self.assertRaisesRegex(ValueError, 'oblique'):
            stack_bindings(geom, req)

    def test_invalid_intent_rejected(self):
        geom, req = sample()
        for patch_values in (dict(direction=[0., 0., 0.]), dict(cold_k=340.), dict(materials=[]),
                             dict(hot_k=float('nan')), dict(direction=[True, 0., 0.])):
            with self.assertRaises(ValueError):
                StackRequest.model_validate(dict(req.model_dump(), **patch_values))
        req.materials.append(req.materials[0])
        with self.assertRaisesRegex(ValueError, 'count_mismatch'):
            stack_bindings(geom, req)

    def test_mesh_recipe_and_convergence_contract(self):
        spec, recipe = contract()
        self.assertEqual(recipe['max_size_m'], .25)
        self.assertEqual(spec['execution'], 'regional_solve')
        self.assertEqual(set(spec['metrics']), {'heat1', 'mean0', 'mean1'})
        self.assertEqual(spec['interfaces']['contact1']['region_a'], 'layer0')
        self.assertEqual(spec['boundaries']['outer1']['heat_flux_w_m2'], 0.)
        self.assertEqual(spec['boundaries']['cold']['temperature_k'], 270.)

    @unittest.skipUnless(importlib.util.find_spec('gmsh'), 'optional Gmsh required')
    def test_step_to_frozen_run_without_solver(self):
        from tests.test_regional_meshing import assembly
        from omp_platform.store import sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assembly(root)
            step = root/'assembly.step'
            request = root/'request.json'
            request.write_text(sample((0., 1., 0.), 3)[1].model_dump_json())
            original = [sha256_file(p) for p in (step, request)]
            output = root/'prepared'
            script = Path(__file__).resolve().parents[1]/'scripts/prepare_thermal_stack.py'
            proc = subprocess.run([sys.executable, str(script), str(step), str(request), str(output),
                                   '--run-id', 'offline', '--divisions', '3', '--max-cells', '45000',
                                   '--iterations', '300', '--max-cores', '2', '--max-ram-gb', '1',
                                   '--max-wall-seconds', '120', '--min-free-disk-gb', '0.1'],
                                  capture_output=True, text=True, timeout=240)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertEqual(result['native_quality'], 'pending')
            self.assertEqual([result['source_sha256'], result['request_sha256']], original)
            self.assertEqual([sha256_file(p) for p in (step, request)], original)
            self.assertEqual(set(result['regions']), {'layer0', 'layer1', 'layer2'})
            self.assertGreater(result['mesh']['cell_count'], 0)
            self.assertTrue((Path(result['run_dir'])/'.evidence/state.db').is_file())
            spec = json.loads((output/'meshed/project.json').read_bytes())
            self.assertEqual(spec['resources']['max_cores'], 2)
