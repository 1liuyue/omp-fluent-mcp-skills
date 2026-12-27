"""Regression tests for arbitrary two-port wall chains, measured cuts and blind assessment."""
import copy
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from omp_platform.meshing.channel import Contour, FlowRequest, identify_channel, write_channel_mesh
from omp_platform.tx.measurements import MeasurementSpec
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.measurements import _configure_field
from scripts.prepare_channel_flow import prepare, specification


def sample():
    vertices = [[0.,0.],[3.,0.],[5.,.3],[7.,0.],[10.,0.],[10.,1.],[6.,1.1],[3.,1.],[0.,1.]]
    return Contour(unit='m', vertices=vertices), FlowRequest(direction=[1.,0.], density_kg_m3=1.,
              viscosity_pa_s=.1, velocity_m_s=1., tap_offset_m=3.)


def raw_spec():
    outline, req = sample()
    return specification(req, identify_channel(outline, req),
        dict(rel_path='inputs/geometry/test.msh', sha256='f'*64, cell_count=100),
        dict(max_cores=1, max_ram_gb=2., max_wall_seconds=900, min_free_disk_gb=1.), 500)


class ChannelTest(unittest.TestCase):
    def test_unlabelled_rotated_reverse_winding_and_scale(self):
        shape, req = sample()
        orig = identify_channel(shape, req)
        basis = np.array([[.6, .8],[-.8, .6]])
        req.direction = basis[0].tolist()
        xy = np.asarray(shape.vertices) @ basis + [9., -11.]
        for i in range(len(xy)):
            vertices = np.roll(xy[::-1], i, axis=0)*1000
            result = identify_channel(Contour(unit='mm', vertices=vertices.tolist()), req)
            for k in ('knots_m','lower_m','upper_m','length_m','width_m','area_m2'):
                np.testing.assert_allclose(result[k], orig[k], atol=1.e-12)
            np.testing.assert_allclose(result['inlet_center_m'], [9.-.4,-11.+.3])

    def test_semantic_reversal(self):
        shape, req = sample()
        first = identify_channel(shape, req)
        req.direction = [-1., 0.]
        reverse = identify_channel(shape, req)
        np.testing.assert_allclose(first['inlet_center_m'], reverse['outlet_center_m'])
        np.testing.assert_allclose(first['outlet_center_m'], reverse['inlet_center_m'])

    def test_refuse_unsupported_contours(self):
        for i, point in [(1,[0.,.3]), (1,[6.,0.]), (2,[5.,2.]), (3,[5.,0.]), (4,[9.,0.])]:
            shape, req = sample()
            shape.vertices[i] = point
            with self.subTest(i=i), self.assertRaises(ValueError):
                identify_channel(shape, req)

    def test_intent_and_units(self):
        shape, req = sample()
        for update in [dict(direction=[0.,0.]), dict(direction=[1.,False]), dict(tap_offset_m=-1.),
                       dict(density_kg_m3=float('nan')), dict(viscosity_pa_s=0.)]:
            with self.assertRaises(ValueError):
                FlowRequest.model_validate(dict(req.model_dump(), **update))
        with self.assertRaises(ValueError):
            Contour(unit='unknown', vertices=shape.vertices)
        req.tap_offset_m=5.
        with self.assertRaises(ValueError):
            identify_channel(shape, req)

    def test_growth_refinement_and_exact_near_coincident_tap(self):
        shape, req = sample()
        shape.vertices[1][0] -= 1.e-12
        geom = identify_channel(shape, req)
        self.assertIn(3., geom['knots_m'])
        grids = []
        for scale in (1,2,4):
            with patch('omp_platform.meshing.channel.write_fluent') as writer:
                grid = write_channel_mesh(None, geom, transverse=10, max_cells=50000, refinement=scale)
            grids.append(grid)
            _, blocks, groups, _ = writer.call_args.args
            points = blocks[0][2]
            self.assertEqual(len(groups['walls']),2*grid['nx'])
            self.assertEqual(sum(1 for faces in groups.values() for _, _, nb in faces if nb==0),
                             2*(grid['nx']+grid['ny']))
            for zone, station in zip(('upstream','downstream'), geom['taps_m']):
                for edge, a, b in groups[zone]:
                    self.assertGreater(min(a,b),0)
                    np.testing.assert_allclose(points[np.asarray(edge)-1, 0], station, atol=1.e-12)
            self.assertLess(grid['max_layer_ratio'],1.5)
            self.assertLess(grid['wall_first_normal_min_m'], 1/grid['ny'])
        self.assertEqual(grids[-1]['cell_count'], 16*grids[0]['cell_count'])
        self.assertLess(grids[-1]['wall_first_normal_max_m'], grids[0]['wall_first_normal_min_m'])

    def test_preallocation_limits(self):
        channel = identify_channel(*sample())
        for kwargs in (dict(max_cells=20, transverse=1000), dict(max_cells=2000, transverse=3),
                       dict(max_cells=2000, transverse=10, stretch=2.)):
            with self.assertRaises(ValueError):
                write_channel_mesh(None, channel, **kwargs)

    def test_prepare_freeze_and_immutable_inputs(self):
        shape, req = sample()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c, q, prompt = [root/x for x in ('outline.json','request.json','instructions.md')]
            c.write_text(shape.model_dump_json())
            q.write_text(req.model_dump_json())
            prompt.write_text('pressure drop')
            raw = raw_spec()
            args = dict(transverse=10, refinement=1, max_cells=5000, resources=raw['resources'],
                        iterations=500, run_id='trial')
            r = prepare(c,q,prompt,root/'passage',**args)
            snap = json.loads((Path(r['run_dir'])/'input/spec-snapshot.json').read_bytes())['spec']
            self.assertEqual(snap['measurements']['p_up']['zones'],['upstream'])
            self.assertEqual(snap['solution']['coupling'],'Coupled')
            self.assertEqual(snap['source']['sha256'], r['mesh_sha256'])
            self.assertEqual(c.read_text(),shape.model_dump_json())
            with self.assertRaises(ValueError):
                prepare(c,q,prompt,root/'passage',**args)


    def test_prepare_cli_multicore_budget(self):
        shape, request = sample()
        script = Path(__file__).resolve().parents[1]/'scripts/prepare_channel_flow.py'
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base/'contour.json').write_text(shape.model_dump_json())
            (base/'request.json').write_text(request.model_dump_json())
            (base/'prompt.md').write_text('pressure drop')
            for args, cores in [([], 4), (['--max-cores', '2'], 2)]:
                cmd = [sys.executable, str(script), 'contour.json', 'request.json', 'prompt.md',
                       f'cores-{cores}', '--run-id', 'trial', '--transverse', '10', '--refinement', '1',
                       '--max-cells', '5000', '--iterations', '500', '--max-wall-seconds', '900',
                       '--max-ram-gb', '2', '--min-free-disk-gb', '1', *args]
                proc = subprocess.run(cmd, cwd=base, capture_output=True, text=True, timeout=90)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                run = Path(json.loads(proc.stdout)['run_dir'])
                spec = json.loads((run/'input/spec-snapshot.json').read_bytes())['spec']
                self.assertEqual(spec['resource_limits']['max_cores'], cores)


class Targets(unittest.TestCase):
    def test_surface_only_distinct_exclusive(self):
        raw = raw_spec()
        for values in [dict(role='wall'),dict(kind='volume'),dict(interior_zone='*'),
                       dict(interior_zone='feed'),dict(interior_zone='passage')]:
            doc = copy.deepcopy(raw)
            doc['measurements']['p_up'].update(values)
            with self.assertRaises(ValueError):
                normalize_project(doc)
        self.assertEqual(MeasurementSpec.model_validate(raw['measurements']['p_down']).interior_zone,'downstream')

    def test_live_zone_type_mismatch_blocked_before_create(self):
        s = Mock()
        s.settings.setup.boundary_conditions.interior.get_object_names.return_value = ['other']
        entry = normalize_project(raw_spec())[0]['measurements']['p_up']
        with self.assertRaisesRegex(ValueError,'interior zone'):
            _configure_field(s,'p_up',entry,True)
        s.settings.solution.report_definitions.surface.create.assert_not_called()


class NativeMeshCLI(unittest.TestCase):
    def test_sdk_stdout_cannot_corrupt_json(self):
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        from omp_fluent_mcp.cli_handlers import dispatch_extended_command

        def check(*args, **kwargs):
            print('unstructured launch progress')
            return dict(status='ok', overall_verdict='EVIDENCE-COMPLETE')

        args = SimpleNamespace(command='mesh-check', mesh_path='mesh.msh', cores=1,
                               profile='laminar-channel', dimension=2)
        buf = io.StringIO()
        with patch('pyfluent_mcp_compat.universal.native_mesh_check', side_effect=check), redirect_stdout(buf):
            self.assertEqual(dispatch_extended_command(args, print), 0)
        self.assertEqual(json.loads(buf.getvalue())['status'], 'ok')
