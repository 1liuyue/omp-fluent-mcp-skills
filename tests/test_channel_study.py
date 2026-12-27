"""Regression tests for arbitrary two-port wall chains, measured cuts and blind assessment."""
import copy
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from omp_platform.meshing.channel import Contour, FlowRequest, identify_channel, write_channel_mesh
from omp_platform.post.channel_study import _check_lines, _delta, convergence_grid, observe_channel, score_channel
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

    def test_verify_reloaded_cut_position_continuity_and_owner(self):
        geom = identify_channel(*sample())
        xs = [0.,3.,7.,10.]
        pts, faces, zones = [], [], {}
        for i, name in enumerate(('feed','upstream','downstream','discharge')):
            hi = np.interp(xs[i],geom['knots_m'],geom['upper_m'])
            lo = np.interp(xs[i],geom['knots_m'],geom['lower_m'])
            pts.extend([[xs[i],v] for v in (lo,(lo+hi)*.5,hi)])
            faces.extend([[3*i+1,3*i],[3*i+2,3*i+1]])
            zones[name] = slice(2*i,2*i+2),i in (1,2)
        pts = np.asarray(pts)
        other = np.array([-1,-1,2,3,4,5,-1,-1])
        def evaluate():
            return _check_lines(pts,faces,zones,np.arange(8),other,geom,2)
        self.assertEqual(evaluate()['upstream']['faces'],2)
        for coord in [(3,0),(3,1)]:
            pts[coord]+=.1
            with self.assertRaises(ValueError):
                evaluate()
            pts[coord]-=.1
        other[2]=-1
        with self.assertRaises(ValueError):
            evaluate()


def triplet():
    geom=identify_channel(*sample())
    return [dict(run_id=str(i), mesh_sha256=str(i), cas_sha256=str(i), intent_sha256='common', channel=geom,
                 grid=dict(nx=20*n,ny=10*n,cell_count=200*n*n,stretch=1.), pressure_drop_pa=v,
                 iteration_range_pa=1.e-6, inlet_mass_flow_kg_s=1.,outlet_mass_flow_kg_s=1.,
                 verdict='EVIDENCE-COMPLETE') for i,(n,v) in enumerate(zip((1,2,4),(10.12,10.04,10.01)))]


class GridAndReference(unittest.TestCase):
    def test_pressure_difference_sign_and_missing(self):
        self.assertEqual(_delta(dict(p_up=1.,p_down=2.)),-1.)
        for bad in [None, True, float('inf'),float('nan')]:
            with self.assertRaises(ValueError):
                _delta(dict(p_up=1.,p_down=bad))

    def test_unsorted_monotonic_triplet(self):
        out=convergence_grid(triplet()[::-1])
        self.assertEqual(out['verdict'],'EVIDENCE-COMPLETE')
        self.assertTrue(1 < out['apparent_order_p'] < 2)

    def test_not_a_valid_gci(self):
        for edit in [dict(iteration_range_pa=.2),dict(pressure_drop_pa=10.08),
                     dict(pressure_drop_pa=10.039),dict(pressure_drop_pa=10.04)]:
            rows=triplet()
            rows[-1].update(edit)
            self.assertEqual(convergence_grid(rows)['verdict'],'UNKNOWN')
        self.assertEqual(convergence_grid(triplet(),limit_pct=.01)['verdict'],'FAIL')

    def test_never_mix_physics_cases_or_duplicate_mesh(self):
        for edit in [dict(pressure_drop_pa=float('nan')),dict(iteration_range_pa=-.1),
                     dict(mesh_sha256='1'),dict(intent_sha256='other'),dict(verdict='UNKNOWN')]:
            rows=triplet()
            rows[-1].update(edit)
            with self.assertRaises(ValueError):
                convergence_grid(rows)
        rows=triplet()
        rows[-1]['grid']['nx']+=1
        with self.assertRaises(ValueError):
            convergence_grid(rows)

    def test_pinned_signed_reference_and_mass(self):
        rows=triplet()
        data=dict(pressure_drop_pa=10.,mass_flow_kg_s=1.,reference_relative_change=.001,method='independent',
                  **{k:rows[0]['channel'][k] for k in ('width_m','length_m','inlet_center_m','outlet_center_m')})
        with tempfile.TemporaryDirectory() as tmp:
            answer=Path(tmp)/'ref.json'
            answer.write_bytes(json.dumps(data).encode())
            pin=hashlib.sha256(answer.read_bytes()).hexdigest()
            self.assertTrue(score_channel(rows,answer,sha256=pin)['physical_reference_ok'])
            for edit in [dict(inlet_mass_flow_kg_s=-1.), dict(outlet_mass_flow_kg_s=1.1),dict(pressure_drop_pa=12.)]:
                wrong=copy.deepcopy(rows)
                wrong[-1].update(edit)
                self.assertFalse(score_channel(wrong,answer,sha256=pin)['physical_reference_ok'])
            answer.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError,'answer_changed'):
                score_channel(rows,answer,sha256=pin)

    def test_missing_run_or_incomplete_evidence_before_unseal(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(Path,'read_bytes',side_effect=AssertionError('early disclosure')):
                with self.assertRaisesRegex(ValueError,'missing_channel_run'):
                    observe_channel(tmp,{})
                with self.assertRaises(ValueError):
                    score_channel(triplet()[:2],None,sha256='0'*64)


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
