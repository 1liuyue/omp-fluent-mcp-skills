"""Metamorphic controls for held-out CAD stacks. Never read actual blind samples."""
import copy
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.meshing.thermal_stack import StackRequest, stack_bindings
from omp_platform.post.stack_reference import _verify_stack_inputs, assess_stack, compare_stack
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
        from omp_platform.store import RunStore, sha256_file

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
            anchor = RunStore(Path(result['run_dir'])).verify_spec_snapshot_integrity()
            _verify_stack_inputs(output/'meshed', anchor, *original)
            with self.assertRaisesRegex(ValueError, 'stack_mesh_binding_mismatch'):
                _verify_stack_inputs(output/'meshed', anchor, result['mesh']['sha256'], original[1])
            for field, new_value, error in [
                ('temperature_k', 400., 'stack_request_mismatch'),
                ('thermal_conductivity_w_m_k', 8., 'stack_material_or_wall_mismatch')
            ]:
                altered = copy.deepcopy(anchor)
                frozen = altered['spec']
                target = frozen['boundaries']['hot'] if field == 'temperature_k' else frozen['materials']['mat1']
                target[field] = new_value
                with self.assertRaisesRegex(ValueError, error):
                    _verify_stack_inputs(output/'meshed', altered, *original)
            with self.assertRaisesRegex(ValueError, 'completed_stack_worker_required'):
                assess_stack(result['run_dir'], root/'unopened.json', answer_sha256='a'*64,
                             step_sha256=original[0], request_sha256=original[1])


class IndependentReference(unittest.TestCase):
    def setUp(self):
        self.spec, _ = contract()
        self.ref = dict(area_m2=1., volumes_m3=[1., 1.], heat_flow_w=40.,
                        mean_temperatures_k=[310., 280.], interface_temperature_k=290.)
        self.pair = dict(area_a_m2=1., area_b_m2=1., side_a_k=290., side_b_k=290.)
        self.obs = dict(mean0=310., mean1=280., heat1=40.)
        self.report = dict(regions={k: dict(volume_m3=1.) for k in self.spec['regions']},
                           source_power_w=dict(layer0=0., layer1=0.), interface_temperature_k=dict(contact1=self.pair),
                           interfaces=dict(contact1=dict(into_a_w=-40.)), observables=self.obs)

    def test_positive_control_and_tolerance_boundaries(self):
        self.assertTrue(all(c['ok'] for c in compare_stack(self.spec, self.report, self.ref).values()))
        self.obs['mean0'] += .5
        self.assertTrue(compare_stack(self.spec, self.report, self.ref)['mean0']['ok'])
        self.obs['mean0'] += .001
        self.assertFalse(compare_stack(self.spec, self.report, self.ref)['mean0']['ok'])

    def test_reject_boolean_measurements_before_numeric_conversion(self):
        for section, field in [(self.report['interfaces']['contact1'], 'into_a_w'),
                               (self.report['regions']['layer0'], 'volume_m3'),
                               (self.report['source_power_w'], 'layer0')]:
            with patch.dict(section, {field: False}), self.assertRaisesRegex(ValueError, 'invalid_stack_measurement'):
                compare_stack(self.spec, self.report, self.ref)

    def test_both_sides_must_match(self):
        for field in self.pair:
            bad = copy.deepcopy(self.report)
            bad['interface_temperature_k']['contact1'][field] += 1.
            self.assertFalse(all(c['ok'] for c in compare_stack(self.spec, bad, self.ref).values()))

    def test_reversed_flux_and_signed_monitor_cannot_pass_together(self):
        self.report['interfaces']['contact1']['into_a_w'] = 40.
        self.obs['heat1'] = -40.
        self.assertFalse(compare_stack(self.spec, self.report, self.ref)['contact1:duty_w']['ok'])

    def test_reject_stale_or_missing_temperature_and_wrong_order(self):
        for stale in (True, None, float('nan')):
            with self.assertRaises(ValueError):
                compare_stack(self.spec, dict(self.report, observables=dict(self.obs, mean0=stale)), self.ref)
        with self.assertRaises(ValueError):
            compare_stack(self.spec, self.report, dict(self.ref, mean_temperatures_k=[300.]))
        self.spec['metrics']['mean0']['role'] = 'layer1'
        with self.assertRaisesRegex(ValueError, 'unexpected_temperature'):
            compare_stack(self.spec, self.report, self.ref)

    def test_no_answer_access_without_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(Path, 'read_bytes', side_effect=AssertionError('early disclosure')):
                with self.assertRaisesRegex(ValueError, 'missing_run'):
                    assess_stack(tmp, Path(tmp)/'answer.json', step_sha256='s', request_sha256='q', answer_sha256='a')
